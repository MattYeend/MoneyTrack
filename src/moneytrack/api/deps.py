"""Request dependencies: who is calling?"""

from __future__ import annotations

from fastapi import Request

from moneytrack import auth
from moneytrack.api.tokens import verify_token
from moneytrack.config import ApiConfig
from moneytrack.errors import AuthenticationError
from moneytrack.security import Principal


def get_principal(request: Request) -> Principal:
    """Authenticate the request from its bearer token. The role comes from the database."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthenticationError("Missing bearer token")
    config: ApiConfig = request.app.state.config
    username = verify_token(config.token_secret, token.strip())
    principal = auth.load_principal(username)
    if principal is None:
        raise AuthenticationError("Invalid or expired token")
    return principal
