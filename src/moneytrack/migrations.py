"""Database migration runner using administrative MySQL credentials."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import mysql.connector
from mysql.connector.connection import MySQLConnection

from moneytrack.config import DatabaseConfig
from moneytrack.sqlscript import split_statements

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "sql" / "migrations"


def connect_admin(config: DatabaseConfig) -> MySQLConnection:
    """Connect using administrative database credentials."""
    options: dict[str, Any] = {
        "host": config.host,
        "port": config.port,
        "user": config.user,
        "password": config.password,
        "database": config.name,
        "charset": "utf8mb4",
        "connection_timeout": 10,
        "autocommit": False,
        "ssl_disabled": config.ssl_disabled,
    }

    if not config.ssl_disabled and config.ssl_ca:
        options["ssl_ca"] = config.ssl_ca
        options["ssl_verify_cert"] = True

    return mysql.connector.connect(**options)


def migrate(
    config: DatabaseConfig,
    directory: Path | None = None,
) -> list[str]:
    """Apply pending SQL migrations and return their filenames."""
    directory = directory or MIGRATIONS_DIR

    if not directory.is_dir():
        raise FileNotFoundError(f"Migration directory not found: {directory}")

    connection = connect_admin(config)
    cursor = connection.cursor()
    applied: list[str] = []

    try:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename VARCHAR(255) NOT NULL,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (filename)
            ) ENGINE = InnoDB
            """
        )

        connection.commit()

        for path in sorted(directory.glob("*.sql")):
            cursor.execute(
                "SELECT filename FROM schema_migrations WHERE filename = %s",
                (path.name,),
            )

            if cursor.fetchone() is not None:
                continue

            statements = split_statements(path.read_text(encoding="utf-8"))

            for statement in statements:
                cursor.execute(statement)

            cursor.execute(
                "INSERT INTO schema_migrations (filename) VALUES (%s)",
                (path.name,),
            )

            connection.commit()
            applied.append(path.name)

    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()

    return applied
