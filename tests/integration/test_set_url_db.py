"""Changing a product URL against a real MySQL server."""

from __future__ import annotations

import hashlib
from unittest.mock import patch

import pytest

from moneytrack.config import FetchConfig
from moneytrack.errors import DuplicateError
from moneytrack.prices import service as prices
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
FETCH = FetchConfig(frozenset({"shop.example.com"}), 10, 100_000, "test")


def _add(root_cursor, name, url, last_alert=None):
    root_cursor.execute(
        "INSERT INTO products (name, url, url_hash, css_selector, last_alert_pence) "
        "VALUES (%s, %s, %s, 'span.price', %s)",
        (name, url, hashlib.sha256(url.encode()).hexdigest(), last_alert),
    )


def test_url_and_hash_are_updated_and_alert_memory_is_cleared(
    app_environment, root_cursor
):
    _add(root_cursor, "Kettle", "https://shop.example.com/old", last_alert=2400)
    with patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH):
        prices.set_url(EDITOR, "Kettle", "https://shop.example.com/new")
    root_cursor.execute("SELECT url, url_hash, last_alert_pence FROM products")
    row = root_cursor.fetchone()
    assert row["url"] == "https://shop.example.com/new"
    assert (
        row["url_hash"] == hashlib.sha256(b"https://shop.example.com/new").hexdigest()
    )
    assert row["last_alert_pence"] is None
    root_cursor.execute(
        "SELECT detail FROM audit_log WHERE action = 'PRODUCT_URL_CHANGE'"
    )
    assert "new" not in str(root_cursor.fetchone()["detail"])  # host only, no path


def test_moving_onto_another_products_url_is_refused(app_environment, root_cursor):
    _add(root_cursor, "Kettle", "https://shop.example.com/a")
    _add(root_cursor, "Toaster", "https://shop.example.com/b")
    with (
        patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH),
        pytest.raises(DuplicateError),
    ):
        prices.set_url(EDITOR, "Toaster", "https://shop.example.com/a")
    root_cursor.execute("SELECT url FROM products WHERE name = 'Toaster'")
    assert root_cursor.fetchone()["url"] == "https://shop.example.com/b"
