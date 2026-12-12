"""Alert memory against a real MySQL server."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch

import pytest

from moneytrack.config import FetchConfig, SmtpConfig
from moneytrack.errors import MailError
from moneytrack.prices import service as prices
from moneytrack.prices.fetcher import PriceReading
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
FETCH = FetchConfig(frozenset({"shop.example.com"}), 10, 100_000, "test")
SMTP = SmtpConfig(
    "smtp.example.com", 587, None, None, "a@example.com", "b@example.com", "starttls"
)


def _add_product(root_cursor):
    root_cursor.execute(
        "INSERT INTO products (name, url, url_hash, css_selector, target_price_pence) "
        "VALUES ('Kettle', 'https://shop.example.com/Kettle', %s, 'span.price', 2500)",
        (hashlib.sha256(b"k").hexdigest(),),
    )


def _last_alert(root_cursor):
    root_cursor.execute("SELECT last_alert_pence FROM products")
    return root_cursor.fetchone()["last_alert_pence"]


def _check(price, send):
    with (
        patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH),
        patch("moneytrack.prices.service.load_smtp_config", return_value=SMTP),
        patch(
            "moneytrack.prices.service.fetch_price",
            return_value=PriceReading(price, None),
        ),
        patch("moneytrack.prices.service.mailer.send", send),
        patch("moneytrack.prices.service.time.sleep"),
    ):
        return prices.check_prices(EDITOR)[0]


def test_one_email_per_distinct_price_and_memory_survives_between_runs(
    app_environment, root_cursor
):
    _add_product(root_cursor)
    send = MagicMock()
    sent = [
        _check(2400, send).alert_sent,  # target hit: alert
        _check(2400, send).alert_sent,  # unchanged: no repeat
        _check(2900, send).alert_sent,  # back above target: memory reset
        _check(2400, send).alert_sent,  # changed again: alert
    ]
    assert sent == [True, False, False, True]
    assert send.call_count == 2
    assert _last_alert(root_cursor) == 2400


def test_failed_email_is_retried_on_the_next_check(app_environment, root_cursor):
    _add_product(root_cursor)
    failing = MagicMock(side_effect=MailError("down"))
    assert _check(2400, failing).alert_sent is False
    assert _last_alert(root_cursor) is None
    assert _check(2400, MagicMock()).alert_sent is True
    assert _last_alert(root_cursor) == 2400
