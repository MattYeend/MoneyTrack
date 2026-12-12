"""Rule listing, deletion and dry-run (database mocked)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from moneytrack.errors import NotFoundError, PermissionDeniedError, ValidationError
from moneytrack.finance import repository
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

EDITOR = Principal("alice", Role.EDITOR)
VIEWER = Principal("vera", Role.VIEWER)


@contextmanager
def _fake_cursor():
    yield MagicMock()


@contextmanager
def _patched():
    with (
        patch("moneytrack.finance.service.get_cursor", side_effect=_fake_cursor),
        patch("moneytrack.finance.service.repository") as repo,
        patch("moneytrack.finance.service.audit") as audit_mock,
    ):
        yield repo, audit_mock


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("tesco", "%tesco%"),
        ("a_c", "%a|_c%"),  # underscore is a LIKE wildcard, so it is escaped
        ("50%", "%50|%%"),
        ("a|b", "%a||b%"),
    ],
)
def test_like_expression_escapes_wildcards(pattern, expected):
    assert repository.like_contains(pattern) == expected


def test_list_rules_numbers_them_in_application_order():
    with _patched() as (repo, _):
        repo.list_rules_detailed.return_value = [
            {"pattern": "tesco express", "category": "Groceries"},
            {"pattern": "tesco", "category": "Shopping"},
        ]
        rules = finance.list_rules(VIEWER)
    assert rules == [
        {"order": 1, "pattern": "tesco express", "category": "Groceries"},
        {"order": 2, "pattern": "tesco", "category": "Shopping"},
    ]


def test_delete_rule_removes_and_audits():
    with _patched() as (repo, audit_mock):
        repo.find_rule.return_value = {"id": 7, "category": "Groceries"}
        finance.delete_rule(EDITOR, " tesco ")
    repo.delete_rule.assert_called_once()
    assert repo.delete_rule.call_args.args[1] == 7
    assert audit_mock.record.call_args.args[2:] == (
        "RULE_DELETE",
        {"category": "Groceries", "pattern": "tesco"},
    )


def test_delete_unknown_rule():
    with _patched() as (repo, audit_mock), pytest.raises(NotFoundError):
        repo.find_rule.return_value = None
        finance.delete_rule(EDITOR, "ghost")
    repo.delete_rule.assert_not_called()
    audit_mock.record.assert_not_called()


def test_viewer_cannot_delete():
    with patch("moneytrack.finance.service.get_cursor") as cursor_mock:
        with pytest.raises(PermissionDeniedError):
            finance.delete_rule(VIEWER, "tesco")
        cursor_mock.assert_not_called()


@pytest.mark.parametrize(
    "pattern", ["50%", "x'; DROP TABLE category_rules;--", "", "a"]
)
def test_patterns_are_validated_everywhere(pattern):
    with patch("moneytrack.finance.service.get_cursor") as cursor_mock:
        for call in (
            lambda: finance.delete_rule(EDITOR, pattern),
            lambda: finance.test_rule(VIEWER, pattern),
        ):
            with pytest.raises(ValidationError):
                call()
        cursor_mock.assert_not_called()


@pytest.mark.parametrize("limit", [0, -1, 201])
def test_dry_run_limit_validated(limit):
    with pytest.raises(ValidationError):
        finance.test_rule(VIEWER, "tesco", limit)


def test_dry_run_reports_counts_and_samples_and_never_writes():
    with _patched() as (repo, audit_mock):
        repo.match_summary.return_value = {"total": 5, "uncategorised": 3}
        repo.match_samples.return_value = [
            {
                "booked_on": date(2026, 12, 1),
                "description": "TESCO 1",
                "amount_pence": -100,
                "category": None,
            }
        ]
        result = finance.test_rule(VIEWER, "tesco", 10)
    assert (result["matching_transactions"], result["would_be_categorised"]) == (5, 3)
    assert result["samples"][0]["description"] == "TESCO 1"
    audit_mock.record.assert_not_called()
    assert not repo.apply_rule.called and not repo.insert_rule.called
