"""Price source storage against a real MySQL server."""

from __future__ import annotations

import hashlib
from unittest.mock import patch

import mysql.connector
import pytest

from moneytrack.config import FetchConfig
from moneytrack.prices import service as prices
from moneytrack.prices.fetcher import PriceReading
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
FETCH = FetchConfig(
    frozenset({"api.example.com", "shop.example.com"}), 10, 100_000, "test"
)
ER_CHECK = 3819


def _insert(cursor, name, source_type, selector, pointer):
    cursor.execute(
        "INSERT INTO products (name, url, url_hash, source_type, css_selector, json_pointer) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            name,
            f"https://x/{name}",
            hashlib.sha256(name.encode()).hexdigest(),
            source_type,
            selector,
            pointer,
        ),
    )


@pytest.mark.parametrize(
    ("source_type", "selector", "pointer"),
    [
        ("html", None, None),  # html needs a selector
        ("html", "span", "/p"),  # html must not have a pointer
        ("json", None, None),  # json needs a pointer
        ("json", "span", "/p"),  # json must not have a selector
    ],
)
def test_database_rejects_inconsistent_source_rows(
    root_cursor, source_type, selector, pointer
):
    with pytest.raises(mysql.connector.Error) as excinfo:
        _insert(root_cursor, "Bad", source_type, selector, pointer)
    assert excinfo.value.errno == ER_CHECK


def test_both_kinds_are_stored_and_listed(app_environment, root_cursor):
    with patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH):
        prices.add_product(EDITOR, "Page", "https://shop.example.com/p", "span.price")
        prices.add_product(
            EDITOR, "Api", "https://api.example.com/p/1",
            source_type="json", json_pointer="/offers/0/price",
        )  # fmt: skip
    rows = {r["name"]: r for r in prices.list_products(EDITOR)}
    assert (rows["Page"]["source_type"], rows["Page"]["css_selector"]) == (
        "html",
        "span.price",
    )
    assert (rows["Api"]["source_type"], rows["Api"]["json_pointer"]) == (
        "json",
        "/offers/0/price",
    )
    assert rows["Api"]["css_selector"] is None


def test_check_prices_hands_each_product_its_own_source(app_environment, root_cursor):
    with patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH):
        prices.add_product(EDITOR, "Page", "https://shop.example.com/p", "span.price")
        prices.add_product(
            EDITOR, "Api", "https://api.example.com/p/1",
            source_type="json", json_pointer="/price",
        )  # fmt: skip
    seen = {}

    def fake_fetch(url, source, cfg):
        seen[url] = (
            type(source).__name__,
            getattr(source, "selector", None) or source.pointer,
        )
        return PriceReading(1999, None)

    with (
        patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH),
        patch("moneytrack.prices.service.load_smtp_config", return_value=None),
        patch("moneytrack.prices.service.fetch_price", side_effect=fake_fetch),
        patch("moneytrack.prices.service.time.sleep"),
    ):
        results = prices.check_prices(EDITOR)
    assert all(r.price_pence == 1999 for r in results)
    assert seen == {
        "https://api.example.com/p/1": ("JsonPointerSource", "/price"),
        "https://shop.example.com/p": ("HtmlSelectorSource", "span.price"),
    }
