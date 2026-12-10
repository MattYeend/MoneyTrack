
"""Command line interface for MoneyTrack."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from mysql.connector import Error as MySQLError

from moneytrack import audit, migrations
from moneytrack.config import ConfigError, load_admin_config
from moneytrack.errors import MoneyTrackError
from moneytrack.finance import service as finance
from moneytrack.money import format_pence, parse_pence
from moneytrack.prices import service as prices

logger = logging.getLogger(__name__)

Handler = Callable[[argparse.Namespace, str], int]

EXIT_TAMPERING = 5


def _pence_arg(raw: str) -> int:
    try:
        return parse_pence(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def _print_report(report: dict[str, Any]) -> None:
    print(f"Month:  {report['month']}")
    print(f"Income: {format_pence(report['income_pence'])}")
    print(f"Spent:  {format_pence(report['spent_pence'])}")
    print(f"Net:    {format_pence(report['net_pence'])}")

    for row in report["categories"]:
        print(
            f"  {row['category']:<24} "
            f"{format_pence(row['spent_pence']):>12}"
            f"  ({row['transactions']} transactions)"
        )


def _current_month() -> str:
    return date.today().strftime("%Y-%m")  # noqa: DTZ011


# Finance handlers
def _add_account(args: argparse.Namespace, actor: str) -> int:
    _print_json({"id": finance.add_account(actor, args.name, args.currency)})
    return 0


def _add_category(args: argparse.Namespace, actor: str) -> int:
    _print_json({"id": finance.add_category(actor, args.name)})
    return 0


def _add_rule(args: argparse.Namespace, actor: str) -> int:
    finance.add_rule(actor, args.category, args.pattern)
    _print_json({"rule": args.pattern, "category": args.category})
    return 0


def _import(args: argparse.Namespace, actor: str) -> int:
    _print_json(
        finance.import_statement(
            actor,
            args.account,
            Path(args.file),
            args.date_format,
        )
    )
    return 0


def _apply_rules(args: argparse.Namespace, actor: str) -> int:
    _print_json({"categorised": finance.apply_rules(actor)})
    return 0


def _transactions(args: argparse.Namespace, actor: str) -> int:
    _print_json(finance.list_transactions(args.limit, args.offset))
    return 0


def _report(args: argparse.Namespace, actor: str) -> int:
    _print_report(finance.monthly_report(args.month or _current_month()))
    return 0


# Price handlers
def _prices_add(args: argparse.Namespace, actor: str) -> int:
    product_id = prices.add_product(
        actor,
        args.name,
        args.url,
        args.selector,
        args.target,
    )
    _print_json({"id": product_id, "name": args.name})
    return 0


def _prices_check(args: argparse.Namespace, actor: str) -> int:
    results = prices.check_prices(actor)
    _print_json([asdict(result) for result in results])
    return 4 if any(result.error for result in results) else 0


def _prices_history(args: argparse.Namespace, actor: str) -> int:
    _print_json(prices.history(args.name, args.limit))
    return 0


def _prices_list(args: argparse.Namespace, actor: str) -> int:
    _print_json(prices.list_products())
    return 0


def _prices_remove(args: argparse.Namespace, actor: str) -> int:
    prices.remove_product(actor, args.name)
    _print_json({"removed": args.name})
    return 0


def _money_or(value: Any, fallback: str) -> str:
    return format_pence(int(value)) if value is not None else fallback


def _summary(args: argparse.Namespace, actor: str) -> int:
    _print_report(finance.monthly_report(args.month or _current_month()))
    print("\nPrice watchlist:")

    for row in prices.watchlist_status():
        print(
            f"  {row['name']:<24} "
            f"now {_money_or(row['latest_pence'], 'n/a'):>10}"
            f"  target {_money_or(row['target_price_pence'], 'none'):>10}"
            f"  lowest {_money_or(row['lowest_pence'], 'n/a'):>10}"
        )

    return 0


# Audit handlers
def _audit_verify(args: argparse.Namespace, actor: str) -> int:
    result = audit.verify()
    _print_json(asdict(result))
    return 0 if result.ok else EXIT_TAMPERING


def _audit_export(args: argparse.Namespace, actor: str) -> int:
    for row in audit.export_rows(args.after_id, args.limit):
        print(json.dumps(row, default=str, sort_keys=True))

    return 0


# Administration handlers
def _admin_migrate(args: argparse.Namespace, actor: str) -> int:
    config = load_admin_config()
    applied = migrations.migrate(config)
    _print_json({"applied": applied})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moneytrack",
        description=__doc__,
    )
    top = parser.add_subparsers(dest="domain", required=True)

    fin = top.add_parser("finance", help="Personal finance")
    fsub = fin.add_subparsers(dest="command", required=True)

    p = fsub.add_parser("add-account", help="Create an account")
    p.add_argument("name")
    p.add_argument("--currency", default="GBP")
    p.set_defaults(handler=_add_account)

    p = fsub.add_parser("add-category", help="Create a category")
    p.add_argument("name")
    p.set_defaults(handler=_add_category)

    p = fsub.add_parser(
        "add-rule",
        help="Categorise descriptions containing text",
    )
    p.add_argument("category")
    p.add_argument("pattern")
    p.set_defaults(handler=_add_rule)

    p = fsub.add_parser("import", help="Import a bank statement CSV")
    p.add_argument("account")
    p.add_argument("file")
    p.add_argument("--date-format", default="%Y-%m-%d")
    p.set_defaults(handler=_import)

    p = fsub.add_parser(
        "apply-rules",
        help="Categorise existing transactions",
    )
    p.set_defaults(handler=_apply_rules)

    p = fsub.add_parser(
        "transactions",
        help="List recent transactions",
    )
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)
    p.set_defaults(handler=_transactions)

    p = fsub.add_parser("report", help="Monthly income and spend")
    p.add_argument("--month", help="YYYY-MM (default: current month)")
    p.set_defaults(handler=_report)

    pri = top.add_parser("prices", help="Price tracker")
    psub = pri.add_subparsers(dest="command", required=True)

    p = psub.add_parser("add", help="Track a product")
    p.add_argument("name")
    p.add_argument("url")
    p.add_argument("--selector", required=True, help="CSS selector for the price")
    p.add_argument("--target", type=_pence_arg, help="Alert at or below this price")
    p.set_defaults(handler=_prices_add)

    p = psub.add_parser("check", help="Fetch current prices")
    p.set_defaults(handler=_prices_check)

    p = psub.add_parser("history", help="Show price history")
    p.add_argument("name")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(handler=_prices_history)

    p = psub.add_parser("list", help="List tracked products")
    p.set_defaults(handler=_prices_list)

    p = psub.add_parser("remove", help="Stop tracking a product")
    p.add_argument("name")
    p.set_defaults(handler=_prices_remove)

    aud = top.add_parser("audit", help="Audit log integrity")
    usub = aud.add_subparsers(dest="command", required=True)

    p = usub.add_parser(
        "verify",
        help="Check the audit hash chain (exit 5 if tampered)",
    )
    p.set_defaults(handler=_audit_verify)

    p = usub.add_parser(
        "export",
        help="Print chained audit rows as JSON lines",
    )
    p.add_argument("--after-id", type=int, default=0)
    p.add_argument("--limit", type=int, default=1000)
    p.set_defaults(handler=_audit_export)

    adm = top.add_parser(
        "admin",
        help="Administration (uses ADMIN_DB_* credentials)",
    )
    asub = adm.add_subparsers(dest="command", required=True)

    p = asub.add_parser("migrate", help="Run database migrations")
    p.set_defaults(handler=_admin_migrate)

    summary = top.add_parser(
        "summary",
        help="Monthly spend plus price watchlist",
    )
    summary.add_argument(
        "--month",
        help="YYYY-MM (default: current month)",
    )
    summary.set_defaults(handler=_summary)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    level_name = os.environ.get("LOG_LEVEL", "WARNING").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.WARNING)
    )

    args = build_parser().parse_args(argv)
    actor = os.environ.get("MONEYTRACK_ACTOR") or getpass.getuser()
    handler: Handler = args.handler

    try:
        return handler(args, actor)
    except MoneyTrackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except MySQLError:
        logger.exception("Database error")
        print(
            "Error: a database error occurred. See the log for details.",
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    sys.exit(main())
