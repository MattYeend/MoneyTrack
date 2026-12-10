"""Application configuration loaded from the environment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache

from dotenv import load_dotenv

MAX_POOL_SIZE = 32
DOMAIN_PATTERN = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
USER_AGENT = "MoneyTrack/0.1 (personal price tracker)"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    """Database settings. The password is excluded from repr output."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    name: str
    pool_size: int
    ssl_disabled: bool
    ssl_ca: str | None


@dataclass(frozen=True, slots=True)
class FetchConfig:
    """Settings for the price fetcher."""

    allowed_domains: frozenset[str]
    timeout_seconds: int
    max_bytes: int
    user_agent: str


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def _as_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}")
    return value


@lru_cache(maxsize=1)
def load_config() -> DatabaseConfig:
    """Load and validate database configuration once per process."""
    load_dotenv()
    return DatabaseConfig(
        host=_require("DB_HOST"),
        port=_as_int("DB_PORT", 3306, 1, 65535),
        user=_require("DB_USER"),
        password=_require("DB_PASSWORD"),
        name=_require("DB_NAME"),
        pool_size=_as_int("DB_POOL_SIZE", 5, 1, MAX_POOL_SIZE),
        ssl_disabled=os.environ.get("DB_SSL_DISABLED", "false").lower() == "true",
        ssl_ca=os.environ.get("DB_SSL_CA", "").strip() or None,
    )


def load_admin_config() -> DatabaseConfig:
    """Load administrative database credentials."""
    load_dotenv()

    return DatabaseConfig(
        host=_require("ADMIN_DB_HOST"),
        port=_as_int("ADMIN_DB_PORT", 3306, 1, 65535),
        user=_require("ADMIN_DB_USER"),
        password=_require("ADMIN_DB_PASSWORD"),
        name=_require("ADMIN_DB_NAME"),
        pool_size=_as_int("ADMIN_DB_POOL_SIZE", 1, 1, MAX_POOL_SIZE),
        ssl_disabled=(
            os.environ.get("ADMIN_DB_SSL_DISABLED", "false").lower() == "true"
        ),
        ssl_ca=os.environ.get("ADMIN_DB_SSL_CA", "").strip() or None,
    )


def load_fetch_config() -> FetchConfig:
    """Load fetcher settings. An allow-list of domains is mandatory."""
    load_dotenv()
    raw = os.environ.get("PRICE_ALLOWED_DOMAINS", "")
    domains = frozenset(part.strip().lower() for part in raw.split(",") if part.strip())
    if not domains:
        raise ConfigError("PRICE_ALLOWED_DOMAINS must list at least one domain")
    for domain in domains:
        if not DOMAIN_PATTERN.fullmatch(domain):
            raise ConfigError(f"Invalid domain in PRICE_ALLOWED_DOMAINS: {domain}")
    return FetchConfig(
        allowed_domains=domains,
        timeout_seconds=_as_int("PRICE_TIMEOUT_SECONDS", 10, 1, 60),
        max_bytes=_as_int("PRICE_MAX_BYTES", 2_000_000, 10_000, 10_000_000),
        user_agent=USER_AGENT,
    )
