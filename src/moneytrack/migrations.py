"""Numbered SQL migrations, applied under an administrative database user."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mysql.connector
from mysql.connector import Error as MySQLError

from moneytrack.config import AdminConfig
from moneytrack.errors import MigrationError
from moneytrack.sqlscript import split_statements

MIGRATION_NAME = re.compile(r"(\d{3})_([a-z0-9_]+)\.sql")
HOST_PATTERN = re.compile(r"[A-Za-z0-9_.%:-]{1,60}")
LOCK_NAME = "moneytrack_migrate"
LOCK_TIMEOUT_SECONDS = 10

_CREATE_TRACKING_TABLE = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "version INT UNSIGNED NOT NULL, "
    "name VARCHAR(100) NOT NULL, "
    "checksum CHAR(64) NOT NULL, "
    "applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "applied_by VARCHAR(64) NOT NULL, "
    "PRIMARY KEY (version)"
    ") ENGINE = InnoDB"
)


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    path: Path
    checksum: str
    sql: str


def discover(directory: Path) -> list[Migration]:
    """Read ``NNN_description.sql`` files. Versions must run 1, 2, 3 with no gaps."""
    if not directory.is_dir():
        raise MigrationError(f"Migration directory not found: {directory}")
    found: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = MIGRATION_NAME.fullmatch(path.name)
        if match is None:
            raise MigrationError(
                f"Bad migration file name {path.name!r}; use NNN_description.sql "
                "with lower-case letters, digits and underscores"
            )
        raw = path.read_bytes()
        found.append(
            Migration(
                version=int(match.group(1)),
                name=match.group(2),
                path=path,
                checksum=hashlib.sha256(raw).hexdigest(),
                sql=raw.decode("utf-8"),
            )
        )
    versions = [m.version for m in found]
    if versions != list(range(1, len(found) + 1)):
        raise MigrationError(
            f"Migration versions must run 1 to {len(found)} with no gaps or "
            f"duplicates, found {versions}"
        )
    return found


def connect_admin(cfg: AdminConfig) -> Any:
    """Open an autocommitting administrative connection (no database selected)."""
    options: dict[str, Any] = {
        "host": cfg.host,
        "port": cfg.port,
        "user": cfg.user,
        "password": cfg.password,
        "charset": "utf8mb4",
        "connection_timeout": 10,
        "autocommit": True,
        "ssl_disabled": cfg.ssl_disabled,
    }
    if not cfg.ssl_disabled and cfg.ssl_ca:
        options["ssl_ca"] = cfg.ssl_ca
        options["ssl_verify_cert"] = True
        options["ssl_verify_identity"] = True  # the certificate must name this host
    return mysql.connector.connect(**options)


def apply_grants(cursor: Any, grants_file: Path, app_host: str) -> None:
    """Ensure the application user exists, then apply its grants."""
    if not HOST_PATTERN.fullmatch(app_host):
        raise MigrationError("Application host contains invalid characters")

    app_password = os.environ.get("MONEYTRACK_DB_PASSWORD")
    if not app_password:
        raise MigrationError("MONEYTRACK_DB_PASSWORD must be set to apply grants")

    user = f"'moneytrack_app'@'{app_host}'"

    text = grants_file.read_text(encoding="utf-8").replace(
        "'localhost'", f"'{app_host}'"
    )

    try:
        cursor.execute(
            f"CREATE USER IF NOT EXISTS {user} "
            "IDENTIFIED WITH caching_sha2_password BY %s REQUIRE SSL",
            (app_password,),
        )
        cursor.execute(
            f"ALTER USER {user} "
            "IDENTIFIED WITH caching_sha2_password BY %s REQUIRE SSL",
            (app_password,),
        )

        for statement in split_statements(text):
            cursor.execute(statement)
    except MySQLError as exc:
        raise MigrationError(f"Applying {grants_file.name} failed: {exc.msg}") from exc


def migrate(
    cfg: AdminConfig,
    directory: Path,
    grants_file: Path | None = None,
    app_host: str = "localhost",
) -> list[str]:
    """Apply pending migrations in order and return the file names applied."""
    migrations = discover(directory)
    conn = connect_admin(cfg)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{cfg.name}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
        )
        cursor.execute(f"USE `{cfg.name}`")
        cursor.execute(
            "SELECT GET_LOCK(%s, %s) AS got", (LOCK_NAME, LOCK_TIMEOUT_SECONDS)
        )
        if cursor.fetchone()["got"] != 1:
            raise MigrationError("Another migration is already running")
        try:
            applied_now = _apply_pending(cursor, cfg, migrations)
            if grants_file is not None:
                apply_grants(cursor, grants_file, app_host)
        finally:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))
            cursor.fetchall()
    finally:
        cursor.close()
        conn.close()
    return applied_now


def _apply_pending(
    cursor: Any, cfg: AdminConfig, migrations: list[Migration]
) -> list[str]:
    cursor.execute(_CREATE_TRACKING_TABLE)
    cursor.execute("SELECT version, name, checksum FROM schema_migrations")
    applied = {int(row["version"]): row for row in cursor.fetchall()}

    on_disk = {m.version for m in migrations}
    missing = sorted(set(applied) - on_disk)
    if missing:
        raise MigrationError(f"Applied migration(s) {missing} are missing from disk")

    pending: list[Migration] = []
    for migration in migrations:
        row = applied.get(migration.version)
        if row is None:
            pending.append(migration)
        elif row["checksum"] != migration.checksum:
            raise MigrationError(
                f"Migration {migration.path.name} was changed after it was applied. "
                "Add a new migration instead of editing a released one."
            )
    if pending and applied and pending[0].version < max(applied):
        raise MigrationError("A pending migration is older than one already applied")

    names: list[str] = []
    for migration in pending:
        try:
            for statement in split_statements(migration.sql):
                cursor.execute(statement)
        except (MySQLError, ValueError) as exc:
            detail = exc.msg if isinstance(exc, MySQLError) else str(exc)
            raise MigrationError(
                f"Migration {migration.path.name} failed: {detail}"
            ) from exc
        cursor.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_by) "
            "VALUES (%s, %s, %s, %s)",
            (migration.version, migration.name, migration.checksum, cfg.user),
        )
        names.append(migration.path.name)
    return names
