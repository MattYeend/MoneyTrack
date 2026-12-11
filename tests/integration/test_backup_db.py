"""Backups against a real MySQL server with the real mysqldump, mysql and age tools."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from moneytrack import backup, cli, config
from moneytrack.errors import BackupError

from .conftest import DATABASE, admin_config

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not all(
            shutil.which(tool) for tool in ("mysqldump", "mysql", "age", "age-keygen")
        ),
        reason="mysqldump, mysql, age and age-keygen are required",
    ),
]


def _new_identity(directory, name="identity.txt"):
    keygen = shutil.which("age-keygen")
    path = directory / name
    subprocess.run([keygen, "-o", str(path)], check=True, capture_output=True)  # noqa: S603
    path.chmod(0o600)
    recipient = subprocess.run(  # noqa: S603
        [keygen, "-y", str(path)], check=True, capture_output=True, text=True
    ).stdout.strip()
    return path, recipient


@pytest.fixture
def seeded(root_cursor, admin_settings, tmp_path):
    root_cursor.execute("INSERT INTO accounts (name) VALUES ('Current')")
    account = root_cursor.lastrowid
    for i, description in enumerate(["Coffee shop", "Salary", "Rent"]):
        root_cursor.execute(
            "INSERT INTO transactions (account_id, booked_on, description, amount_pence, dedupe_hash) "
            "VALUES (%s, '2026-12-01', %s, %s, %s)",
            (
                account,
                description,
                -100 - i,
                hashlib.sha256(str(i).encode()).hexdigest(),
            ),
        )
    identity, recipient = _new_identity(tmp_path)
    folder = tmp_path / "backups"
    return {
        "cfg": admin_config(admin_settings, DATABASE),
        "identity": identity,
        "recipient": recipient,
        "folder": folder,
        "cursor": root_cursor,
        "account": account,
    }


def _scratch_databases(cursor):
    cursor.execute("SHOW DATABASES LIKE 'moneytrack_verify_%'")
    return cursor.fetchall()


def test_backup_is_encrypted_private_and_restores_to_the_same_counts(seeded):
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    path = seeded["folder"] / result["file"]
    raw = path.read_bytes()
    assert raw.startswith(b"age-encryption.org")
    assert b"CREATE TABLE" not in raw and b"Coffee shop" not in raw
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(seeded["folder"].stat().st_mode) == 0o700
    assert not list(seeded["folder"].glob("*.partial"))

    check = backup.verify_backup(seeded["cfg"], path, seeded["identity"])
    assert check.ok and not check.drift
    assert check.restored["transactions"] == 3 == check.live["transactions"]
    assert _scratch_databases(seeded["cursor"]) == []


def test_triggers_are_restored_too(seeded):
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    path = seeded["folder"] / result["file"]
    scratch = backup.table_counts(seeded["cfg"], DATABASE, None)
    assert scratch.triggers >= 2  # the audit immutability triggers
    assert backup.verify_backup(seeded["cfg"], path, seeded["identity"]).ok


def test_changes_after_the_backup_show_up_as_drift(seeded):
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    path = seeded["folder"] / result["file"]
    seeded["cursor"].execute(
        "INSERT INTO transactions (account_id, booked_on, description, amount_pence, dedupe_hash) "
        "VALUES (%s, '2026-12-02', 'Late', -5, %s)",
        (seeded["account"], hashlib.sha256(b"late").hexdigest()),
    )
    strict = backup.verify_backup(seeded["cfg"], path, seeded["identity"])
    assert strict.ok is False and strict.drift is True
    assert strict.differences == ["transactions: backup has 3, database has 4"]
    relaxed = backup.verify_backup(
        seeded["cfg"], path, seeded["identity"], allow_drift=True
    )
    assert relaxed.ok is True and relaxed.drift is True


def test_wrong_key_fails_and_leaves_no_scratch_database(seeded, tmp_path):
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    other_identity, _ = _new_identity(tmp_path, "other.txt")
    with pytest.raises(BackupError, match="backup tool failed"):
        backup.verify_backup(
            seeded["cfg"], seeded["folder"] / result["file"], other_identity
        )
    assert _scratch_databases(seeded["cursor"]) == []


def test_a_corrupted_backup_is_detected(seeded):
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    path = seeded["folder"] / result["file"]
    data = bytearray(path.read_bytes())
    data[-20] ^= 0xFF
    path.write_bytes(bytes(data))
    with pytest.raises(BackupError):
        backup.verify_backup(seeded["cfg"], path, seeded["identity"])
    assert _scratch_databases(seeded["cursor"]) == []


def test_rotation_keeps_only_the_newest(seeded):
    start = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    for hour in range(3):
        backup.create_backup(
            seeded["cfg"], seeded["folder"], seeded["recipient"], keep=2,
            now=start + timedelta(hours=hour),
        )  # fmt: skip
    names = sorted(p.name for p in seeded["folder"].iterdir())
    assert names == [
        "moneytrack-20261201T130000Z.sql.age",
        "moneytrack-20261201T140000Z.sql.age",
    ]


def test_a_failed_dump_leaves_no_files_behind(seeded, admin_settings):
    bad = admin_config({**admin_settings, "password": "not-the-password"}, DATABASE)
    with pytest.raises(BackupError):
        backup.create_backup(bad, seeded["folder"], seeded["recipient"])
    assert list(seeded["folder"].iterdir()) == []


def test_the_database_password_never_appears_in_a_command_line(seeded, monkeypatch):
    real_popen = subprocess.Popen
    calls = []

    def spy(args, **kwargs):
        calls.append((list(args), kwargs.get("env") or {}))
        return real_popen(args, **kwargs)

    monkeypatch.setattr(backup.subprocess, "Popen", spy)
    result = backup.create_backup(seeded["cfg"], seeded["folder"], seeded["recipient"])
    backup.verify_backup(
        seeded["cfg"], seeded["folder"] / result["file"], seeded["identity"]
    )
    password = seeded["cfg"].password
    assert calls
    for args, _env in calls:
        assert password not in " ".join(args)
    assert any(env.get("MYSQL_PWD") == password for _, env in calls)


def test_cli_backup_with_verify(seeded, admin_settings, monkeypatch, capsys):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key, value in {
        "DB_HOST": admin_settings["host"], "DB_PORT": str(admin_settings["port"]),
        "DB_NAME": DATABASE, "ADMIN_DB_USER": admin_settings["user"],
        "ADMIN_DB_PASSWORD": admin_settings["password"],
    }.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("DB_USER", raising=False)
    argv = [
        "admin", "backup", "--directory", str(seeded["folder"]),
        "--recipient", seeded["recipient"], "--verify", "--identity", str(seeded["identity"]),
    ]  # fmt: skip
    assert cli.main(argv) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["verified"] is True and output["file"].endswith(".sql.age")
