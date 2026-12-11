"""Unit tests for migration discovery, validation and configuration (no database)."""

from __future__ import annotations

import pytest

from moneytrack import config, migrations
from moneytrack.errors import MigrationError


def _write(directory, name, sql="SELECT 1;\n"):
    (directory / name).write_text(sql)


def test_discover_orders_migrations_and_hashes_content(tmp_path):
    _write(tmp_path, "002_add_index.sql", "SELECT 2;\n")
    _write(tmp_path, "001_initial_schema.sql", "SELECT 1;\n")
    found = migrations.discover(tmp_path)
    assert [m.version for m in found] == [1, 2]
    assert found[0].name == "initial_schema"
    assert len(found[0].checksum) == 64
    assert found[0].checksum != found[1].checksum


def test_checksum_changes_when_file_changes(tmp_path):
    _write(tmp_path, "001_a.sql", "SELECT 1;\n")
    before = migrations.discover(tmp_path)[0].checksum
    _write(tmp_path, "001_a.sql", "SELECT 2;\n")
    assert migrations.discover(tmp_path)[0].checksum != before


@pytest.mark.parametrize("name", ["1_a.sql", "001-a.sql", "001_A.sql", "001_a b.sql"])
def test_bad_file_names_rejected(tmp_path, name):
    _write(tmp_path, name)
    with pytest.raises(MigrationError, match="Bad migration file name"):
        migrations.discover(tmp_path)


def test_gaps_rejected(tmp_path):
    _write(tmp_path, "001_a.sql")
    _write(tmp_path, "003_c.sql")
    with pytest.raises(MigrationError, match="no gaps"):
        migrations.discover(tmp_path)


def test_duplicate_versions_rejected(tmp_path):
    _write(tmp_path, "001_a.sql")
    _write(tmp_path, "001_b.sql")
    with pytest.raises(MigrationError, match="no gaps or duplicates"):
        migrations.discover(tmp_path)


def test_missing_directory_rejected(tmp_path):
    with pytest.raises(MigrationError, match="not found"):
        migrations.discover(tmp_path / "nope")


def test_real_migrations_directory_is_valid():
    found = migrations.discover(
        migrations.Path(__file__).resolve().parents[1] / "sql" / "migrations"
    )
    assert found[0].name == "initial_schema"


@pytest.mark.parametrize("host", ["", "x'; DROP USER 'a", "a b", "h" * 61])
def test_grants_host_validated(tmp_path, host):
    grants = tmp_path / "grants.sql"
    grants.write_text("GRANT SELECT ON a.b TO 'moneytrack_app'@'localhost';\n")
    with pytest.raises(MigrationError, match="invalid characters"):
        migrations.apply_grants(object(), grants, host)


def test_grants_host_is_rewritten(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEYTRACK_DB_PASSWORD", "unit-test-only-password")
    grants = tmp_path / "grants.sql"
    grants.write_text("GRANT SELECT ON a.b TO 'moneytrack_app'@'localhost';\n")
    executed: list[str] = []

    class Cursor:
        def execute(self, statement, params=None):
            executed.append(statement)

    migrations.apply_grants(Cursor(), grants, "%")

    grant_statements = [s for s in executed if s.startswith("GRANT")]
    assert grant_statements == ["GRANT SELECT ON a.b TO 'moneytrack_app'@'%'"]
    assert not any("localhost" in s for s in executed)


def _env(monkeypatch, **values):
    for key in ("ADMIN_DB_USER", "ADMIN_DB_PASSWORD", "DB_USER", "DB_NAME", "DB_HOST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_admin_user_must_differ_from_app_user(monkeypatch):
    _env(
        monkeypatch,
        ADMIN_DB_USER="same",
        ADMIN_DB_PASSWORD="p",
        DB_USER="same",
        DB_NAME="moneytrack",
        DB_HOST="h",
    )
    with pytest.raises(config.ConfigError, match="different"):
        config.load_admin_config()


def test_admin_config_rejects_unsafe_database_name(monkeypatch):
    _env(
        monkeypatch,
        ADMIN_DB_USER="admin",
        ADMIN_DB_PASSWORD="p",
        DB_NAME="a`; DROP DATABASE x; --",
        DB_HOST="h",
    )
    with pytest.raises(config.ConfigError, match="DB_NAME"):
        config.load_admin_config()


def test_admin_password_not_in_repr(monkeypatch):
    _env(
        monkeypatch,
        ADMIN_DB_USER="admin",
        ADMIN_DB_PASSWORD="super-secret",
        DB_NAME="moneytrack",
        DB_HOST="h",
    )
    assert "super-secret" not in repr(config.load_admin_config())


def test_grants_require_the_application_password(tmp_path, monkeypatch):
    monkeypatch.delenv("MONEYTRACK_DB_PASSWORD", raising=False)
    grants = tmp_path / "grants.sql"
    grants.write_text("GRANT SELECT ON a.b TO 'moneytrack_app'@'localhost';\n")

    class Cursor:
        def execute(self, statement, params=None):
            raise AssertionError("No SQL may run without a password")

    with pytest.raises(migrations.MigrationError, match="MONEYTRACK_DB_PASSWORD"):
        migrations.apply_grants(Cursor(), grants, "%")


def test_create_user_passes_the_password_as_a_bind_parameter(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEYTRACK_DB_PASSWORD", "unit-test-only-password")
    grants = tmp_path / "grants.sql"
    grants.write_text("GRANT SELECT ON a.b TO 'moneytrack_app'@'localhost';\n")
    calls: list[tuple[str, object]] = []

    class Cursor:
        def execute(self, statement, params=None):
            calls.append((statement, params))

    migrations.apply_grants(Cursor(), grants, "%")

    create_user = [c for c in calls if c[0].startswith("CREATE USER")]
    assert len(create_user) == 1
    statement, params = create_user[0]
    assert "unit-test-only-password" not in statement
    assert params == ("unit-test-only-password",)
