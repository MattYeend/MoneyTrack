"""Unit tests for roles, passwords and login rules (database mocked, real argon2)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from mysql.connector import errors

from moneytrack import auth
from moneytrack.errors import (
    AuthenticationError,
    DuplicateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from moneytrack.security import Principal, Role, require

CREDENTIAL = "correct horse battery"
ADMIN = Principal("root_admin", Role.ADMIN)
EDITOR = Principal("alice", Role.EDITOR)


@pytest.fixture(scope="module")
def stored_hash():
    return auth.hash_password(CREDENTIAL)


def _user(stored_hash, **overrides):
    user = {
        "id": 1,
        "username": "alice",
        "password_hash": stored_hash,
        "role": "editor",
        "active": 1,
        "failed_attempts": 0,
        "locked_until": None,
    }
    user.update(overrides)
    return user


@pytest.fixture
def world():
    """Patch the database, repository and audit writer used by auth."""

    @contextmanager
    def fake_cursor():
        yield MagicMock()

    with (
        patch("moneytrack.auth.get_cursor", side_effect=fake_cursor),
        patch("moneytrack.auth.users_repository") as repo,
        patch("moneytrack.auth.audit") as audit_mock,
    ):
        yield repo, audit_mock


def _actions(audit_mock):
    return [call.args[2] for call in audit_mock.record.call_args_list]


# Roles


def test_role_ordering_and_parsing():
    assert Role.VIEWER < Role.EDITOR < Role.ADMIN
    assert Role.parse(" Editor ") is Role.EDITOR
    with pytest.raises(ValidationError):
        Role.parse("root")


def test_require_allows_equal_or_higher_role():
    require(ADMIN, Role.EDITOR)
    require(EDITOR, Role.EDITOR)
    with pytest.raises(PermissionDeniedError, match="admin role"):
        require(EDITOR, Role.ADMIN)


# Passwords


@pytest.mark.parametrize("password", ["short", "x" * 129, "alice"])
def test_weak_passwords_rejected(password):
    with pytest.raises(ValidationError):
        auth.validate_password(password, "alice")


def test_password_equal_to_username_rejected_case_insensitively():
    with pytest.raises(ValidationError):
        auth.validate_password("Administrator1", "administrator1")


def test_hash_is_argon2id_and_salted():
    first, second = auth.hash_password(CREDENTIAL), auth.hash_password(CREDENTIAL)
    assert first.startswith("$argon2id$")
    assert first != second
    assert CREDENTIAL not in first


# Login


def test_successful_login(world, stored_hash):
    repo, audit_mock = world
    repo.get_user_for_update.return_value = _user(stored_hash)
    principal = auth.authenticate("alice", CREDENTIAL)
    assert principal == Principal("alice", Role.EDITOR)
    repo.record_success.assert_called_once()
    assert _actions(audit_mock) == ["LOGIN_SUCCESS"]


def test_wrong_password_counts_a_failure(world, stored_hash):
    repo, audit_mock = world
    repo.get_user_for_update.return_value = _user(stored_hash, failed_attempts=1)
    with pytest.raises(AuthenticationError, match=auth.GENERIC_LOGIN_ERROR):
        auth.authenticate("alice", "wrong password here")
    _, user_id, attempts, locked_until = repo.record_failure.call_args.args
    assert (user_id, attempts, locked_until) == (1, 2, None)
    assert _actions(audit_mock) == ["LOGIN_FAILED"]


def test_fifth_failure_locks_the_account(world, stored_hash):
    repo, audit_mock = world
    repo.get_user_for_update.return_value = _user(stored_hash, failed_attempts=4)
    with pytest.raises(AuthenticationError):
        auth.authenticate("alice", "wrong password here")
    _, _, attempts, locked_until = repo.record_failure.call_args.args
    assert attempts == 0  # counter restarts after the lock
    assert locked_until is not None
    assert _actions(audit_mock) == ["LOGIN_FAILED", "USER_LOCKED"]


def test_locked_account_refuses_even_the_correct_password(world, stored_hash):
    repo, audit_mock = world
    future = auth._utc_now() + timedelta(minutes=5)
    repo.get_user_for_update.return_value = _user(stored_hash, locked_until=future)
    with pytest.raises(AuthenticationError):
        auth.authenticate("alice", CREDENTIAL)
    repo.record_success.assert_not_called()
    repo.record_failure.assert_not_called()
    assert _actions(audit_mock) == ["LOGIN_BLOCKED"]


def test_expired_lock_allows_login(world, stored_hash):
    repo, _ = world
    past = auth._utc_now() - timedelta(minutes=1)
    repo.get_user_for_update.return_value = _user(stored_hash, locked_until=past)
    assert auth.authenticate("alice", CREDENTIAL).username == "alice"


@pytest.mark.parametrize(
    ("username", "user_row", "password"),
    [
        ("nobody", None, CREDENTIAL),
        ("alice", "inactive", CREDENTIAL),
        ("alice", "ok", "x" * 500),
        ("x'; DROP TABLE users;--", None, CREDENTIAL),
    ],
)
def test_every_failure_gives_the_same_message(
    world, stored_hash, username, user_row, password
):
    repo, audit_mock = world
    if user_row == "inactive":
        repo.get_user_for_update.return_value = _user(stored_hash, active=0)
    elif user_row == "ok":
        repo.get_user_for_update.return_value = _user(stored_hash)
    else:
        repo.get_user_for_update.return_value = None
    with pytest.raises(AuthenticationError) as excinfo:
        auth.authenticate(username, password)
    assert str(excinfo.value) == auth.GENERIC_LOGIN_ERROR
    assert _actions(audit_mock) == ["LOGIN_FAILED"]


def test_injection_shaped_username_never_reaches_the_database(world):
    repo, audit_mock = world
    with pytest.raises(AuthenticationError):
        auth.authenticate("x'; DROP TABLE users;--", CREDENTIAL)
    repo.get_user_for_update.assert_not_called()
    assert audit_mock.record.call_args.args[1] == "unknown"


def test_password_is_never_written_to_the_audit_log(world, stored_hash):
    repo, audit_mock = world
    repo.get_user_for_update.return_value = _user(stored_hash)
    with pytest.raises(AuthenticationError):
        auth.authenticate("alice", "wrong password here")
    assert "wrong password here" not in repr(audit_mock.record.call_args_list)


# User management


@pytest.mark.parametrize("role", [Role.VIEWER, Role.EDITOR])
def test_only_admins_manage_users(world, role):
    who = Principal("someone", role)
    for call in (
        lambda: auth.add_user(who, "bob", CREDENTIAL, "viewer"),
        lambda: auth.list_users(who),
        lambda: auth.deactivate_user(who, "bob"),
        lambda: auth.set_password(who, "bob", CREDENTIAL),
    ):
        with pytest.raises(PermissionDeniedError):
            call()


def test_add_user_stores_only_a_hash(world):
    repo, audit_mock = world
    repo.insert_user.return_value = 9
    assert auth.add_user(ADMIN, "bob", CREDENTIAL, "Viewer") == 9
    _, username, stored, role = repo.insert_user.call_args.args
    assert (username, role) == ("bob", "viewer")
    assert stored.startswith("$argon2id$") and CREDENTIAL not in stored
    assert _actions(audit_mock) == ["USER_ADD"]


def test_add_user_rejects_weak_password_before_touching_the_database(world):
    repo, _ = world
    with pytest.raises(ValidationError):
        auth.add_user(ADMIN, "bob", "short", "viewer")
    repo.insert_user.assert_not_called()


def test_add_user_duplicate(world):
    repo, _ = world
    repo.insert_user.side_effect = errors.IntegrityError(msg="dup", errno=1062)
    with pytest.raises(DuplicateError):
        auth.add_user(ADMIN, "bob", CREDENTIAL, "viewer")


def test_cannot_deactivate_yourself(world):
    with pytest.raises(ValidationError, match="own account"):
        auth.deactivate_user(ADMIN, "root_admin")


def test_cannot_deactivate_the_last_admin(world):
    repo, _ = world
    repo.get_user_for_update.return_value = {"role": "admin", "active": 1}
    repo.count_active_admins.return_value = 1
    with pytest.raises(ValidationError, match="last active admin"):
        auth.deactivate_user(ADMIN, "other_admin")
    repo.set_active.assert_not_called()


def test_deactivate_unknown_user(world):
    repo, _ = world
    repo.get_user_for_update.return_value = None
    with pytest.raises(NotFoundError):
        auth.deactivate_user(ADMIN, "ghost")


def test_deactivate_user_is_audited(world):
    repo, audit_mock = world
    repo.get_user_for_update.return_value = {"role": "viewer", "active": 1}
    auth.deactivate_user(ADMIN, "bob")
    repo.set_active.assert_called_once()
    assert _actions(audit_mock) == ["USER_DEACTIVATE"]


def test_set_password_unknown_user(world):
    repo, _ = world
    repo.set_password_hash.return_value = 0
    with pytest.raises(NotFoundError):
        auth.set_password(ADMIN, "ghost", CREDENTIAL)


def test_bootstrap_refuses_when_users_exist():
    conn, cursor = MagicMock(), MagicMock()
    conn.cursor.return_value = cursor
    with (
        patch("moneytrack.auth.connect_admin", return_value=conn),
        patch("moneytrack.auth.users_repository") as repo,
    ):
        repo.count_users.return_value = 1
        with pytest.raises(ValidationError, match="Users already exist"):
            auth.bootstrap_admin(MagicMock(name="x", user="root"), "carol", CREDENTIAL)
    conn.rollback.assert_called_once()
    repo.insert_user.assert_not_called()
