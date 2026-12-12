"""Rule management against a real MySQL server."""

from __future__ import annotations

import hashlib
import json

import pytest

from moneytrack import cli
from moneytrack.errors import NotFoundError
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
VIEWER = Principal("vera", Role.VIEWER)


def _seed(root_cursor, descriptions, categorised=()):
    root_cursor.execute("INSERT INTO accounts (name) VALUES ('Current')")
    account = root_cursor.lastrowid
    root_cursor.execute(
        "INSERT INTO categories (name) VALUES ('Groceries'), ('Shopping')"
    )
    root_cursor.execute("SELECT id FROM categories WHERE name = 'Groceries'")
    groceries = root_cursor.fetchone()["id"]
    for i, description in enumerate(descriptions):
        root_cursor.execute(
            "INSERT INTO transactions (account_id, category_id, booked_on, description, "
            "amount_pence, dedupe_hash) VALUES (%s, %s, '2026-12-01', %s, -100, %s)",
            (
                account,
                groceries if description in categorised else None,
                description,
                hashlib.sha256(str(i).encode()).hexdigest(),
            ),
        )


def _snapshot(root_cursor):
    root_cursor.execute(
        "SELECT id, category_id, description FROM transactions ORDER BY id"
    )
    transactions = root_cursor.fetchall()
    root_cursor.execute("SELECT COUNT(*) AS n FROM audit_log")
    audits = root_cursor.fetchone()["n"]
    root_cursor.execute("SELECT COUNT(*) AS n FROM category_rules")
    return transactions, audits, root_cursor.fetchone()["n"]


def test_rules_are_listed_longest_pattern_first_then_oldest(
    app_environment, root_cursor
):
    _seed(root_cursor, [])
    finance.add_rule(EDITOR, "Shopping", "tesco")
    finance.add_rule(EDITOR, "Groceries", "tesco express")
    finance.add_rule(EDITOR, "Shopping", "asda")
    finance.add_rule(
        EDITOR, "Groceries", "spar"
    )  # same length as "asda": created later
    assert [(r["order"], r["pattern"]) for r in finance.list_rules(VIEWER)] == [
        (1, "tesco express"),
        (2, "tesco"),
        (3, "asda"),
        (4, "spar"),
    ]


def test_delete_rule_is_audited_and_keeps_existing_categories(
    app_environment, root_cursor
):
    _seed(root_cursor, ["TESCO 1"], categorised={"TESCO 1"})
    finance.add_rule(EDITOR, "Groceries", "tesco")
    finance.delete_rule(EDITOR, "tesco")
    assert finance.list_rules(VIEWER) == []
    root_cursor.execute("SELECT category_id FROM transactions")
    assert root_cursor.fetchone()["category_id"] is not None  # not undone
    root_cursor.execute("SELECT detail FROM audit_log WHERE action = 'RULE_DELETE'")
    detail = root_cursor.fetchone()["detail"]
    assert json.loads(detail) == {"category": "Groceries", "pattern": "tesco"}
    with pytest.raises(NotFoundError):
        finance.delete_rule(EDITOR, "tesco")


def test_dry_run_changes_nothing(app_environment, root_cursor):
    _seed(root_cursor, ["TESCO 1", "TESCO 2", "Spar"], categorised={"TESCO 2"})
    before = _snapshot(root_cursor)
    result = finance.test_rule(VIEWER, "tesco")
    assert (result["matching_transactions"], result["would_be_categorised"]) == (2, 1)
    assert {s["description"] for s in result["samples"]} == {"TESCO 1", "TESCO 2"}
    assert {s["category"] for s in result["samples"]} == {None, "Groceries"}
    assert _snapshot(root_cursor) == before


def test_dry_run_matches_apply_rules(app_environment, root_cursor):
    """What test-rule predicts is exactly what apply-rules then categorises."""
    _seed(root_cursor, ["TESCO 1", "tesco 2", "Spar"])
    predicted = finance.test_rule(VIEWER, "Tesco")["would_be_categorised"]
    finance.add_rule(EDITOR, "Groceries", "Tesco")
    assert finance.apply_rules(EDITOR) == predicted == 2


def test_underscore_is_literal_in_the_dry_run(app_environment, root_cursor):
    _seed(root_cursor, ["abc", "a_c", "a c"])
    result = finance.test_rule(VIEWER, "a_c")
    assert result["matching_transactions"] == 1
    assert result["samples"][0]["description"] == "a_c"


def test_percent_sign_is_rejected_before_reaching_the_database(
    app_environment, root_cursor
):
    _seed(root_cursor, ["SAVE 50% OFF"])
    from moneytrack.errors import ValidationError

    with pytest.raises(ValidationError):
        finance.test_rule(VIEWER, "50%")


def test_sample_limit_is_respected(app_environment, root_cursor):
    _seed(root_cursor, [f"TESCO {i}" for i in range(30)])
    result = finance.test_rule(VIEWER, "tesco", limit=5)
    assert result["matching_transactions"] == 30
    assert len(result["samples"]) == 5


def test_cli_round_trip(signed_in_admin, root_cursor, capsys):
    _seed(root_cursor, ["TESCO 1"])
    assert cli.main(["finance", "add-rule", "Groceries", "tesco"]) == 0
    capsys.readouterr()
    assert cli.main(["finance", "test-rule", "tesco"]) == 0
    assert json.loads(capsys.readouterr().out)["would_be_categorised"] == 1
    assert cli.main(["finance", "list-rules"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["pattern"] == "tesco"
    assert cli.main(["finance", "delete-rule", "tesco"]) == 0
    capsys.readouterr()
    assert cli.main(["finance", "delete-rule", "tesco"]) == cli.EXIT_ERROR
