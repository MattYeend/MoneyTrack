"""Budget tests against a real MySQL server."""

from __future__ import annotations

import hashlib

import mysql.connector
import pytest

from moneytrack import cli
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)


def _seed(root_cursor, spent_pence):
    root_cursor.execute("INSERT INTO accounts (name) VALUES ('Current')")
    account_id = root_cursor.lastrowid
    root_cursor.execute("INSERT INTO categories (name) VALUES ('Food'), ('Rent')")
    root_cursor.execute("SELECT id FROM categories WHERE name = 'Food'")
    food = root_cursor.fetchone()["id"]
    root_cursor.execute(
        "INSERT INTO transactions "
        "(account_id, category_id, booked_on, description, amount_pence, dedupe_hash) "
        "VALUES (%s, %s, '2026-12-03', 'Tesco', %s, %s)",
        (account_id, food, -spent_pence, hashlib.sha256(b"x").hexdigest()),
    )


def test_set_budget_twice_keeps_one_row_with_the_latest_amount(
    app_environment, root_cursor
):
    _seed(root_cursor, 100)
    finance.set_budget(EDITOR, "Food", 20000)
    finance.set_budget(EDITOR, "Food", 25000)
    root_cursor.execute("SELECT monthly_pence FROM budgets")
    assert [r["monthly_pence"] for r in root_cursor.fetchall()] == [25000]
    assert finance.list_budgets(EDITOR) == [{"category": "Food", "budget_pence": 25000}]
    root_cursor.execute("SELECT action FROM audit_log WHERE action = 'BUDGET_SET'")
    assert len(root_cursor.fetchall()) == 2


def test_zero_budget_rejected_by_check_constraint(root_cursor):
    _seed(root_cursor, 100)
    with pytest.raises(mysql.connector.Error) as excinfo:
        root_cursor.execute(
            "INSERT INTO budgets (category_id, monthly_pence) "
            "SELECT id, 0 FROM categories WHERE name = 'Food'"
        )
    assert excinfo.value.errno == 3819


def test_deleting_a_category_removes_its_budget(app_environment, root_cursor):
    _seed(root_cursor, 100)
    finance.set_budget(EDITOR, "Rent", 80000)
    root_cursor.execute("DELETE FROM categories WHERE name = 'Rent'")
    root_cursor.execute("SELECT COUNT(*) AS total FROM budgets")
    assert root_cursor.fetchone()["total"] == 0


def test_report_merges_spend_and_budgets(app_environment, root_cursor):
    _seed(root_cursor, 35000)
    finance.set_budget(EDITOR, "Food", 30000)
    finance.set_budget(EDITOR, "Rent", 80000)
    rows = {
        r["category"]: r
        for r in finance.monthly_report(EDITOR, "2026-12")["categories"]
    }
    assert rows["Food"]["over_budget"] is True
    assert rows["Food"]["remaining_pence"] == -5000
    assert rows["Rent"]["spent_pence"] == 0
    assert rows["Rent"]["remaining_pence"] == 80000


def test_application_user_cannot_delete_budgets(app_cursor):
    with pytest.raises(mysql.connector.Error) as excinfo:
        app_cursor.execute("DELETE FROM budgets")
    assert excinfo.value.errno == 1142


def test_cli_report_flags_overspend(signed_in_admin, root_cursor, capsys):
    _seed(root_cursor, 35000)
    assert cli.main(["finance", "set-budget", "Food", "300.00"]) == 0
    capsys.readouterr()
    assert cli.main(["finance", "report", "--month", "2026-12"]) == 0
    out = capsys.readouterr().out
    assert "OVER BUDGET" in out
    assert cli.main(["finance", "set-budget", "Food", "-5"]) == cli.EXIT_ERROR
