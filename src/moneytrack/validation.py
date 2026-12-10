"""Allow-list input validation shared by both features."""

from __future__ import annotations

import re
from datetime import date, datetime

from moneytrack.errors import ValidationError

NAME_PATTERN = re.compile(r"\w[\w &'.-]{0,99}")
RULE_PATTERN = re.compile(r"\w[\w &'.-]{1,99}")
ACTOR_PATTERN = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
ALLOWED_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y")
MAX_PAGE_SIZE = 200
MAX_PRICE_PENCE = 4_000_000_000  # below the INT UNSIGNED maximum
MAX_BUDGET_PENCE = 1_000_000_000_00  # £1,000,000,000 per month


def _check(pattern: re.Pattern[str], value: str, message: str) -> str:
    cleaned = value.strip()
    if not pattern.fullmatch(cleaned):
        raise ValidationError(message)
    return cleaned


def validate_name(value: str, label: str = "Name") -> str:
    return _check(
        NAME_PATTERN,
        value,
        f"{label} must be 1 to 100 characters: letters, digits, space, & ' . _ -",
    )


def validate_rule_pattern(value: str) -> str:
    return _check(
        RULE_PATTERN,
        value,
        "Rule pattern must be 2 to 100 characters: letters, digits, space, & ' . _ -",
    )


def validate_actor(value: str) -> str:
    return _check(
        ACTOR_PATTERN,
        value,
        "Actor must be 1 to 64 characters: letters, digits, . _ @ -",
    )


def validate_currency(value: str) -> str:
    return _check(CURRENCY_PATTERN, value, "Currency must be a three-letter code")


def validate_price_pence(value: int) -> int:
    if not 0 < value <= MAX_PRICE_PENCE:
        raise ValidationError("Price must be greater than zero and below £40,000,000")
    return value


def validate_budget_pence(value: int) -> int:
    if not 0 < value <= MAX_BUDGET_PENCE:
        raise ValidationError(
            "Budget must be greater than zero and at most £1,000,000,000"
        )
    return value


def validate_paging(limit: int, offset: int) -> tuple[int, int]:
    if not 1 <= limit <= MAX_PAGE_SIZE or offset < 0:
        raise ValidationError(
            f"Limit must be 1 to {MAX_PAGE_SIZE}; offset must be 0 or more"
        )
    return limit, offset


def parse_date(raw: str, fmt: str = "%Y-%m-%d") -> date:
    if fmt not in ALLOWED_DATE_FORMATS:
        raise ValidationError("Unsupported date format")
    try:
        return datetime.strptime(raw.strip(), fmt).date()  # noqa: DTZ007
    except ValueError as exc:
        raise ValidationError(f"Invalid date: {raw[:20]!r}") from exc


def parse_month(raw: str) -> date:
    """Parse YYYY-MM into the first day of that month."""
    try:
        return datetime.strptime(raw.strip(), "%Y-%m").date()  # noqa: DTZ007
    except ValueError as exc:
        raise ValidationError("Month must be in the form YYYY-MM") from exc


def month_bounds(first: date) -> tuple[date, date]:
    """Return the first day of the month and the first day of the next month."""
    following = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, following
