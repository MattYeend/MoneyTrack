"""Short-lived signed access tokens (HMAC-SHA256). Stateless; expiry is enforced.

A token carries only the user name and an expiry. The role is always read from the
database, so changing a role or deactivating a user takes effect immediately.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time

from moneytrack.errors import AuthenticationError

_USERNAME = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_PARTS = 2
MAX_TOKEN_LENGTH = 512


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, payload: str) -> str:
    return _b64(
        hmac.new(
            secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
        ).digest()
    )


def issue_token(
    secret: str, username: str, ttl_seconds: int, now: float | None = None
) -> str:
    issued = time.time() if now is None else now
    payload = _b64(
        json.dumps(
            {"u": username, "e": int(issued) + ttl_seconds}, separators=(",", ":")
        ).encode("utf-8")
    )
    return f"{payload}.{_sign(secret, payload)}"


def verify_token(secret: str, token: str, now: float | None = None) -> str:
    """Return the user name, or raise AuthenticationError for any problem."""
    invalid = AuthenticationError("Invalid or expired token")
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise invalid
    parts = token.split(".")
    if len(parts) != _PARTS:
        raise invalid
    payload, signature = parts
    if not (payload.isascii() and signature.isascii()):
        raise invalid  # compare_digest only accepts ASCII text
    if not hmac.compare_digest(_sign(secret, payload), signature):
        raise invalid
    try:
        data = json.loads(_unb64(payload))
        username, expires = data["u"], data["e"]
    except (ValueError, KeyError, TypeError) as exc:
        raise invalid from exc
    current = time.time() if now is None else now
    if (
        not isinstance(username, str)
        or not _USERNAME.fullmatch(username)
        or isinstance(expires, bool)
        or not isinstance(expires, int)
        or expires <= current
    ):
        raise invalid
    return username
