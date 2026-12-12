"""Authentication, roles and user management.

Passwords are hashed with argon2id. Failed logins are counted per user and lock the
account for a while. Login outcomes are written to the audit log. Every failure
message is the same, so the caller cannot tell a wrong user from a wrong password.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from mysql.connector import Error as MySQLError

from moneytrack import audit, users_repository
from moneytrack.config import AdminConfig
from moneytrack.db import get_cursor, is_duplicate_entry
from moneytrack.errors import (
    AuthenticationError,
    DuplicateError,
    NotFoundError,
    ValidationError,
)
from moneytrack.migrations import connect_admin
from moneytrack.security import Principal, Role, require
from moneytrack.validation import validate_actor

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128  # bounds hashing work
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15
GENERIC_LOGIN_ERROR = "Invalid username or password, or the account is locked"

_hasher = PasswordHasher()  # argon2id with the library's recommended parameters

Row = dict[str, Any]


def validate_password(password: str, username: str) -> str:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValidationError(
            f"Password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters"
        )
    if password.lower() == username.lower():
        raise ValidationError("Password must not be the same as the username")
    return password


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _verify(stored_hash: str, password: str) -> bool:
    try:
        return bool(_hasher.verify(stored_hash, password))
    except (VerificationError, InvalidHashError):
        return False


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _hasher.hash("not-a-real-password")


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # database session is UTC


def authenticate(username: str, password: str) -> Principal:
    """Check credentials and return a :class:`Principal`, or raise."""
    try:
        name: str | None = validate_actor(username)
    except ValidationError:
        name = None
    too_long = len(password) > MAX_PASSWORD_LENGTH
    now = _utc_now()
    principal: Principal | None = None

    with get_cursor() as cursor:  # commits the audit rows even when login fails
        user = users_repository.get_user_for_update(cursor, name) if name else None
        audit_name = name or "unknown"
        attempted = {"attempted_username": name}
        if user is not None and user["locked_until"] and user["locked_until"] > now:
            audit.record(cursor, audit_name, "LOGIN_BLOCKED", attempted)
        elif user is None or not user["active"] or too_long:
            _verify(
                _dummy_hash(), password[: MAX_PASSWORD_LENGTH + 1]
            )  # equalise timing
            audit.record(cursor, audit_name, "LOGIN_FAILED", attempted)
        elif not _verify(str(user["password_hash"]), password):
            attempts = int(user["failed_attempts"]) + 1
            lock = attempts >= MAX_FAILED_ATTEMPTS
            users_repository.record_failure(
                cursor,
                int(user["id"]),
                0 if lock else attempts,
                now + timedelta(minutes=LOCK_MINUTES) if lock else None,
            )
            audit.record(cursor, audit_name, "LOGIN_FAILED", {"attempts": attempts})
            if lock:
                audit.record(
                    cursor, audit_name, "USER_LOCKED", {"minutes": LOCK_MINUTES}
                )
        else:
            new_hash = (
                hash_password(password)
                if _hasher.check_needs_rehash(str(user["password_hash"]))
                else None
            )
            users_repository.record_success(cursor, int(user["id"]), new_hash)
            audit.record(cursor, audit_name, "LOGIN_SUCCESS", {})
            principal = Principal(str(user["username"]), Role.parse(str(user["role"])))

    if principal is None:
        raise AuthenticationError(GENERIC_LOGIN_ERROR)
    return principal


def load_principal(username: str) -> Principal | None:
    """Look up an active user, for requests that carry a valid token.

    Reading the role from the database on every request means a deactivated user or a
    changed role takes effect immediately, even for a token that has not expired.
    """
    try:
        name = validate_actor(username)
    except ValidationError:
        return None
    with get_cursor() as cursor:
        row = users_repository.get_active_user(cursor, name)
    if row is None:
        return None
    return Principal(str(row["username"]), Role.parse(str(row["role"])))


def add_user(principal: Principal, username: str, password: str, role_name: str) -> int:
    require(principal, Role.ADMIN)
    username = validate_actor(username)
    role = Role.parse(role_name)
    password_hash = hash_password(validate_password(password, username))
    try:
        with get_cursor() as cursor:
            user_id = users_repository.insert_user(
                cursor, username, password_hash, role.name.lower()
            )
            audit.record(
                cursor,
                principal.username,
                "USER_ADD",
                {"username": username, "role": role.name.lower()},
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError(f"User already exists: {username}") from exc
        raise
    return user_id


def list_users(principal: Principal) -> list[Row]:
    require(principal, Role.ADMIN)
    with get_cursor() as cursor:
        return users_repository.list_users(cursor)


def deactivate_user(principal: Principal, username: str) -> None:
    require(principal, Role.ADMIN)
    username = validate_actor(username)
    if username == principal.username:
        raise ValidationError("You cannot deactivate your own account")
    with get_cursor() as cursor:
        target = users_repository.get_user_for_update(cursor, username)
        if target is None:
            raise NotFoundError(f"No user named {username}")
        if (
            target["role"] == "admin"
            and target["active"]
            and users_repository.count_active_admins(cursor) <= 1
        ):
            raise ValidationError("You cannot deactivate the last active admin")
        users_repository.set_active(cursor, username, active=False)
        audit.record(
            cursor, principal.username, "USER_DEACTIVATE", {"username": username}
        )


def set_password(principal: Principal, username: str, password: str) -> None:
    """Reset a password and clear any lock. Admin only."""
    require(principal, Role.ADMIN)
    username = validate_actor(username)
    password_hash = hash_password(validate_password(password, username))
    with get_cursor() as cursor:
        if users_repository.set_password_hash(cursor, username, password_hash) == 0:
            raise NotFoundError(f"No user named {username}")
        audit.record(cursor, principal.username, "PASSWORD_SET", {"username": username})


def bootstrap_admin(cfg: AdminConfig, username: str, password: str) -> None:
    """Create the first admin with the administrative database user.

    Refuses to run when any user already exists.
    """
    username = validate_actor(username)
    password_hash = hash_password(validate_password(password, username))
    conn = connect_admin(cfg)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(f"USE `{cfg.name}`")
        cursor.execute("SET time_zone = '+00:00'")
        conn.autocommit = False
        if users_repository.count_users(cursor) > 0:
            raise ValidationError(
                "Users already exist. Sign in as an admin and use `user add`."
            )
        users_repository.insert_user(cursor, username, password_hash, "admin")
        audit.record(
            cursor, f"db:{cfg.user}"[:64], "USER_BOOTSTRAP", {"username": username}
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()
