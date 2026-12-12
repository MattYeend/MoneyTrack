"""Parameterised data access for users."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from mysql.connector.abstracts import MySQLCursorAbstract

Row = dict[str, Any]


def get_user_for_update(cursor: MySQLCursorAbstract, username: str) -> Row | None:
    """Lock the user row so concurrent logins count failures correctly."""
    cursor.execute(
        "SELECT id, username, password_hash, role, active, failed_attempts, "
        "locked_until FROM users WHERE username = %s FOR UPDATE",
        (username,),
    )
    return cursor.fetchone()


def insert_user(
    cursor: MySQLCursorAbstract, username: str, password_hash: str, role: str
) -> int:
    cursor.execute(
        "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s)",
        (username, password_hash, role),
    )
    return int(cursor.lastrowid)


def count_users(cursor: MySQLCursorAbstract) -> int:
    cursor.execute("SELECT COUNT(*) AS total FROM users")
    return int(cursor.fetchone()["total"])


def count_active_admins(cursor: MySQLCursorAbstract) -> int:
    cursor.execute(
        "SELECT COUNT(*) AS total FROM users WHERE role = 'admin' AND active = 1"
    )
    return int(cursor.fetchone()["total"])


def list_users(cursor: MySQLCursorAbstract) -> list[Row]:
    cursor.execute(
        "SELECT id, username, role, active, locked_until, created_at "
        "FROM users ORDER BY username"
    )
    return cursor.fetchall()


def record_failure(
    cursor: MySQLCursorAbstract,
    user_id: int,
    attempts: int,
    locked_until: datetime | None,
) -> None:
    cursor.execute(
        "UPDATE users SET failed_attempts = %s, locked_until = %s WHERE id = %s",
        (attempts, locked_until, user_id),
    )


def record_success(
    cursor: MySQLCursorAbstract, user_id: int, new_hash: str | None
) -> None:
    cursor.execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL, "
        "password_hash = COALESCE(%s, password_hash) WHERE id = %s",
        (new_hash, user_id),
    )


def set_active(cursor: MySQLCursorAbstract, username: str, active: bool) -> int:
    cursor.execute(
        "UPDATE users SET active = %s WHERE username = %s",
        (1 if active else 0, username),
    )
    return int(cursor.rowcount)


def set_password_hash(
    cursor: MySQLCursorAbstract, username: str, password_hash: str
) -> int:
    cursor.execute(
        "UPDATE users SET password_hash = %s, failed_attempts = 0, "
        "locked_until = NULL WHERE username = %s",
        (password_hash, username),
    )
    return int(cursor.rowcount)


def get_active_user(cursor: MySQLCursorAbstract, username: str) -> Row | None:
    cursor.execute(
        "SELECT username, role FROM users WHERE username = %s AND active = 1",
        (username,),
    )
    return cursor.fetchone()
