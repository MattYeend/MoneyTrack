"""Tests for monthly budgets (database mocked)."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from moneytrack import cli
from moneytrack.errors import NotFoundError, PermissionDeniedError, ValidationError
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

EDITOR = Principal("alice", Role.EDITOR)
VIEWER = Principal("vera", Role.VIEWER)


def _spend(category, pence, count=1):
    return {"category": category, "spent_pence": pence, "transactions": count}


def _budget(category, pence):
    return {"category": category, "budget_pence": pence}


def _rows(spend, budgets):
    return {r["category"]: r for r in finance._category_rows(spend, budgets)}


def test_under_budget():
    row = _rows([_spend("Food", 20000)], [_budget("Food", 30000)])["Food"]
    assert (row["budget_pence"], row["remaining_pence"], row["over_budget"]) == (
        30000,
        10000,
        False,
    )


def test_exactly_on_budget_is_not_over():
    row = _rows([_spend("Food", 30000)], [_budget("Food", 30000)])["Food"]
    assert (row["remaining_pence"], row["over_budget"]) == (0, False)


def test_over_budget_is_flagged_with_negative_remaining():
    row = _rows([_spend("Food", 35000)], [_budget("Food", 30000)])["Food"]
    assert (row["remaining_pence"], row["over_budget"]) == (-5000, True)


def test_category_without_budget_has_no_limit_and_is_never_over():
    row = _rows([_spend("Fun", 99999)], [])["Fun"]
    assert (row["budget_pence"], row["remaining_pence"], row["over_budget"]) == (
        None,
        None,
        False,
    )


def test_budgeted_category_with_no_spending_still_appears():
    row = _rows([], [_budget("Rent", 80000)])["Rent"]
    assert (row["spent_pence"], row["transactions"], row["remaining_pence"]) == (
        0,
        0,
        80000,
    )


def test_rows_sorted_by_spend_then_name():
    merged = finance._category_rows(
        [_spend("B", 100), _spend("A", 100), _spend("C", 500)],
        [_budget("Z", 10)],
    )
    assert [r["category"] for r in merged] == ["C", "A", "B", "Z"]


@contextmanager
def _fake_cursor(cursor):
    yield cursor


def _patched(cursor):
    return patch(
        "moneytrack.finance.service.get_cursor",
        side_effect=lambda: _fake_cursor(cursor),
    )


@pytest.mark.parametrize("amount", [0, -500, 1_000_000_000_01])
def test_budget_amount_validated(amount):
    with pytest.raises(ValidationError):
        finance.set_budget(EDITOR, "Food", amount)


def test_viewer_cannot_set_budget():
    with pytest.raises(PermissionDeniedError):
        finance.set_budget(VIEWER, "Food", 100)


def test_unknown_category_rejected():
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    with _patched(cursor), pytest.raises(NotFoundError):
        finance.set_budget(EDITOR, "Missing", 100)


def test_set_budget_upserts_and_audits():
    cursor = MagicMock()
    cursor.fetchone.return_value = {"id": 4}
    with (
        _patched(cursor),
        patch("moneytrack.finance.service.repository") as repo,
        patch("moneytrack.finance.service.audit") as audit_mock,
    ):
        repo.get_category_id.return_value = 4
        finance.set_budget(EDITOR, "Food", 25000)
    repo.upsert_budget.assert_called_once_with(cursor, 4, 25000)
    assert audit_mock.record.call_args.args[2] == "BUDGET_SET"


def test_report_shows_budget_and_over_flag(capsys):
    cli._print_report(
        {
            "month": "2026-12",
            "income_pence": 0,
            "spent_pence": 35000,
            "net_pence": -35000,
            "categories": [
                {
                    "category": "Food",
                    "spent_pence": 35000,
                    "transactions": 3,
                    "budget_pence": 30000,
                    "remaining_pence": -5000,
                    "over_budget": True,
                },
                {
                    "category": "Fun",
                    "spent_pence": 100,
                    "transactions": 1,
                    "budget_pence": None,
                    "remaining_pence": None,
                    "over_budget": False,
                },
            ],
        }
    )
    out = capsys.readouterr().out
    assert "budget £300.00, left -£50.00  OVER BUDGET" in out
    assert out.count("budget") == 1  # Fun has no budget
