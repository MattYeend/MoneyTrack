"""The FastAPI application factory.

Run with: uvicorn --factory moneytrack.api.app:create_app

Every route except ``/healthz`` and ``/v1/auth/login`` needs a bearer token. Routes
only call the service layer, which checks roles and runs all SQL.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from mysql.connector import Error as MySQLError

from moneytrack.api import routes
from moneytrack.api.limits import (
    BodySizeLimit,
    ErrorGuard,
    RateLimit,
    RateLimiter,
    SecurityHeaders,
)
from moneytrack.config import ApiConfig, ConfigError, load_api_config, load_config
from moneytrack.errors import (
    AuthenticationError,
    DuplicateError,
    FetchError,
    MoneyTrackError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
    ValidationError,
)

logger = logging.getLogger(__name__)

# More specific errors first: the first match wins.
STATUS_BY_ERROR: tuple[tuple[type[MoneyTrackError], int], ...] = (
    (AuthenticationError, 401),
    (RateLimitedError, 429),
    (PermissionDeniedError, 403),
    (NotFoundError, 404),
    (DuplicateError, 409),
    (ValidationError, 422),
    (FetchError, 502),
    (MoneyTrackError, 400),
)
MAX_WORKER_THREADS = 32


def status_for(error: MoneyTrackError) -> int:
    return next(code for kind, code in STATUS_BY_ERROR if isinstance(error, kind))


def _problem(
    status: int, detail: Any, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


async def _on_moneytrack_error(request: Request, exc: Exception) -> JSONResponse:
    error = cast(MoneyTrackError, exc)  # registered for this type only
    status = status_for(error)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    if isinstance(error, RateLimitedError):
        headers = {"Retry-After": str(error.retry_after)}
    return _problem(status, str(error), headers)


async def _on_database_error(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Database error while serving %s", request.url.path, exc_info=exc)
    return _problem(500, "Internal server error")


async def _on_config_error(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Configuration error while serving %s", request.url.path, exc_info=exc)
    return _problem(500, "Internal server error")


async def _on_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Say which field is wrong and why, without echoing what the caller sent."""
    invalid = cast(RequestValidationError, exc)
    problems = [
        {
            "loc": [str(part) for part in error["loc"]],
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in invalid.errors()
    ]
    return _problem(422, problems)


def create_app(
    config: ApiConfig | None = None, db_pool_size: int | None = None
) -> FastAPI:
    config = config or load_api_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One worker thread per pooled connection, so a burst cannot exhaust the pool.
        size = db_pool_size if db_pool_size is not None else load_config().pool_size
        anyio.to_thread.current_default_thread_limiter().total_tokens = max(
            1, min(size, MAX_WORKER_THREADS)
        )
        yield

    docs = (
        {}
        if config.enable_docs
        else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    )
    app = FastAPI(title="MoneyTrack API", version="0.1.0", lifespan=lifespan, **docs)
    app.state.config = config
    app.state.login_limiter = RateLimiter(config.login_limit_per_minute)

    app.add_exception_handler(MoneyTrackError, _on_moneytrack_error)
    app.add_exception_handler(MySQLError, _on_database_error)
    app.add_exception_handler(ConfigError, _on_config_error)
    app.add_exception_handler(RequestValidationError, _on_validation_error)
    app.include_router(routes.router)

    # Added innermost first: the last one added is the outermost layer.
    app.add_middleware(BodySizeLimit, max_bytes=config.max_body_bytes)
    app.add_middleware(
        RateLimit,
        limiter=RateLimiter(config.rate_limit_per_minute),
        trust_forwarded_for=config.trust_forwarded_for,
    )
    app.add_middleware(ErrorGuard)
    app.add_middleware(SecurityHeaders)
    return app
