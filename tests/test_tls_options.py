"""The database connection must verify both the certificate chain and the host name."""

from __future__ import annotations

import pytest

from moneytrack import db, migrations
from moneytrack.config import AdminConfig, DatabaseConfig


def _db_config(**overrides):
    values = {
        "host": "db", "port": 3306, "user": "app", "password": "p", "name": "n",
        "pool_size": 2, "ssl_disabled": False, "ssl_ca": None,
    }  # fmt: skip
    values.update(overrides)
    return DatabaseConfig(**values)


def _pool_options(monkeypatch, cfg):
    captured = {}
    monkeypatch.setattr(db, "load_config", lambda: cfg)
    monkeypatch.setattr(
        db.pooling, "MySQLConnectionPool", lambda **kw: captured.update(kw) or object()
    )
    db._get_pool.cache_clear()
    db._get_pool()
    db._get_pool.cache_clear()
    return captured


def test_ca_turns_on_chain_and_hostname_verification(monkeypatch):
    options = _pool_options(monkeypatch, _db_config(ssl_ca="/run/certs/ca.pem"))
    assert options["ssl_ca"] == "/run/certs/ca.pem"
    assert options["ssl_verify_cert"] is True
    assert options["ssl_verify_identity"] is True
    assert options["ssl_disabled"] is False


def test_without_a_ca_tls_is_used_but_not_verified(monkeypatch):
    options = _pool_options(monkeypatch, _db_config())
    assert options["ssl_disabled"] is False
    assert "ssl_verify_cert" not in options
    assert "ssl_verify_identity" not in options


def test_disabled_tls_ignores_the_ca(monkeypatch):
    options = _pool_options(
        monkeypatch, _db_config(ssl_disabled=True, ssl_ca="/ca.pem")
    )
    assert options["ssl_disabled"] is True
    assert "ssl_ca" not in options


@pytest.mark.parametrize(("ca", "expected"), [("/ca.pem", True), (None, False)])
def test_admin_connection_verifies_the_same_way(monkeypatch, ca, expected):
    captured = {}
    monkeypatch.setattr(
        migrations.mysql.connector,
        "connect",
        lambda **kw: captured.update(kw) or object(),
    )
    cfg = AdminConfig("db", 3306, "root", "p", "n", False, ca)
    migrations.connect_admin(cfg)
    assert captured.get("ssl_verify_cert", False) is expected
    assert captured.get("ssl_verify_identity", False) is expected
