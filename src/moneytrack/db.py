"""Secure MySQL connection pool."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from mysql.connector import Error as MySQLError
from mysql.connector import pooling
from mysql.connector.abstracts import MySQLCursorAbstract

from moneytrack.config import load_config

ER_DUP_ENTRY = 1062


def is_duplicate_entry(exc: MySQLError) -> bool:
    """Return True when the error is a unique-key violation."""
    return exc.errno == ER_DUP_ENTRY


@lru_cache(maxsize=1)
def _get_pool() -> pooling.MySQLConnectionPool:
    cfg = load_config()
    options: dict[str, Any] = {
        "host": cfg.host,
        "port": cfg.port,
        "user": cfg.user,
        "password": cfg.password,
        "database": cfg.name,
        "charset": "utf8mb4",
        "connection_timeout": 10,
        "autocommit": False,
        "time_zone": "+00:00",
        "ssl_disabled": cfg.ssl_disabled,
    }
    if not cfg.ssl_disabled and cfg.ssl_ca:
        options["ssl_ca"] = cfg.ssl_ca
        options["ssl_verify_cert"] = True
        options["ssl_verify_identity"] = True  # the certificate must name this host
    return pooling.MySQLConnectionPool(
        pool_name="moneytrack_pool", pool_size=cfg.pool_size, **options
    )


@contextmanager
def get_cursor() -> Iterator[MySQLCursorAbstract]:
    """Yield a dictionary cursor inside a transaction."""
    conn = _get_pool().get_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        yield cursor
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()
