"""Tests for exact money handling."""

import pytest

from moneytrack.money import extract_price_pence, format_pence, parse_pence


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("12.34", 1234), ("£1,299.99", 129999), ("-5", -500), ("0.1", 10), ("+2.5", 250)],
)
def test_parse_pence(raw, expected):
    assert parse_pence(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "abc", "1e5", "1.23456", "12.3.4", "--1", "1" * 20]
)
def test_parse_pence_rejects_invalid(raw):
    with pytest.raises(ValueError, match="Invalid"):
        parse_pence(raw)


def test_extract_price_from_text():
    assert extract_price_pence("Now £1,049.00 only") == 104900


def test_extract_price_missing():
    with pytest.raises(ValueError, match="No price"):
        extract_price_pence("Out of stock")


def test_format_pence():
    assert format_pence(-1234) == "-£12.34"
    assert format_pence(123456789) == "£1,234,567.89"
