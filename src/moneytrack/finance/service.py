"""Business rules for the personal finance feature."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mysql.connector import Error as MySQLError

from moneytrack import audit
from moneytrack.db import get_cursor, is_duplicate_entry
from moneytrack.errors import DuplicateError, NotFoundError, ValidationError
from moneytrack.finance import export as csv_export
from moneytrack.finance import repository
from moneytrack.finance.csv_import import dedupe_hash, read_statement
from moneytrack.security import Principal, Role, require
from moneytrack.validation import (
    month_bounds,
    parse_month,
    validate_budget_pence,
    validate_currency,
    validate_name,
    validate_paging,
    validate_rule_pattern,
)

Row = dict[str, Any]


def _match_category(rules: list[Row], description: str) -> int | None:
    lowered = description.lower()
    for rule in rules:
        if str(rule["pattern"]).lower() in lowered:
            return int(rule["category_id"])
    return None


def add_account(principal: Principal, name: str, currency: str = "GBP") -> int:
    require(principal, Role.EDITOR)
    actor = principal.username
    name = validate_name(name, "Account name")
    currency = validate_currency(currency)
    try:
        with get_cursor() as cursor:
            account_id = repository.insert_account(cursor, name, currency)
            audit.record(
                cursor, actor, "ACCOUNT_ADD", {"name": name, "currency": currency}
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError(f"Account already exists: {name}") from exc
        raise
    return account_id


def add_category(principal: Principal, name: str) -> int:
    require(principal, Role.EDITOR)
    actor = principal.username
    name = validate_name(name, "Category name")
    try:
        with get_cursor() as cursor:
            category_id = repository.insert_category(cursor, name)
            audit.record(cursor, actor, "CATEGORY_ADD", {"name": name})
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError(f"Category already exists: {name}") from exc
        raise
    return category_id


def add_rule(principal: Principal, category_name: str, pattern: str) -> None:
    require(principal, Role.EDITOR)
    actor = principal.username
    category_name = validate_name(category_name, "Category name")
    pattern = validate_rule_pattern(pattern)
    try:
        with get_cursor() as cursor:
            category_id = repository.get_category_id(cursor, category_name)
            if category_id is None:
                raise NotFoundError(f"No category named {category_name}")
            repository.insert_rule(cursor, category_id, pattern)
            audit.record(
                cursor,
                actor,
                "RULE_ADD",
                {"category": category_name, "pattern": pattern},
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError(f"A rule for '{pattern}' already exists") from exc
        raise


def list_rules(principal: Principal) -> list[dict[str, Any]]:
    """Rules in the order they are applied, with their position."""
    require(principal, Role.VIEWER)
    with get_cursor() as cursor:
        rows = repository.list_rules_detailed(cursor)
    return [
        {"order": index, "pattern": row["pattern"], "category": row["category"]}
        for index, row in enumerate(rows, start=1)
    ]


def delete_rule(principal: Principal, pattern: str) -> None:
    """Remove a rule. Transactions it already categorised keep their category."""
    require(principal, Role.EDITOR)
    pattern = validate_rule_pattern(pattern)
    with get_cursor() as cursor:
        rule = repository.find_rule(cursor, pattern)
        if rule is None:
            raise NotFoundError(f"No rule for '{pattern}'")
        repository.delete_rule(cursor, int(rule["id"]))
        audit.record(
            cursor,
            principal.username,
            "RULE_DELETE",
            {"category": rule["category"], "pattern": pattern},
        )


MAX_SAMPLE_ROWS = 200


def test_rule(principal: Principal, pattern: str, limit: int = 20) -> dict[str, Any]:
    """Dry run: show which transactions contain ``pattern``. Changes nothing."""
    require(principal, Role.VIEWER)
    pattern = validate_rule_pattern(pattern)
    if not 1 <= limit <= MAX_SAMPLE_ROWS:
        raise ValidationError(f"Limit must be 1 to {MAX_SAMPLE_ROWS}")
    with get_cursor() as cursor:
        summary = repository.match_summary(cursor, pattern)
        samples = repository.match_samples(cursor, pattern, limit)
    return {
        "pattern": pattern,
        "matching_transactions": int(summary["total"]),
        "would_be_categorised": int(summary["uncategorised"]),
        "samples": samples,
    }


def import_statement(
    principal: Principal, account_name: str, path: Path, date_format: str = "%Y-%m-%d"
) -> dict[str, int]:
    require(principal, Role.EDITOR)
    actor = principal.username
    account_name = validate_name(account_name, "Account name")
    rows = read_statement(path, date_format)  # validated before any database work
    with get_cursor() as cursor:
        account_id = repository.get_account_id(cursor, account_name)
        if account_id is None:
            raise NotFoundError(f"No account named {account_name}")
        rules = repository.list_rules(cursor)
        before = repository.count_transactions(cursor, account_id)
        repository.insert_transactions(
            cursor,
            [
                (
                    account_id,
                    _match_category(rules, row.description),
                    row.booked_on,
                    row.description,
                    row.amount_pence,
                    dedupe_hash(account_id, row),
                )
                for row in rows
            ],
        )
        imported = repository.count_transactions(cursor, account_id) - before
        audit.record(
            cursor,
            actor,
            "STATEMENT_IMPORT",
            {"account": account_name, "rows": len(rows), "imported": imported},
        )
    return {
        "rows": len(rows),
        "imported": imported,
        "skipped_duplicates": len(rows) - imported,
    }


def apply_rules(principal: Principal) -> int:
    require(principal, Role.EDITOR)
    actor = principal.username
    with get_cursor() as cursor:
        updated = 0
        for rule in repository.list_rules(cursor):
            updated += repository.apply_rule(
                cursor, int(rule["category_id"]), str(rule["pattern"])
            )
        audit.record(cursor, actor, "RULES_APPLY", {"updated": updated})
    return updated


def list_transactions(
    principal: Principal, limit: int = 50, offset: int = 0
) -> list[Row]:
    require(principal, Role.VIEWER)
    limit, offset = validate_paging(limit, offset)
    with get_cursor() as cursor:
        return repository.list_transactions(cursor, limit, offset)


def set_budget(principal: Principal, category_name: str, monthly_pence: int) -> None:
    require(principal, Role.EDITOR)
    category_name = validate_name(category_name, "Category name")
    monthly_pence = validate_budget_pence(monthly_pence)
    with get_cursor() as cursor:
        category_id = repository.get_category_id(cursor, category_name)
        if category_id is None:
            raise NotFoundError(f"No category named {category_name}")
        repository.upsert_budget(cursor, category_id, monthly_pence)
        audit.record(
            cursor,
            principal.username,
            "BUDGET_SET",
            {"category": category_name, "monthly_pence": monthly_pence},
        )


def list_budgets(principal: Principal) -> list[Row]:
    require(principal, Role.VIEWER)
    with get_cursor() as cursor:
        return [
            {"category": row["category"], "budget_pence": int(row["budget_pence"])}
            for row in repository.list_budgets(cursor)
        ]


def _category_rows(spend: list[Row], budgets: list[Row]) -> list[dict[str, Any]]:
    """Merge spending with budgets. Budgeted categories with no spend still appear."""
    budget_by_name = {row["category"]: int(row["budget_pence"]) for row in budgets}
    rows: dict[str, dict[str, Any]] = {}
    for row in spend:
        rows[row["category"]] = {
            "category": row["category"],
            "spent_pence": int(row["spent_pence"]),
            "transactions": int(row["transactions"]),
        }
    for name in budget_by_name:
        rows.setdefault(name, {"category": name, "spent_pence": 0, "transactions": 0})
    merged = []
    for name, row in rows.items():
        budget = budget_by_name.get(name)
        row["budget_pence"] = budget
        row["remaining_pence"] = None if budget is None else budget - row["spent_pence"]
        row["over_budget"] = budget is not None and row["spent_pence"] > budget
        merged.append(row)
    return sorted(merged, key=lambda r: (-r["spent_pence"], r["category"]))


def monthly_report(principal: Principal, month: str) -> dict[str, Any]:
    require(principal, Role.VIEWER)
    start, end = month_bounds(parse_month(month))
    with get_cursor() as cursor:
        totals = repository.month_totals(cursor, start, end)
        categories = repository.spend_by_category(cursor, start, end)
        budgets = repository.list_budgets(cursor)
    income = int(totals["income_pence"])
    spent = int(totals["spent_pence"])
    return {
        "month": start.strftime("%Y-%m"),
        "income_pence": income,
        "spent_pence": spent,
        "net_pence": income - spent,
        "categories": _category_rows(categories, budgets),
    }


def export_transactions(
    principal: Principal,
    path: Path,
    month: str | None = None,
    limit: int = csv_export.DEFAULT_EXPORT_ROWS,
    offset: int = 0,
    force: bool = False,
) -> dict[str, Any]:
    """Write transactions to a private CSV file. Text cells are formula-safe."""
    require(principal, Role.VIEWER)
    limit, offset = csv_export.check_paging(limit, offset)
    start = end = None
    if month is not None:
        start, end = month_bounds(parse_month(month))
    with get_cursor() as cursor:
        rows = repository.export_transactions(cursor, start, end, limit, offset)
    written = csv_export.write_csv(
        path,
        ["date", "account", "category", "description", "amount"],
        (
            [
                row["booked_on"].isoformat(),
                csv_export.neutralise(row["account"]),
                csv_export.neutralise(row["category"]),
                csv_export.neutralise(row["description"]),
                csv_export.pence_to_decimal(int(row["amount_pence"])),
            ]
            for row in rows
        ),
        force=force,
    )
    _audit_export(principal, "transactions", written, month)
    return {"rows": written, "file": path.name}


def export_report(
    principal: Principal, path: Path, month: str, force: bool = False
) -> dict[str, Any]:
    """Write a monthly category report to a private CSV file."""
    require(principal, Role.VIEWER)
    report = monthly_report(principal, month)

    def money(value: int | None) -> str:
        return "" if value is None else csv_export.pence_to_decimal(value)

    written = csv_export.write_csv(
        path,
        ["category", "spent", "transactions", "budget", "remaining", "over_budget"],
        (
            [
                csv_export.neutralise(row["category"]),
                money(row["spent_pence"]),
                str(row["transactions"]),
                money(row["budget_pence"]),
                money(row["remaining_pence"]),
                "yes" if row["over_budget"] else "no",
            ]
            for row in report["categories"]
        ),
        force=force,
    )
    _audit_export(principal, "report", written, report["month"])
    return {"rows": written, "file": path.name}


def _audit_export(
    principal: Principal, kind: str, rows: int, month: str | None
) -> None:
    """Record the export after the file exists. The path is deliberately not logged."""
    with get_cursor() as cursor:
        audit.record(
            cursor,
            principal.username,
            "EXPORT",
            {"kind": kind, "rows": rows, "month": month},
        )
