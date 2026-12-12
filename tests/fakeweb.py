"""A scripted fake web for fetcher tests: DNS answers and HTTP responses, no network."""

from __future__ import annotations

import socket
from urllib.parse import urlsplit

import requests

from moneytrack.prices import fetcher


def dns_info(address: str):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (address, 443))


class FakeWeb:
    """Routes are keyed by (host, path and query); DNS maps a host name to one address."""

    def __init__(self, monkeypatch, routes, dns=None):
        self.routes = routes
        self.dns = {"shop.example.com": "8.8.8.8", "cdn.example.com": "8.8.4.4"} | (
            dns or {}
        )
        self.lookups: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.headers: list[dict[str, str]] = []
        monkeypatch.setattr(fetcher.socket, "getaddrinfo", self._resolve)
        monkeypatch.setattr(
            fetcher.PinnedHTTPSAdapter,
            "send",
            lambda adapter, request, **kwargs: self._send(request),
        )

    def _resolve(self, host, *args, **kwargs):
        self.lookups.append(host)
        return [dns_info(self.dns[host])]

    def _send(self, request):
        host = request.headers["Host"]
        parts = urlsplit(request.url)
        key = (host, parts.path + (f"?{parts.query}" if parts.query else ""))
        self.requests.append((host, request.url))
        self.headers.append(dict(request.headers))
        status, location, body = self.routes[key]
        response = requests.Response()
        response.status_code = status
        response.request = request  # the real adapter sets these two
        response.url = request.url
        response._content = body  # noqa: SLF001
        response._content_consumed = True  # noqa: SLF001
        if location is not None:
            response.headers["Location"] = location
        return response
