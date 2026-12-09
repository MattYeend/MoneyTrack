"""Exact money parsing and formatting. Amounts are integer pence."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

_AMOUNT = re.compile(r"[-+]?\d{1,12}(\.\d{1,4})?")
_PRICE_IN_TEXT = re.compile(r"\d[\d,]{0,15}(?:\.\d{1,2})?")


def parse_pence(raw: str) -> int:
    """Convert text such as '£1,299.99' or '-5' to integer pence."""
    text = raw.strip().replace("£", "").replace(",", "")
    if not _AMOUNT.fullmatch(text):
        raise ValueError("Invalid monetary amount")
    pence = (Decimal(text) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return int(pence)


def extract_price_pence(text: str) -> int:
    """Find the first price-like number in scraped text."""
    match = _PRICE_IN_TEXT.search(text)
    if match is None:
        raise ValueError("No price found in text")
    return parse_pence(match.group())


def format_pence(pence: int) -> str:
    """Format integer pence as pounds, for example -£12.34."""
    sign = "-" if pence < 0 else ""
    pounds, remainder = divmod(abs(pence), 100)
    return f"{sign}£{pounds:,}.{remainder:02d}"
