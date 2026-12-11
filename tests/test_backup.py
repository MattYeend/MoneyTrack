"""Unit tests for backup command construction, validation and rotation."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from moneytrack import backup
from moneytrack.config import AdminConfig
from moneytrack.errors import BackupError

SECRET = "super-secret-db-password"
RECIPIENT = "age1" + "q" * 58


def _cfg(**overrides):
    values = {
        "host": "db.example.com", "port": 3306, "user": "backup_admin",
        "password": SECRET, "name": "moneytrack", "ssl_disabled": False, "ssl_ca": None,
    }  # fmt: skip
    values.update(overrides)
    return AdminConfig(**values)


@pytest.fixture(autouse=True)
def fake_tools(monkeypatch):
    monkeypatch.setattr(backup.shutil, "which", lambda name: f"/usr/bin/{name}")


# Recipient and command construction


@pytest.mark.parametrize(
    "bad", ["", "age1short", "ssh-rsa AAAA", "AGE-SECRET-KEY-1ABC", "age1" + "Q" * 58]
)
def test_bad_recipients_rejected(bad):
    with pytest.raises(BackupError):
        backup.validate_recipient(bad)


def test_valid_recipient_accepted():
    assert backup.validate_recipient(f" {RECIPIENT} ") == RECIPIENT


def test_dump_command_is_a_list_with_safe_options_and_no_secret():
    command = backup.dump_command(_cfg())
    assert command[0] == "/usr/bin/mysqldump"
    for flag in ("--single-transaction", "--routines", "--triggers"):
        assert flag in command
    assert command[-1] == "moneytrack"
    assert SECRET not in " ".join(command)
    assert all(isinstance(part, str) for part in command)


def test_password_is_only_in_the_child_environment():
    env = backup.process_env(_cfg())
    assert env["MYSQL_PWD"] == SECRET


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, ["--ssl-mode=REQUIRED"]),
        (
            {"ssl_ca": "/certs/ca.pem"},
            ["--ssl-mode=VERIFY_IDENTITY", "--ssl-ca=/certs/ca.pem"],
        ),
        ({"ssl_disabled": True}, ["--ssl-mode=DISABLED"]),
    ],
)
def test_tls_flags_follow_the_configuration(overrides, expected):
    command = backup.dump_command(_cfg(**overrides))
    assert all(flag in command for flag in expected)


def test_docker_mode_runs_inside_the_service_and_forwards_the_password_by_name():
    command = backup.dump_command(_cfg(), docker_service="db")
    assert command[:6] == [
        "/usr/bin/docker",
        "compose",
        "exec",
        "-T",
        "-e",
        "MYSQL_PWD",
    ]
    assert "db" in command and "mysqldump" in command
    assert "--host" not in command  # local socket inside the container
    assert SECRET not in " ".join(command)


def test_docker_service_name_validated():
    with pytest.raises(BackupError):
        backup.dump_command(_cfg(), docker_service="db; rm -rf /")


def test_missing_tool_is_reported(monkeypatch):
    monkeypatch.setattr(backup.shutil, "which", lambda name: None)
    with pytest.raises(BackupError, match="age is not installed"):
        backup._tool("age")


# Folder, file names and rotation


def test_new_folder_is_private(tmp_path):
    folder = backup.prepare_directory(tmp_path / "backups")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_folder_open_to_others_is_refused(tmp_path):
    folder = tmp_path / "open"
    folder.mkdir()
    folder.chmod(0o755)
    with pytest.raises(BackupError, match="chmod 700"):
        backup.prepare_directory(folder)


def test_symlinked_folder_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(BackupError, match="symbolic link"):
        backup.prepare_directory(link)


def test_file_name_is_utc_and_sortable():
    name = backup.backup_filename(datetime(2026, 12, 9, 8, 7, 6, tzinfo=UTC))
    assert name == "moneytrack-20261209T080706Z.sql.age"
    assert backup.BACKUP_NAME.fullmatch(name)


def test_rotation_keeps_newest_and_ignores_other_files():
    names = [f"moneytrack-2026120{d}T000000Z.sql.age" for d in range(1, 6)]
    names += [
        "notes.txt",
        "moneytrack-20261201T000000Z.sql.age.partial",
        "other.sql.age",
    ]
    assert backup.select_for_deletion(names, keep=2) == names[:3]
    assert backup.select_for_deletion(names, keep=10) == []


def test_keep_must_be_positive():
    with pytest.raises(BackupError):
        backup.select_for_deletion([], keep=0)


def test_rotate_deletes_only_matching_old_files(tmp_path):
    for day in range(1, 5):
        (tmp_path / f"moneytrack-2026120{day}T000000Z.sql.age").write_text("x")
    (tmp_path / "keep-me.txt").write_text("x")
    assert backup.rotate(tmp_path, keep=2) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "keep-me.txt",
        "moneytrack-20261203T000000Z.sql.age",
        "moneytrack-20261204T000000Z.sql.age",
    ]


def test_identity_file_must_be_private(tmp_path):
    identity = tmp_path / "key.txt"
    identity.write_text("AGE-SECRET-KEY-1X")
    identity.chmod(0o644)
    with pytest.raises(BackupError, match="chmod 600"):
        backup._check_identity_file(identity)
    identity.chmod(0o600)
    assert backup._check_identity_file(identity) == identity


# Comparison


def test_compare_counts_reports_each_difference():
    restored = backup.TableCounts({"a": 1, "b": 2}, triggers=2)
    live = backup.TableCounts({"a": 1, "b": 3, "c": 0}, triggers=1)
    assert backup.compare_counts(restored, live) == [
        "b: backup has 2, database has 3",
        "c: backup has None, database has 0",
        "triggers: backup has 2, database has 1",
    ]
    assert backup.compare_counts(restored, restored) == []


@pytest.mark.parametrize(
    "name", ["a`; DROP DATABASE x; --", "a b", "", "x" * 65, "a'b"]
)
def test_identifiers_are_validated_before_use_in_sql(name):
    for builder in (
        lambda: backup._tables_sql(name),
        lambda: backup._count_sql("moneytrack", name),
        lambda: backup._triggers_sql(name),
    ):
        with pytest.raises(BackupError):
            builder()


def test_create_backup_refuses_a_bad_recipient_before_running_anything(tmp_path):
    with patch("moneytrack.backup._run_pipeline") as run:
        with pytest.raises(BackupError):
            backup.create_backup(_cfg(), tmp_path / "b", "not-a-key")
        run.assert_not_called()
    assert not (tmp_path / "b").exists()


def test_partial_file_is_removed_when_the_pipeline_fails(tmp_path):
    folder = tmp_path / "b"
    with (
        patch("moneytrack.backup._run_pipeline", side_effect=BackupError("boom")),
        pytest.raises(BackupError, match="boom"),
    ):
        backup.create_backup(_cfg(), folder, RECIPIENT)
    assert list(folder.iterdir()) == []
    assert os.path.isdir(folder)
