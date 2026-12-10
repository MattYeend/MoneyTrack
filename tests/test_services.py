"""Service-layer tests with the database mocked out."""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from mysql.connector import errors

from moneytrack.config import FetchConfig
from moneytrack.errors import (
    DuplicateError,
    FetchError,
    NotFoundError,
    ValidationError,
)
from moneytrack.finance import service as finance
from moneytrack.prices import service as prices
from moneytrack.validation import month_bounds, parse_month


@contextmanager
def _fake_cursor(cursor):
    yield cursor


def _patched(module, cursor):
    return patch(f"{module}.get_cursor", side_effect=lambda: _fake_cursor(cursor))


def test_add_account_duplicate():
    cursor = MagicMock()
    cursor.execute.side_effect = errors.IntegrityError(msg="dup", errno=1062)
    with _patched("moneytrack.finance.service", cursor), pytest.raises(DuplicateError):
        finance.add_account("alice", "Current")


def test_add_account_rejects_injection_shaped_name():
    with pytest.raises(ValidationError):
        finance.add_account("alice", "x'; DROP TABLE accounts;--")


def test_import_unknown_account(tmp_path):
    path = tmp_path / "s.csv"
    path.write_text("date,description,amount\n2026-12-01,Coffee,-2\n")
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    with _patched("moneytrack.finance.service", cursor), pytest.raises(NotFoundError):
        finance.import_statement("alice", "Missing", path)


def test_import_counts_skipped_duplicates(tmp_path):
    path = tmp_path / "s.csv"
    path.write_text(
        "date,description,amount\n2026-12-01,Coffee,-2\n2026-12-02,Tea,-1\n"
    )
    cursor = MagicMock()
    cursor.fetchall.return_value = []
    cursor.fetchone.side_effect = [{"id": 1}, {"total": 0}, {"total": 1}]
    with (
        _patched("moneytrack.finance.service", cursor),
        patch("moneytrack.finance.service.audit"),
    ):
        result = finance.import_statement("alice", "Current", path)
    assert result == {"rows": 2, "imported": 1, "skipped_duplicates": 1}


def test_match_category_prefers_first_rule():
    rules = [
        {"category_id": 2, "pattern": "tesco express"},
        {"category_id": 1, "pattern": "tesco"},
    ]
    assert finance._match_category(rules, "TESCO EXPRESS 99") == 2
    assert finance._match_category(rules, "Unknown shop") is None


def test_monthly_report_totals():
    cursor = MagicMock()
    cursor.fetchone.return_value = {"income_pence": 250000, "spent_pence": 2345}
    cursor.fetchall.return_value = [
        {"category": "Groceries", "spent_pence": 2345, "transactions": 1}
    ]
    with _patched("moneytrack.finance.service", cursor):
        report = finance.monthly_report("2026-12")
    assert report["net_pence"] == 247655
    assert report["categories"][0]["category"] == "Groceries"


def test_month_bounds_roll_over_year():
    start, end = month_bounds(parse_month("2026-12"))
    assert (start.isoformat(), end.isoformat()) == ("2026-12-01", "2027-01-01")


def _fetch_config():
    return FetchConfig(frozenset({"shop.example.com"}), 10, 100_000, "test")


def _product(target):
    return {
        "id": 1,
        "name": "Kettle",
        "url": "https://shop.example.com/k",
        "css_selector": "span.price",
        "target_price_pence": target,
    }


def test_check_prices_alert_flags():
    repo = MagicMock()
    repo.list_products.return_value = [_product(2500)]
    repo.latest_price.return_value = 3000
    with (
        _patched("moneytrack.prices.service", MagicMock()),
        patch("moneytrack.prices.service.repository", repo),
        patch("moneytrack.prices.service.audit"),
        patch(
            "moneytrack.prices.service.load_fetch_config",
            return_value=_fetch_config(),
        ),
        patch("moneytrack.prices.service.fetch_price", return_value=2400),
        patch("moneytrack.prices.service.time.sleep"),
    ):
        results = prices.check_prices("alice")
    assert results[0].target_hit is True
    assert results[0].dropped is True
    assert results[0].previous_pence == 3000
    repo.insert_price.assert_called_once()


def test_check_prices_records_fetch_failure():
    repo = MagicMock()
    repo.list_products.return_value = [_product(None)]
    with (
        _patched("moneytrack.prices.service", MagicMock()),
        patch("moneytrack.prices.service.repository", repo),
        patch("moneytrack.prices.service.audit"),
        patch(
            "moneytrack.prices.service.load_fetch_config",
            return_value=_fetch_config(),
        ),
        patch("moneytrack.prices.service.fetch_price", side_effect=FetchError("boom")),
    ):
        results = prices.check_prices("alice")
    assert results[0].error == "boom"
    repo.insert_price.assert_not_called()
