"""Fixtures for tests that need a real MySQL server.

The tests drop and recreate the ``moneytrack`` database, so they only run when
``MONEYTRACK_TEST_ALLOW_DROP=yes`` and a root password are provided.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import mysql.connector
import pytest

from moneytrack import auth, config, db
from moneytrack.security import Principal, Role
from moneytrack.sqlscript import split_statements

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"
APP_USER = "moneytrack_app"
DATABASE = "moneytrack"
TABLES = (
    "audit_log",
    "budgets",
    "price_history",
    "products",
    "transactions",
    "category_rules",
    "categories",
    "accounts",
    "users",
)


def _connect(settings: dict[str, Any], database: str | None = None):
    return mysql.connector.connect(
        **settings, database=database, autocommit=True, charset="utf8mb4"
    )


def _run_script(cursor, text: str) -> None:
    for statement in split_statements(text):
        cursor.execute(statement)


@pytest.fixture(scope="session")
def admin_settings() -> dict[str, Any]:
    password = os.environ.get("MONEYTRACK_TEST_DB_ROOT_PASSWORD")
    if not password:
        pytest.skip("MONEYTRACK_TEST_DB_ROOT_PASSWORD is not set")
    if os.environ.get("MONEYTRACK_TEST_ALLOW_DROP") != "yes":
        pytest.skip(
            "Set MONEYTRACK_TEST_ALLOW_DROP=yes to let tests recreate the database"
        )
    return {
        "host": os.environ.get("MONEYTRACK_TEST_DB_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MONEYTRACK_TEST_DB_PORT", "3306")),
        "user": os.environ.get("MONEYTRACK_TEST_DB_ROOT_USER", "root"),
        "password": password,
    }


@pytest.fixture(scope="session")
def database(admin_settings: dict[str, Any]) -> dict[str, str]:
    """Create the schema and the least-privilege user exactly as production does."""
    app_password = secrets.token_hex(16)
    conn = _connect(admin_settings)
    cursor = conn.cursor()

    cursor.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
    cursor.execute("DROP USER IF EXISTS %s@%s", (APP_USER, "%"))

    _run_script(cursor, (SQL_DIR / "001_schema.sql").read_text())

    migrations_dir = SQL_DIR / "migrations"
    for migration in sorted(migrations_dir.glob("*.sql")):
        _run_script(cursor, migration.read_text())

    cursor.execute(
        "CREATE USER %s@%s IDENTIFIED BY %s REQUIRE SSL",
        (APP_USER, "%", app_password),
    )

    grants = (SQL_DIR / "002_app_grants.sql").read_text().replace("'localhost'", "'%'")
    _run_script(cursor, grants)

    cursor.close()
    conn.close()

    return {"app_password": app_password}


def admin_config(
    settings: dict[str, Any],
    database: str,
) -> config.DatabaseConfig:
    """Build database configuration using administrative credentials."""
    return config.DatabaseConfig(
        host=settings["host"],
        port=settings["port"],
        user=settings["user"],
        password=settings["password"],
        name=database,
        pool_size=1,
        ssl_disabled=True,
        ssl_ca=None,
    )


@pytest.fixture(scope="session")
def app_environment(
    database: dict[str, str], admin_settings: dict[str, Any]
) -> Iterator[None]:
    """Point the application at the test database as the least-privilege user."""
    patch = pytest.MonkeyPatch()
    patch.setenv("DB_HOST", admin_settings["host"])
    patch.setenv("DB_PORT", str(admin_settings["port"]))
    patch.setenv("DB_USER", APP_USER)
    patch.setenv("DB_PASSWORD", database["app_password"])
    patch.setenv("DB_NAME", DATABASE)
    patch.setenv("DB_SSL_DISABLED", "false")
    patch.setattr(config, "load_dotenv", lambda: None)
    config.load_config.cache_clear()
    db._get_pool.cache_clear()
    yield
    config.load_config.cache_clear()
    db._get_pool.cache_clear()
    patch.undo()


@pytest.fixture(autouse=True)
def clean_tables(database: dict[str, str], admin_settings: dict[str, Any]) -> None:
    conn = _connect(admin_settings, DATABASE)
    cursor = conn.cursor()
    cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
    for table in TABLES:
        cursor.execute(f"TRUNCATE TABLE {table}")
    cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    cursor.execute(
        "UPDATE audit_chain_head SET last_hash = REPEAT('0', 64), last_id = 0"
    )
    cursor.close()
    conn.close()


@pytest.fixture
def root_cursor(
    admin_settings: dict[str, Any], database: dict[str, str]
) -> Iterator[Any]:
    conn = _connect(admin_settings, DATABASE)
    cursor = conn.cursor(dictionary=True)
    yield cursor
    cursor.close()
    conn.close()


@pytest.fixture
def signed_in_admin(app_environment: None, monkeypatch: pytest.MonkeyPatch) -> str:
    """Create an admin user and expose its credentials the way the CLI reads them."""
    password = secrets.token_urlsafe(18)
    auth.add_user(Principal("setup", Role.ADMIN), "carol", password, "admin")
    monkeypatch.setenv("MONEYTRACK_USER", "carol")
    monkeypatch.setenv("MONEYTRACK_PASSWORD", password)
    return password


@pytest.fixture
def app_cursor(
    admin_settings: dict[str, Any], database: dict[str, str]
) -> Iterator[Any]:
    """A direct connection as the application user, for privilege tests."""
    conn = _connect(
        {
            "host": admin_settings["host"],
            "port": admin_settings["port"],
            "user": APP_USER,
            "password": database["app_password"],
        },
        DATABASE,
    )
    cursor = conn.cursor(dictionary=True)
    yield cursor
    cursor.close()
    conn.close()
