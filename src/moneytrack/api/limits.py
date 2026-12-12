"""Request limits as plain ASGI middleware: rate, body size, errors and security headers."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

logger = logging.getLogger(__name__)

MAX_TRACKED_KEYS = 10_000
BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
RATE_EXEMPT_PATHS = frozenset({"/healthz"})
SECURITY_HEADERS = {
    b"cache-control": b"no-store",
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer",
    b"content-security-policy": b"default-src 'none'; frame-ancestors 'none'",
    b"strict-transport-security": b"max-age=63072000; includeSubDomains",
    b"permissions-policy": b"geolocation=(), camera=(), microphone=()",
    b"cross-origin-resource-policy": b"same-origin",
}


class RateLimiter:
    """Sliding-window limiter, thread-safe, per key. Memory is bounded.

    State lives in this process, so with several workers each has its own counters.
    """

    def __init__(
        self,
        limit: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        """Record a request. Returns (allowed, whole seconds to wait when refused)."""
        now = self.clock()
        cutoff = now - self.window
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= self.limit:
                return False, max(1, int(events[0] + self.window - now) + 1)
            events.append(now)
            if len(self._events) > MAX_TRACKED_KEYS:
                self._prune(cutoff)
            return True, 0

    def _prune(self, cutoff: float) -> None:
        """Drop idle keys, then the oldest ones, so memory stays bounded."""
        stale = [
            key
            for key, events in self._events.items()
            if not events or events[-1] <= cutoff
        ]
        for key in stale:
            del self._events[key]
        while len(self._events) > MAX_TRACKED_KEYS:
            del self._events[next(iter(self._events))]


def client_ip(scope: Scope, trust_forwarded_for: bool) -> str:
    """The caller's address. Behind exactly one trusted proxy, use the address it saw."""
    if trust_forwarded_for:
        for name, value in scope.get("headers", []):
            if name == b"x-forwarded-for":
                last = value.decode("latin-1").split(",")[-1].strip()
                if last:
                    return last[:64]
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


def _plain_response(
    status: int, detail: str, extra: list[tuple[bytes, bytes]] | None = None
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    body = b'{"detail":"' + detail.encode("ascii") + b'"}'  # fixed ASCII text only
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    return status, headers + (extra or []), body


async def _send_plain(
    send: Send, response: tuple[int, list[tuple[bytes, bytes]], bytes]
) -> None:
    status, headers, body = response
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class SecurityHeaders:
    """Add the same protective headers to every response, including errors."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                kept = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() not in SECURITY_HEADERS
                ]
                message = {**message, "headers": kept + list(SECURITY_HEADERS.items())}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class ErrorGuard:
    """Turn any unhandled error into a plain 500. Details go to the log, not the caller."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            logger.exception("Unhandled error while serving a request")
            if not started:
                await _send_plain(send, _plain_response(500, "Internal server error"))


class RateLimit:
    """Limit requests per client address."""

    def __init__(
        self, app: ASGIApp, limiter: RateLimiter, trust_forwarded_for: bool
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.trust_forwarded_for = trust_forwarded_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in RATE_EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        allowed, wait = self.limiter.check(client_ip(scope, self.trust_forwarded_for))
        if not allowed:
            await _send_plain(
                send,
                _plain_response(
                    429, "Too many requests", [(b"retry-after", str(wait).encode())]
                ),
            )
            return
        await self.app(scope, receive, send)


class BodySizeLimit:
    """Refuse request bodies over ``max_bytes``.

    The declared Content-Length is required for requests that carry a body and is
    checked before anything is read. Chunked uploads (no declared length) are refused
    because their size cannot be known up front; the HTTP server itself enforces that
    no more bytes than declared arrive.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        declared = headers.get(b"content-length")
        refusal: tuple[int, list[tuple[bytes, bytes]], bytes] | None = None
        if b"transfer-encoding" in headers:
            refusal = _plain_response(411, "Content-Length is required")
        elif declared is None:
            if scope.get("method") in BODY_METHODS:
                refusal = _plain_response(411, "Content-Length is required")
        else:
            try:
                size = int(declared)
            except ValueError:
                size = -1
            if size < 0:
                refusal = _plain_response(400, "Invalid Content-Length")
            elif size > self.max_bytes:
                refusal = _plain_response(413, "Request body too large")
        if refusal is not None:
            await _send_plain(send, refusal)
            return
        await self.app(scope, receive, send)
