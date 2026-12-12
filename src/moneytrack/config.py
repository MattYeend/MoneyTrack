"""Application configuration loaded from the environment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache

from dotenv import load_dotenv

MAX_POOL_SIZE = 32
DATABASE_NAME_PATTERN = re.compile(r"[A-Za-z0-9_]{1,64}")
DOMAIN_PATTERN = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
ADDRESS_PATTERN = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}")
SMTP_SECURITY_MODES = ("starttls", "ssl")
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
class AdminConfig:
    """Administrative database settings, used only by migrations and backups."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    name: str
    ssl_disabled: bool
    ssl_ca: str | None


@dataclass(frozen=True, slots=True)
class SmtpConfig:
    """Outgoing mail settings. TLS is mandatory and the password is never shown."""

    host: str
    port: int
    username: str | None
    password: str | None = field(repr=False)
    sender: str
    recipient: str
    security: str  # "starttls" or "ssl"


@dataclass(frozen=True, slots=True)
class ApiConfig:
    """Settings for the HTTP API. The token secret is never shown."""

    token_secret: str = field(repr=False)
    token_ttl_seconds: int
    rate_limit_per_minute: int
    login_limit_per_minute: int
    max_body_bytes: int
    enable_docs: bool
    trust_forwarded_for: bool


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


def load_admin_config() -> AdminConfig:
    """Load administrative settings. The admin user must not be the application user."""
    load_dotenv()
    user = _require("ADMIN_DB_USER")
    if user == os.environ.get("DB_USER", "").strip():
        raise ConfigError("ADMIN_DB_USER must be different from DB_USER")
    name = _require("DB_NAME")
    if not DATABASE_NAME_PATTERN.fullmatch(name):
        raise ConfigError("DB_NAME may only contain letters, digits and underscores")
    return AdminConfig(
        host=_require("DB_HOST"),
        port=_as_int("DB_PORT", 3306, 1, 65535),
        user=user,
        password=_require("ADMIN_DB_PASSWORD"),
        name=name,
        ssl_disabled=os.environ.get("DB_SSL_DISABLED", "false").lower() == "true",
        ssl_ca=os.environ.get("DB_SSL_CA", "").strip() or None,
    )


def load_smtp_config() -> SmtpConfig | None:
    """Load mail settings, or return None when SMTP_HOST is unset (alerts disabled)."""
    load_dotenv()
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        return None
    security = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
    if security not in SMTP_SECURITY_MODES:
        raise ConfigError("SMTP_SECURITY must be starttls or ssl")
    username = os.environ.get("SMTP_USERNAME", "").strip() or None
    password = os.environ.get("SMTP_PASSWORD") or None
    if (username is None) != (password is None):
        raise ConfigError("SMTP_USERNAME and SMTP_PASSWORD must be set together")
    addresses = {}
    for name in ("SMTP_FROM", "SMTP_TO"):
        value = _require(name)
        if not ADDRESS_PATTERN.fullmatch(value):
            raise ConfigError(f"{name} is not a valid email address")
        addresses[name] = value
    return SmtpConfig(
        host=host,
        port=_as_int("SMTP_PORT", 587 if security == "starttls" else 465, 1, 65535),
        username=username,
        password=password,
        sender=addresses["SMTP_FROM"],
        recipient=addresses["SMTP_TO"],
        security=security,
    )


MIN_TOKEN_SECRET_LENGTH = 32


def _as_bool(name: str) -> bool:
    return os.environ.get(name, "false").strip().lower() == "true"


def load_api_config() -> ApiConfig:
    """Load API settings. A long random token secret is mandatory."""
    load_dotenv()
    secret = os.environ.get("API_TOKEN_SECRET", "")
    if len(secret) < MIN_TOKEN_SECRET_LENGTH or len(set(secret)) < 8:
        raise ConfigError(
            f"API_TOKEN_SECRET must be at least {MIN_TOKEN_SECRET_LENGTH} random "
            "characters (generate one with: openssl rand -hex 32)"
        )
    return ApiConfig(
        token_secret=secret,
        token_ttl_seconds=_as_int("API_TOKEN_TTL_SECONDS", 900, 60, 86_400),
        rate_limit_per_minute=_as_int("API_RATE_LIMIT_PER_MINUTE", 120, 1, 10_000),
        login_limit_per_minute=_as_int("API_LOGIN_LIMIT_PER_MINUTE", 10, 1, 1_000),
        max_body_bytes=_as_int("API_MAX_BODY_BYTES", 65_536, 1_024, 1_048_576),
        enable_docs=_as_bool("API_ENABLE_DOCS"),
        trust_forwarded_for=_as_bool("API_TRUST_FORWARDED_FOR"),
    )
