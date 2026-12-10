"""Authentication and role tests against a real MySQL server with real argon2."""

from __future__ import annotations

import json

import mysql.connector
import pytest

from moneytrack import audit, auth, cli
from moneytrack.errors import (
    AuthenticationError,
    PermissionDeniedError,
    ValidationError,
)
from moneytrack.security import Principal, Role

from .conftest import admin_config

pytestmark = pytest.mark.integration

ADMIN = Principal("root_admin", Role.ADMIN)
CREDENTIAL = "correct horse battery"


def _actions(root_cursor):
    root_cursor.execute("SELECT action FROM audit_log ORDER BY id")
    return [row["action"] for row in root_cursor.fetchall()]


@pytest.fixture
def alice(app_environment):
    auth.add_user(ADMIN, "alice", CREDENTIAL, "editor")


def test_login_success_returns_role_and_is_audited(alice, root_cursor):
    principal = auth.authenticate("alice", CREDENTIAL)
    assert principal == Principal("alice", Role.EDITOR)
    assert _actions(root_cursor) == ["USER_ADD", "LOGIN_SUCCESS"]
    assert audit.verify(ADMIN).ok is True


def test_password_is_stored_only_as_an_argon2id_hash(alice, root_cursor):
    root_cursor.execute("SELECT password_hash FROM users WHERE username = 'alice'")
    stored = root_cursor.fetchone()["password_hash"]
    assert stored.startswith("$argon2id$")
    assert CREDENTIAL not in stored


def test_failed_logins_are_counted_audited_and_committed(alice, root_cursor):
    with pytest.raises(AuthenticationError):
        auth.authenticate("alice", "wrong password here")
    root_cursor.execute("SELECT failed_attempts FROM users WHERE username = 'alice'")
    assert root_cursor.fetchone()["failed_attempts"] == 1  # survived the exception
    assert _actions(root_cursor)[-1] == "LOGIN_FAILED"


def test_account_locks_after_five_failures_then_admin_unlocks(alice, root_cursor):
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            auth.authenticate("alice", "wrong password here")
    assert "USER_LOCKED" in _actions(root_cursor)
    with pytest.raises(AuthenticationError):  # correct password, but locked
        auth.authenticate("alice", CREDENTIAL)
    assert _actions(root_cursor)[-1] == "LOGIN_BLOCKED"
    auth.set_password(ADMIN, "alice", "a brand new password")
    assert auth.authenticate("alice", "a brand new password").username == "alice"


def test_success_resets_the_failure_counter(alice, root_cursor):
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            auth.authenticate("alice", "wrong password here")
    auth.authenticate("alice", CREDENTIAL)
    root_cursor.execute("SELECT failed_attempts FROM users WHERE username = 'alice'")
    assert root_cursor.fetchone()["failed_attempts"] == 0


def test_unknown_user_and_deactivated_user_look_the_same(alice, root_cursor):
    auth.add_user(ADMIN, "bob", CREDENTIAL, "viewer")
    auth.deactivate_user(ADMIN, "bob")
    messages = set()
    for name in ("nobody", "bob"):
        with pytest.raises(AuthenticationError) as excinfo:
            auth.authenticate(name, CREDENTIAL)
        messages.add(str(excinfo.value))
    assert messages == {auth.GENERIC_LOGIN_ERROR}


def test_last_admin_cannot_be_deactivated(app_environment):
    auth.add_user(ADMIN, "carol", CREDENTIAL, "admin")
    with pytest.raises(ValidationError, match="last active admin"):
        auth.deactivate_user(Principal("dave", Role.ADMIN), "carol")


def test_application_user_cannot_delete_users(app_cursor):
    with pytest.raises(mysql.connector.Error) as excinfo:
        app_cursor.execute("DELETE FROM users")
    assert excinfo.value.errno == 1142


def test_bootstrap_creates_the_first_admin_once(
    app_environment, admin_settings, root_cursor
):
    cfg = admin_config(admin_settings, "moneytrack")
    auth.bootstrap_admin(cfg, "first_admin", CREDENTIAL)
    assert auth.authenticate("first_admin", CREDENTIAL).role is Role.ADMIN
    with pytest.raises(ValidationError, match="Users already exist"):
        auth.bootstrap_admin(cfg, "second_admin", CREDENTIAL)
    assert audit.verify(ADMIN).ok is True  # bootstrap wrote a valid chained row


def test_roles_are_enforced_in_the_cli(app_environment, monkeypatch, capsys):
    auth.add_user(ADMIN, "vera", CREDENTIAL, "viewer")
    monkeypatch.setenv("MONEYTRACK_USER", "vera")
    monkeypatch.setenv("MONEYTRACK_PASSWORD", CREDENTIAL)
    assert cli.main(["finance", "transactions"]) == 0
    assert cli.main(["finance", "add-account", "Savings"]) == cli.EXIT_DENIED
    assert cli.main(["audit", "verify"]) == cli.EXIT_DENIED
    assert "editor role" in capsys.readouterr().err


def test_cli_login_failure_exit_code(alice, monkeypatch, capsys):
    monkeypatch.setenv("MONEYTRACK_USER", "alice")
    monkeypatch.setenv("MONEYTRACK_PASSWORD", "wrong password here")
    assert cli.main(["finance", "transactions"]) == cli.EXIT_DENIED
    assert auth.GENERIC_LOGIN_ERROR in capsys.readouterr().err


def test_cli_user_management_by_an_admin(signed_in_admin, monkeypatch, capsys):
    monkeypatch.setenv("NEW_USER_PASSWORD", CREDENTIAL)
    argv = [
        "user",
        "add",
        "erin",
        "--role",
        "editor",
        "--password-env",
        "NEW_USER_PASSWORD",
    ]
    assert cli.main(argv) == 0
    capsys.readouterr()
    assert cli.main(["user", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert {row["username"] for row in listed} == {"carol", "erin"}
    assert all("password_hash" not in row for row in listed)
    with pytest.raises(PermissionDeniedError):
        auth.add_user(auth.authenticate("erin", CREDENTIAL), "x1", CREDENTIAL, "viewer")
