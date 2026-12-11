"""Migration runner tests against a real MySQL server (separate scratch database)."""

from __future__ import annotations

import mysql.connector
import pytest

from moneytrack import migrations
from moneytrack.errors import MigrationError

from .conftest import admin_config

pytestmark = pytest.mark.integration

SCRATCH = "moneytrack_migration_test"


@pytest.fixture
def scratch(admin_settings, tmp_path):
    cfg = admin_config(admin_settings, SCRATCH)
    conn = migrations.connect_admin(cfg)
    cursor = conn.cursor(dictionary=True)
    cursor.execute(f"DROP DATABASE IF EXISTS {SCRATCH}")
    yield cfg, tmp_path, cursor
    cursor.execute(f"DROP DATABASE IF EXISTS {SCRATCH}")
    cursor.close()
    conn.close()


def _write(directory, name, sql):
    (directory / name).write_text(sql)


def _versions(cursor):
    cursor.execute(
        "SELECT version, applied_by FROM moneytrack_migration_test.schema_migrations "
        "ORDER BY version"
    )
    return cursor.fetchall()


def test_applies_in_order_then_is_idempotent(scratch):
    cfg, directory, cursor = scratch
    _write(directory, "001_create.sql", "CREATE TABLE t (id INT PRIMARY KEY);\n")
    _write(directory, "002_alter.sql", "ALTER TABLE t ADD COLUMN note VARCHAR(10);\n")
    assert migrations.migrate(cfg, directory) == ["001_create.sql", "002_alter.sql"]
    assert migrations.migrate(cfg, directory) == []
    rows = _versions(cursor)
    assert [r["version"] for r in rows] == [1, 2]
    assert rows[0]["applied_by"] == cfg.user


def test_changed_checksum_is_refused(scratch):
    cfg, directory, _ = scratch
    _write(directory, "001_create.sql", "CREATE TABLE t (id INT PRIMARY KEY);\n")
    migrations.migrate(cfg, directory)
    _write(directory, "001_create.sql", "CREATE TABLE t (id BIGINT PRIMARY KEY);\n")
    with pytest.raises(MigrationError, match="001_create.sql was changed"):
        migrations.migrate(cfg, directory)


def test_failed_migration_names_the_file_and_is_not_recorded(scratch):
    cfg, directory, cursor = scratch
    _write(directory, "001_create.sql", "CREATE TABLE t (id INT PRIMARY KEY);\n")
    _write(
        directory, "002_broken.sql", "ALTER TABLE does_not_exist ADD COLUMN x INT;\n"
    )
    with pytest.raises(MigrationError, match="002_broken.sql failed"):
        migrations.migrate(cfg, directory)
    assert [r["version"] for r in _versions(cursor)] == [1]


def test_applied_migration_missing_from_disk_is_refused(scratch):
    cfg, directory, _ = scratch
    _write(directory, "001_a.sql", "CREATE TABLE a (id INT PRIMARY KEY);\n")
    _write(directory, "002_b.sql", "CREATE TABLE b (id INT PRIMARY KEY);\n")
    migrations.migrate(cfg, directory)
    (directory / "002_b.sql").unlink()
    with pytest.raises(MigrationError, match="missing from disk"):
        migrations.migrate(cfg, directory)


def test_application_user_cannot_read_migration_history(app_cursor):
    with pytest.raises(mysql.connector.Error) as excinfo:
        app_cursor.execute("SELECT * FROM schema_migrations")
    assert excinfo.value.errno == 1142


def test_grants_to_an_unknown_user_fail_and_name_the_file(scratch, monkeypatch):
    monkeypatch.setenv("MONEYTRACK_DB_PASSWORD", "integration-test-only-password")
    cfg, directory, _ = scratch
    _write(directory, "001_a.sql", "CREATE TABLE a (id INT PRIMARY KEY);\n")
    (directory / "extra").mkdir()
    grants = directory / "extra" / "grants.sql"
    grants.write_text(
        "GRANT SELECT ON moneytrack_migration_test.a TO 'no_such_user'@'localhost';\n"
    )
    with pytest.raises(
        MigrationError, match=r"Applying grants\.sql failed: .*create a user"
    ):
        migrations.migrate(cfg, directory, grants_file=grants)
