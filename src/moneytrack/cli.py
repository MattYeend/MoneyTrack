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
from urllib.parse import urlsplit

from mysql.connector import Error as MySQLError

from moneytrack import audit, auth, backup, migrations
from moneytrack.config import ConfigError, load_admin_config
from moneytrack.errors import (
    AuthenticationError,
    MoneyTrackError,
    PermissionDeniedError,
)
from moneytrack.finance import service as finance
from moneytrack.money import format_pence, parse_pence
from moneytrack.prices import service as prices
from moneytrack.security import Principal

logger = logging.getLogger(__name__)

Handler = Callable[[argparse.Namespace, Any], int]

EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_DATABASE = 3
EXIT_PRICE_CHECK_FAILED = 4
EXIT_TAMPERING = 5
EXIT_DENIED = 6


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
        line = (
            f"  {row['category']:<24} {format_pence(row['spent_pence']):>12}"
            f"  ({row['transactions']} transactions)"
        )
        if row["budget_pence"] is not None:
            line += (
                f"  budget {format_pence(row['budget_pence'])}"
                f", left {format_pence(row['remaining_pence'])}"
            )
            if row["over_budget"]:
                line += "  OVER BUDGET"
        print(line)


def _current_month() -> str:
    return date.today().strftime("%Y-%m")  # noqa: DTZ011


# Finance handlers
def _add_account(args: argparse.Namespace, who: Principal) -> int:
    _print_json({"id": finance.add_account(who, args.name, args.currency)})
    return 0


def _add_category(args: argparse.Namespace, who: Principal) -> int:
    _print_json({"id": finance.add_category(who, args.name)})
    return 0


def _add_rule(args: argparse.Namespace, who: Principal) -> int:
    finance.add_rule(who, args.category, args.pattern)
    _print_json({"rule": args.pattern, "category": args.category})
    return 0


def _list_rules(args: argparse.Namespace, who: Principal) -> int:
    _print_json(finance.list_rules(who))
    return 0


def _delete_rule(args: argparse.Namespace, who: Principal) -> int:
    finance.delete_rule(who, args.pattern)
    _print_json({"deleted": args.pattern})
    return 0


def _test_rule(args: argparse.Namespace, who: Principal) -> int:
    _print_json(finance.test_rule(who, args.pattern, args.limit))
    return 0


def _import(args: argparse.Namespace, who: Principal) -> int:
    _print_json(
        finance.import_statement(who, args.account, Path(args.file), args.date_format)
    )
    return 0


def _apply_rules(args: argparse.Namespace, who: Principal) -> int:
    _print_json({"categorised": finance.apply_rules(who)})
    return 0


def _set_budget(args: argparse.Namespace, who: Principal) -> int:
    finance.set_budget(who, args.category, args.amount)
    _print_json({"category": args.category, "monthly_pence": args.amount})
    return 0


def _budgets(args: argparse.Namespace, who: Principal) -> int:
    _print_json(finance.list_budgets(who))
    return 0


def _export_transactions(args: argparse.Namespace, who: Principal) -> int:
    _print_json(
        finance.export_transactions(
            who, Path(args.output), args.month, args.limit, args.offset, args.force
        )
    )
    return 0


def _export_report(args: argparse.Namespace, who: Principal) -> int:
    _print_json(finance.export_report(who, Path(args.output), args.month, args.force))
    return 0


def _transactions(args: argparse.Namespace, who: Principal) -> int:
    _print_json(finance.list_transactions(who, args.limit, args.offset))
    return 0


def _report(args: argparse.Namespace, who: Principal) -> int:
    _print_report(finance.monthly_report(who, args.month or _current_month()))
    return 0


# Price handlers
def _prices_add(args: argparse.Namespace, who: Principal) -> int:
    product_id = prices.add_product(
        who, args.name, args.url, args.selector, args.target
    )
    _print_json({"id": product_id, "name": args.name})
    return 0


def _prices_set_url(args: argparse.Namespace, who: Principal) -> int:
    if not args.yes:
        if not sys.stdin.isatty():
            raise ConfigError("Confirm with --yes (no terminal to ask in)")
        host = urlsplit(args.url).hostname or "?"
        if (
            input(f"Change the URL of {args.name!r} to a page on {host}? [y/N] ")
            .strip()
            .lower()
            != "y"
        ):
            print("Cancelled", file=sys.stderr)
            return EXIT_ERROR
    _print_json({"name": args.name, "url": prices.set_url(who, args.name, args.url)})
    return 0


def _prices_check(args: argparse.Namespace, who: Principal) -> int:
    results = prices.check_prices(who)
    _print_json([asdict(result) for result in results])
    return EXIT_PRICE_CHECK_FAILED if any(result.error for result in results) else 0


def _prices_history(args: argparse.Namespace, who: Principal) -> int:
    _print_json(prices.history(who, args.name, args.limit))
    return 0


def _prices_list(args: argparse.Namespace, who: Principal) -> int:
    _print_json(prices.list_products(who))
    return 0


def _prices_remove(args: argparse.Namespace, who: Principal) -> int:
    prices.remove_product(who, args.name)
    _print_json({"removed": args.name})
    return 0


# Audit handlers
def _audit_verify(args: argparse.Namespace, who: Principal) -> int:
    result = audit.verify(who)
    _print_json(asdict(result))
    return 0 if result.ok else EXIT_TAMPERING


def _audit_export(args: argparse.Namespace, who: Principal) -> int:
    for row in audit.export_rows(who, args.after_id, args.limit):
        print(json.dumps(row, default=str, sort_keys=True))
    return 0


# User management handlers (admin role)
def _read_new_password(args: argparse.Namespace) -> str:
    """Read a new password from an environment variable or a confirmed prompt."""
    if args.password_env:
        value = os.environ.get(args.password_env, "")
        if not value:
            raise ConfigError(f"Environment variable {args.password_env} is empty")
        return value
    if not sys.stdin.isatty():
        raise ConfigError("No terminal: use --password-env to supply the password")
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Repeat password: "):
        raise ConfigError("Passwords do not match")
    return first


def _user_add(args: argparse.Namespace, who: Principal) -> int:
    user_id = auth.add_user(who, args.username, _read_new_password(args), args.role)
    _print_json({"id": user_id, "username": args.username, "role": args.role})
    return 0


def _user_list(args: argparse.Namespace, who: Principal) -> int:
    _print_json(auth.list_users(who))
    return 0


def _user_deactivate(args: argparse.Namespace, who: Principal) -> int:
    auth.deactivate_user(who, args.username)
    _print_json({"deactivated": args.username})
    return 0


def _user_set_password(args: argparse.Namespace, who: Principal) -> int:
    auth.set_password(who, args.username, _read_new_password(args))
    _print_json({"password_set": args.username})
    return 0


# Administration handlers (database administrator credentials, no sign-in)
def _admin_migrate(args: argparse.Namespace, who: None) -> int:
    applied = migrations.migrate(
        load_admin_config(),
        Path(args.directory),
        Path(args.grants) if args.grants else None,
        args.app_host,
    )
    _print_json({"applied": applied})
    return 0


def _admin_bootstrap(args: argparse.Namespace, who: None) -> int:
    auth.bootstrap_admin(load_admin_config(), args.username, _read_new_password(args))
    _print_json({"admin_created": args.username})
    return 0


def _admin_backup(args: argparse.Namespace, who: None) -> int:
    recipient = args.recipient or os.environ.get("BACKUP_AGE_RECIPIENT", "")
    if not recipient:
        raise ConfigError("Give --recipient or set BACKUP_AGE_RECIPIENT")
    cfg = load_admin_config()
    result = backup.create_backup(
        cfg, Path(args.directory), recipient, args.keep, args.docker_service
    )
    if args.verify:
        identity = args.identity or os.environ.get("BACKUP_AGE_IDENTITY", "")
        if not identity:
            raise ConfigError("--verify needs --identity or BACKUP_AGE_IDENTITY")
        check = backup.verify_backup(
            cfg,
            Path(args.directory) / str(result["file"]),
            Path(identity),
            args.docker_service,
        )
        result["verified"] = check.ok
        if not check.ok:
            _print_json({**result, "differences": check.differences})
            return EXIT_ERROR
    _print_json(result)
    return 0


def _admin_verify_backup(args: argparse.Namespace, who: None) -> int:
    identity = args.identity or os.environ.get("BACKUP_AGE_IDENTITY", "")
    if not identity:
        raise ConfigError("Give --identity or set BACKUP_AGE_IDENTITY")
    check = backup.verify_backup(
        load_admin_config(),
        Path(args.file),
        Path(identity),
        args.docker_service,
        args.allow_drift,
    )
    _print_json(asdict(check))
    return 0 if check.ok else EXIT_ERROR


def _money_or(value: Any, fallback: str) -> str:
    return format_pence(int(value)) if value is not None else fallback


def _summary(args: argparse.Namespace, who: Principal) -> int:
    _print_report(finance.monthly_report(who, args.month or _current_month()))
    print("\nPrice watchlist:")
    for row in prices.watchlist_status(who):
        print(
            f"  {row['name']:<24} "
            f"now {_money_or(row['latest_pence'], 'n/a'):>10}"
            f"  target {_money_or(row['target_price_pence'], 'none'):>10}"
            f"  lowest {_money_or(row['lowest_pence'], 'n/a'):>10}"
        )
    return 0


def _add_password_source(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--password-env",
        metavar="VAR",
        help="Read the new password from this environment variable (default: prompt)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="moneytrack", description=__doc__)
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

    p = fsub.add_parser("add-rule", help="Categorise descriptions containing text")
    p.add_argument("category")
    p.add_argument("pattern")
    p.set_defaults(handler=_add_rule)

    p = fsub.add_parser("set-budget", help="Set or change a category's monthly budget")
    p.add_argument("category")
    p.add_argument("amount", type=_pence_arg, help="Pounds, for example 250.00")
    p.set_defaults(handler=_set_budget)

    p = fsub.add_parser("budgets", help="List monthly budgets")
    p.set_defaults(handler=_budgets)

    p = fsub.add_parser("list-rules", help="List rules in the order they are applied")
    p.set_defaults(handler=_list_rules)

    p = fsub.add_parser("delete-rule", help="Delete a rule by its pattern")
    p.add_argument("pattern")
    p.set_defaults(handler=_delete_rule)

    p = fsub.add_parser(
        "test-rule", help="Show what a pattern would match, changing nothing"
    )
    p.add_argument("pattern")
    p.add_argument(
        "--limit", type=int, default=20, help="Example rows to show (1 to 200)"
    )
    p.set_defaults(handler=_test_rule)

    exp = fsub.add_parser("export", help="Export to a private CSV file")
    esub = exp.add_subparsers(dest="export_kind", required=True)

    p = esub.add_parser("transactions", help="Export transactions")
    p.add_argument("--output", required=True, help="New file to create (mode 0600)")
    p.add_argument("--month", help="Only this month, YYYY-MM")
    p.add_argument("--limit", type=int, default=10_000)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--force", action="store_true", help="Replace an existing file")
    p.set_defaults(handler=_export_transactions)

    p = esub.add_parser("report", help="Export the monthly category report")
    p.add_argument("--output", required=True, help="New file to create (mode 0600)")
    p.add_argument("--month", required=True, help="YYYY-MM")
    p.add_argument("--force", action="store_true", help="Replace an existing file")
    p.set_defaults(handler=_export_report)

    p = fsub.add_parser("import", help="Import a bank statement CSV")
    p.add_argument("account")
    p.add_argument("file")
    p.add_argument("--date-format", default="%Y-%m-%d")
    p.set_defaults(handler=_import)

    p = fsub.add_parser("apply-rules", help="Categorise existing transactions")
    p.set_defaults(handler=_apply_rules)

    p = fsub.add_parser("transactions", help="List recent transactions")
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
    p.add_argument("--source", choices=["html", "json"], default="html")
    p.add_argument("--selector", help="CSS selector for the price (html source)")
    p.add_argument(
        "--pointer",
        help="JSON pointer to the price, e.g. /offers/0/price (json source)",
    )
    p.add_argument("--target", type=_pence_arg, help="Alert at or below this price")
    p.set_defaults(handler=_prices_add)

    p = psub.add_parser(
        "set-url", help="Change a product's URL (asks for confirmation)"
    )
    p.add_argument("name")
    p.add_argument("url")
    p.add_argument("--yes", action="store_true", help="Do not ask for confirmation")
    p.set_defaults(handler=_prices_set_url)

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

    aud = top.add_parser("audit", help="Audit log integrity (admin role)")
    usub = aud.add_subparsers(dest="command", required=True)

    p = usub.add_parser(
        "verify", help="Check the audit hash chain (exit 5 if tampered)"
    )
    p.set_defaults(handler=_audit_verify)

    p = usub.add_parser("export", help="Print chained audit rows as JSON lines")
    p.add_argument("--after-id", type=int, default=0)
    p.add_argument("--limit", type=int, default=1000)
    p.set_defaults(handler=_audit_export)

    usr = top.add_parser("user", help="User management (admin role)")
    ssub = usr.add_subparsers(dest="command", required=True)

    p = ssub.add_parser("add", help="Create a user")
    p.add_argument("username")
    p.add_argument("--role", choices=["viewer", "editor", "admin"], required=True)
    _add_password_source(p)
    p.set_defaults(handler=_user_add)

    p = ssub.add_parser("list", help="List users")
    p.set_defaults(handler=_user_list)

    p = ssub.add_parser("deactivate", help="Deactivate a user")
    p.add_argument("username")
    p.set_defaults(handler=_user_deactivate)

    p = ssub.add_parser("set-password", help="Reset a password and clear any lock")
    p.add_argument("username")
    _add_password_source(p)
    p.set_defaults(handler=_user_set_password)

    adm = top.add_parser("admin", help="Administration (uses ADMIN_DB_* credentials)")
    asub = adm.add_subparsers(dest="command", required=True)

    p = asub.add_parser("migrate", help="Apply pending SQL migrations")
    p.add_argument("--directory", default="sql/migrations")
    p.add_argument("--grants", help="Grants script to run after the migrations")
    p.add_argument(
        "--app-host", default="localhost", help="Host of the application user"
    )
    p.set_defaults(handler=_admin_migrate)

    p = asub.add_parser("backup", help="Create an encrypted, rotated database backup")
    p.add_argument("--directory", default="backups")
    p.add_argument("--recipient", help="age public key (or set BACKUP_AGE_RECIPIENT)")
    p.add_argument(
        "--keep", type=int, default=backup.DEFAULT_KEEP, help="Backups to keep"
    )
    p.add_argument("--docker-service", help="Run mysqldump inside this Compose service")
    p.add_argument(
        "--verify", action="store_true", help="Restore and check it straight away"
    )
    p.add_argument("--identity", help="age identity file, for --verify")
    p.set_defaults(handler=_admin_backup)

    p = asub.add_parser(
        "verify-backup", help="Restore a backup into a scratch database"
    )
    p.add_argument("file")
    p.add_argument("--identity", help="age identity file (or set BACKUP_AGE_IDENTITY)")
    p.add_argument(
        "--docker-service", help="Run the checks inside this Compose service"
    )
    p.add_argument(
        "--allow-drift", action="store_true", help="Do not fail if counts differ"
    )
    p.set_defaults(handler=_admin_verify_backup)

    p = asub.add_parser("bootstrap", help="Create the first admin user")
    p.add_argument("username")
    _add_password_source(p)
    p.set_defaults(handler=_admin_bootstrap)

    p = top.add_parser("summary", help="Monthly spend plus price watchlist")
    p.add_argument("--month", help="YYYY-MM (default: current month)")
    p.set_defaults(handler=_summary)

    return parser


def _sign_in() -> Principal:
    """Authenticate from MONEYTRACK_USER and a password from the environment or prompt."""
    username = os.environ.get("MONEYTRACK_USER", "").strip()
    if not username:
        raise ConfigError("MONEYTRACK_USER is not set")
    password = os.environ.get("MONEYTRACK_PASSWORD", "")
    if not password:
        if not sys.stdin.isatty():
            raise ConfigError(
                "Set MONEYTRACK_PASSWORD, or run in a terminal to be asked"
            )
        password = getpass.getpass(f"Password for {username}: ")
    return auth.authenticate(username, password)


def main(argv: Sequence[str] | None = None) -> int:
    level_name = os.environ.get("LOG_LEVEL", "WARNING").upper()
    logging.basicConfig(level=getattr(logging, level_name, logging.WARNING))

    args = build_parser().parse_args(argv)
    handler: Handler = args.handler

    try:
        who = None if args.domain == "admin" else _sign_in()
        return handler(args, who)
    except (AuthenticationError, PermissionDeniedError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_DENIED
    except MoneyTrackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except MySQLError:
        logger.exception("Database error")
        print(
            "Error: a database error occurred. See the log for details.",
            file=sys.stderr,
        )
        return EXIT_DATABASE


if __name__ == "__main__":
    sys.exit(main())
