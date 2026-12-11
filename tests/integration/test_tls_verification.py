"""Certificate and host name verification against a TLS-only MySQL server.

Needs a server started with the certificates from ``scripts/generate_certs.sh`` and
``--require-secure-transport=ON``. Set MONEYTRACK_TEST_TLS_PORT, _CA, _WRONG_CA (a CA
that did not sign the server certificate) and _ROOT_PASSWORD. The certificate names
``db`` and ``localhost`` but not ``127.0.0.1``.
"""

from __future__ import annotations

import os

import mysql.connector
import pytest

from moneytrack import migrations
from moneytrack.config import AdminConfig

pytestmark = pytest.mark.integration

ER_SECURE_TRANSPORT_REQUIRED = 3159
ER_AUTH_REQUIRES_SECURE_CONNECTION = 2061


@pytest.fixture(scope="module")
def target():
    names = ("PORT", "CA", "WRONG_CA", "ROOT_PASSWORD")
    values = {n: os.environ.get(f"MONEYTRACK_TEST_TLS_{n}") for n in names}
    if not all(values.values()):
        pytest.skip("Set MONEYTRACK_TEST_TLS_PORT, _CA, _WRONG_CA and _ROOT_PASSWORD")
    return values


def _connect(target, host="localhost", ca=None, ssl_disabled=False):
    cfg = AdminConfig(
        host,
        int(target["PORT"]),
        "root",
        target["ROOT_PASSWORD"],
        "mysql",
        ssl_disabled,
        ca,
    )
    return migrations.connect_admin(cfg)


def _status(conn, name):
    cursor = conn.cursor()
    cursor.execute("SHOW SESSION STATUS LIKE %s", (name,))
    return cursor.fetchone()[1]


def test_correct_ca_and_host_name_connects_over_modern_tls(target):
    conn = _connect(target, ca=target["CA"])
    assert _status(conn, "Ssl_version") in {"TLSv1.2", "TLSv1.3"}
    assert _status(conn, "Ssl_cipher")
    conn.close()


def test_certificate_from_another_ca_is_refused(target):
    with pytest.raises(mysql.connector.Error):
        _connect(target, ca=target["WRONG_CA"])


def test_host_name_missing_from_the_certificate_is_refused(target):
    # Same server and same CA, but 127.0.0.1 is not a name in the certificate.
    with pytest.raises(mysql.connector.Error):
        _connect(target, host="127.0.0.1", ca=target["CA"])


def test_plain_text_connections_are_refused_by_the_server(target):
    with pytest.raises(mysql.connector.Error) as excinfo:
        _connect(target, ssl_disabled=True)

    assert excinfo.value.errno in {
        ER_SECURE_TRANSPORT_REQUIRED,
        ER_AUTH_REQUIRES_SECURE_CONNECTION,
    }
