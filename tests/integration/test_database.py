"""Integration tests that run against a real MySQL server."""

from __future__ import annotations

import hashlib
import json

import mysql.connector
import pytest

from moneytrack.db import get_cursor
from moneytrack.finance import repository as finance_repository
from moneytrack.finance import service as finance
from moneytrack.prices import service as prices
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
ADMIN = Principal("root_admin", Role.ADMIN)

ER_TABLEACCESS_DENIED = 1142
ER_DUP_ENTRY = 1062
ER_SIGNAL_EXCEPTION = 1644
ER_CHECK_CONSTRAINT_VIOLATED = 3819


def _errno(excinfo: pytest.ExceptionInfo[mysql.connector.Error]) -> int:
    return excinfo.value.errno


def _insert_account_and_category(cursor) -> tuple[int, int]:
    cursor.execute("INSERT INTO accounts (name) VALUES ('Current')")
    account_id = cursor.lastrowid
    cursor.execute("INSERT INTO categories (name) VALUES ('Groceries')")
    return int(account_id), int(cursor.lastrowid)


def _insert_transaction(cursor, account_id, description, amount, category_id=None):
    digest = hashlib.sha256(f"{description}{amount}".encode()).hexdigest()
    cursor.execute(
        "INSERT INTO transactions "
        "(account_id, category_id, booked_on, description, amount_pence, dedupe_hash) "
        "VALUES (%s, %s, '2026-12-01', %s, %s, %s)",
        (account_id, category_id, description, amount, digest),
    )


def _seed_audit_row(cursor) -> None:
    cursor.execute(
        "INSERT INTO audit_log (actor, action, detail) VALUES ('alice', 'TEST', '{}')"
    )


# Audit log immutability and privileges


def test_audit_update_is_blocked_by_trigger(root_cursor):
    _seed_audit_row(root_cursor)
    with pytest.raises(mysql.connector.Error) as excinfo:
        root_cursor.execute("UPDATE audit_log SET actor = 'mallory'")
    assert _errno(excinfo) == ER_SIGNAL_EXCEPTION


def test_audit_delete_is_blocked_by_trigger(root_cursor):
    _seed_audit_row(root_cursor)
    with pytest.raises(mysql.connector.Error) as excinfo:
        root_cursor.execute("DELETE FROM audit_log")
    assert _errno(excinfo) == ER_SIGNAL_EXCEPTION


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log"],
)
def test_app_user_cannot_modify_audit_log(app_cursor, statement):
    with pytest.raises(mysql.connector.Error) as excinfo:
        app_cursor.execute(statement)
    assert _errno(excinfo) == ER_TABLEACCESS_DENIED


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE sneaky (id INT)",
        "ALTER TABLE accounts ADD COLUMN sneaky INT",
        "DROP TABLE accounts",
        "TRUNCATE TABLE transactions",
        "DELETE FROM categories",
    ],
)
def test_app_user_cannot_change_schema_or_delete_protected_rows(app_cursor, statement):
    with pytest.raises(mysql.connector.Error) as excinfo:
        app_cursor.execute(statement)
    assert _errno(excinfo) == ER_TABLEACCESS_DENIED


def test_app_user_has_no_blanket_privileges(app_cursor):
    app_cursor.execute("SHOW GRANTS")
    grants = " ".join(str(next(iter(row.values()))) for row in app_cursor.fetchall())
    assert "ALL PRIVILEGES" not in grants
    assert "GRANT OPTION" not in grants
    assert "`moneytrack`.`audit_log`" in grants


# Constraints


def test_zero_amount_rejected_by_check_constraint(root_cursor):
    account_id, _ = _insert_account_and_category(root_cursor)
    with pytest.raises(mysql.connector.Error) as excinfo:
        _insert_transaction(root_cursor, account_id, "Nothing", 0)
    assert _errno(excinfo) == ER_CHECK_CONSTRAINT_VIOLATED


def test_duplicate_hash_rejected_by_unique_key(root_cursor):
    account_id, _ = _insert_account_and_category(root_cursor)
    _insert_transaction(root_cursor, account_id, "Coffee", -250)
    with pytest.raises(mysql.connector.Error) as excinfo:
        _insert_transaction(root_cursor, account_id, "Coffee", -250)
    assert _errno(excinfo) == ER_DUP_ENTRY


def test_deleting_category_sets_transactions_to_null(root_cursor):
    account_id, category_id = _insert_account_and_category(root_cursor)
    _insert_transaction(root_cursor, account_id, "Tesco", -500, category_id)
    root_cursor.execute("DELETE FROM categories WHERE id = %s", (category_id,))
    root_cursor.execute("SELECT category_id FROM transactions")
    assert root_cursor.fetchone()["category_id"] is None


def test_deleting_product_removes_price_history(app_environment, root_cursor):
    root_cursor.execute(
        "INSERT INTO products (name, url, url_hash, css_selector) "
        "VALUES ('Kettle', 'https://shop.example.com/k', %s, 'span.price')",
        (hashlib.sha256(b"k").hexdigest(),),
    )
    product_id = root_cursor.lastrowid
    for price in (2500, 2400):
        root_cursor.execute(
            "INSERT INTO price_history (product_id, price_pence) VALUES (%s, %s)",
            (product_id, price),
        )
    prices.remove_product(EDITOR, "Kettle")
    root_cursor.execute("SELECT COUNT(*) AS total FROM price_history")
    assert root_cursor.fetchone()["total"] == 0
    root_cursor.execute("SELECT action FROM audit_log")
    assert [row["action"] for row in root_cursor.fetchall()] == ["PRODUCT_REMOVE"]


# Behaviour through the service layer


def test_reimport_adds_no_duplicates_and_keeps_identical_rows(
    app_environment, root_cursor, tmp_path
):
    finance.add_account(EDITOR, "Current")
    statement = tmp_path / "statement.csv"
    statement.write_text(
        "date,description,amount\n"
        "2026-12-01,Coffee,-2.50\n"
        "2026-12-01,Coffee,-2.50\n"
        "2026-12-02,Salary,2500.00\n"
    )
    first = finance.import_statement(EDITOR, "Current", statement)
    second = finance.import_statement(EDITOR, "Current", statement)
    assert first == {"rows": 3, "imported": 3, "skipped_duplicates": 0}
    assert second == {"rows": 3, "imported": 0, "skipped_duplicates": 3}
    root_cursor.execute("SELECT COUNT(*) AS total FROM transactions")
    assert root_cursor.fetchone()["total"] == 3


def test_service_writes_audit_row(app_environment, root_cursor):
    finance.add_account(EDITOR, "Savings")
    root_cursor.execute("SELECT actor, action, detail FROM audit_log")
    row = root_cursor.fetchone()
    assert (row["actor"], row["action"]) == ("alice", "ACCOUNT_ADD")
    detail = row["detail"]
    detail = json.loads(detail) if isinstance(detail, str | bytes) else detail
    assert detail == {"currency": "GBP", "name": "Savings"}


def test_rule_wildcards_do_not_over_match(app_environment, root_cursor):
    account_id, category_id = _insert_account_and_category(root_cursor)
    for description in ("abc", "a_c", "SAVE 50% OFF", "SAVE 500 OFF"):
        _insert_transaction(root_cursor, account_id, description, -100)
    with get_cursor() as cursor:
        underscore = finance_repository.apply_rule(cursor, category_id, "a_c")
        percent = finance_repository.apply_rule(cursor, category_id, "50%")
    assert (underscore, percent) == (1, 1)
    root_cursor.execute(
        "SELECT description FROM transactions WHERE category_id IS NOT NULL"
    )
    matched = sorted(row["description"] for row in root_cursor.fetchall())
    assert matched == ["SAVE 50% OFF", "a_c"]


def test_monthly_report_matches_database(app_environment, root_cursor):
    account_id, category_id = _insert_account_and_category(root_cursor)
    _insert_transaction(root_cursor, account_id, "Tesco", -2345, category_id)
    _insert_transaction(root_cursor, account_id, "Salary", 250000)
    report = finance.monthly_report(EDITOR, "2026-12")
    assert report["income_pence"] == 250000
    assert report["spent_pence"] == 2345
    assert report["net_pence"] == 247655
    assert report["categories"] == [
        {
            "category": "Groceries",
            "spent_pence": 2345,
            "transactions": 1,
            "budget_pence": None,
            "remaining_pence": None,
            "over_budget": False,
        }
    ]
