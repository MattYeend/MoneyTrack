"""Parameterised data access for the finance feature."""

from __future__ import annotations

from datetime import date
from typing import Any

from mysql.connector.abstracts import MySQLCursorAbstract

Row = dict[str, Any]

_INSERT_TRANSACTION = (
    "INSERT INTO transactions "
    "(account_id, category_id, booked_on, description, amount_pence, dedupe_hash) "
    "VALUES (%s, %s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE id = id"
)


def like_contains(pattern: str) -> str:
    """Turn ``pattern`` into a LIKE "contains" expression with wildcards escaped."""
    escaped = pattern.replace("|", "||").replace("%", "|%").replace("_", "|_")
    return f"%{escaped}%"


def insert_account(cursor: MySQLCursorAbstract, name: str, currency: str) -> int:
    cursor.execute(
        "INSERT INTO accounts (name, currency) VALUES (%s, %s)", (name, currency)
    )
    return int(cursor.lastrowid)


def get_account_id(cursor: MySQLCursorAbstract, name: str) -> int | None:
    cursor.execute("SELECT id FROM accounts WHERE name = %s", (name,))
    row = cursor.fetchone()
    return int(row["id"]) if row else None


def insert_category(cursor: MySQLCursorAbstract, name: str) -> int:
    cursor.execute("INSERT INTO categories (name) VALUES (%s)", (name,))
    return int(cursor.lastrowid)


def get_category_id(cursor: MySQLCursorAbstract, name: str) -> int | None:
    cursor.execute("SELECT id FROM categories WHERE name = %s", (name,))
    row = cursor.fetchone()
    return int(row["id"]) if row else None


def insert_rule(cursor: MySQLCursorAbstract, category_id: int, pattern: str) -> None:
    cursor.execute(
        "INSERT INTO category_rules (category_id, pattern) VALUES (%s, %s)",
        (category_id, pattern),
    )


def list_rules(cursor: MySQLCursorAbstract) -> list[Row]:
    """Return rules with the most specific (longest) pattern first."""
    cursor.execute(
        "SELECT category_id, pattern FROM category_rules "
        "ORDER BY CHAR_LENGTH(pattern) DESC, id"
    )
    return cursor.fetchall()


def count_transactions(cursor: MySQLCursorAbstract, account_id: int) -> int:
    cursor.execute(
        "SELECT COUNT(*) AS total FROM transactions WHERE account_id = %s",
        (account_id,),
    )
    row = cursor.fetchone()
    return int(row["total"])


def insert_transactions(
    cursor: MySQLCursorAbstract, rows: list[tuple[Any, ...]], chunk_size: int = 1000
) -> None:
    for start in range(0, len(rows), chunk_size):
        cursor.executemany(_INSERT_TRANSACTION, rows[start : start + chunk_size])


def apply_rule(cursor: MySQLCursorAbstract, category_id: int, pattern: str) -> int:
    """Categorise matching uncategorised rows. LIKE wildcards are escaped."""
    cursor.execute(
        "UPDATE transactions SET category_id = %s "
        "WHERE category_id IS NULL AND description LIKE %s ESCAPE '|'",
        (category_id, like_contains(pattern)),
    )
    return int(cursor.rowcount)


def list_transactions(
    cursor: MySQLCursorAbstract, limit: int, offset: int
) -> list[Row]:
    cursor.execute(
        "SELECT t.id, a.name AS account, c.name AS category, t.booked_on, "
        "t.description, t.amount_pence "
        "FROM transactions t "
        "JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN categories c ON c.id = t.category_id "
        "ORDER BY t.booked_on DESC, t.id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    )
    return cursor.fetchall()


def month_totals(cursor: MySQLCursorAbstract, start: date, end: date) -> Row:
    cursor.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN amount_pence > 0 THEN amount_pence END), 0) "
        "AS income_pence, "
        "COALESCE(SUM(CASE WHEN amount_pence < 0 THEN -amount_pence END), 0) "
        "AS spent_pence "
        "FROM transactions WHERE booked_on >= %s AND booked_on < %s",
        (start, end),
    )
    return cursor.fetchone()


def spend_by_category(cursor: MySQLCursorAbstract, start: date, end: date) -> list[Row]:
    cursor.execute(
        "SELECT COALESCE(c.name, 'Uncategorised') AS category, "
        "SUM(-t.amount_pence) AS spent_pence, COUNT(*) AS transactions "
        "FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
        "WHERE t.booked_on >= %s AND t.booked_on < %s AND t.amount_pence < 0 "
        "GROUP BY category ORDER BY spent_pence DESC",
        (start, end),
    )
    return cursor.fetchall()


def upsert_budget(
    cursor: MySQLCursorAbstract, category_id: int, monthly_pence: int
) -> None:
    cursor.execute(
        "INSERT INTO budgets (category_id, monthly_pence) VALUES (%s, %s) AS new "
        "ON DUPLICATE KEY UPDATE monthly_pence = new.monthly_pence",
        (category_id, monthly_pence),
    )


def list_budgets(cursor: MySQLCursorAbstract) -> list[Row]:
    cursor.execute(
        "SELECT c.name AS category, b.monthly_pence AS budget_pence "
        "FROM budgets b JOIN categories c ON c.id = b.category_id ORDER BY c.name"
    )
    return cursor.fetchall()


def export_transactions(
    cursor: MySQLCursorAbstract,
    start: date | None,
    end: date | None,
    limit: int,
    offset: int,
) -> list[Row]:
    """Transactions in id order, optionally limited to ``start <= date < end``."""
    cursor.execute(
        "SELECT t.id, t.booked_on, a.name AS account, c.name AS category, "
        "t.description, t.amount_pence "
        "FROM transactions t "
        "JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN categories c ON c.id = t.category_id "
        "WHERE (%s IS NULL OR t.booked_on >= %s) AND (%s IS NULL OR t.booked_on < %s) "
        "ORDER BY t.booked_on, t.id LIMIT %s OFFSET %s",
        (start, start, end, end, limit, offset),
    )
    return cursor.fetchall()


def list_rules_detailed(cursor: MySQLCursorAbstract) -> list[Row]:
    """Rules in the order they are applied: longest pattern first, then oldest."""
    cursor.execute(
        "SELECT r.pattern, c.name AS category FROM category_rules r "
        "JOIN categories c ON c.id = r.category_id "
        "ORDER BY CHAR_LENGTH(r.pattern) DESC, r.id"
    )
    return cursor.fetchall()


def find_rule(cursor: MySQLCursorAbstract, pattern: str) -> Row | None:
    cursor.execute(
        "SELECT r.id, c.name AS category FROM category_rules r "
        "JOIN categories c ON c.id = r.category_id WHERE r.pattern = %s FOR UPDATE OF r",
        (pattern,),
    )
    return cursor.fetchone()


def delete_rule(cursor: MySQLCursorAbstract, rule_id: int) -> None:
    cursor.execute("DELETE FROM category_rules WHERE id = %s", (rule_id,))


def match_summary(cursor: MySQLCursorAbstract, pattern: str) -> Row:
    """Count transactions containing ``pattern``. Read-only."""
    cursor.execute(
        "SELECT COUNT(*) AS total, "
        "COALESCE(SUM(category_id IS NULL), 0) AS uncategorised "
        "FROM transactions WHERE description LIKE %s ESCAPE '|'",
        (like_contains(pattern),),
    )
    return cursor.fetchone()


def match_samples(cursor: MySQLCursorAbstract, pattern: str, limit: int) -> list[Row]:
    cursor.execute(
        "SELECT t.booked_on, t.description, t.amount_pence, c.name AS category "
        "FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
        "WHERE t.description LIKE %s ESCAPE '|' "
        "ORDER BY t.booked_on DESC, t.id DESC LIMIT %s",
        (like_contains(pattern), limit),
    )
    return cursor.fetchall()
