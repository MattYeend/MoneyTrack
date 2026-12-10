"""CSV export against a real MySQL server."""

from __future__ import annotations

import csv
import hashlib
import stat

import pytest

from moneytrack import cli
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

VIEWER = Principal("vera", Role.VIEWER)


def _seed(root_cursor, descriptions):
    root_cursor.execute("INSERT INTO accounts (name) VALUES ('Current')")
    account_id = root_cursor.lastrowid
    for index, (booked, description, amount) in enumerate(descriptions):
        root_cursor.execute(
            "INSERT INTO transactions "
            "(account_id, booked_on, description, amount_pence, dedupe_hash) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                account_id,
                booked,
                description,
                amount,
                hashlib.sha256(str(index).encode()).hexdigest(),
            ),
        )


def _read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def test_malicious_descriptions_are_neutralised_and_file_is_private(
    app_environment, root_cursor, tmp_path
):
    _seed(
        root_cursor,
        [
            ("2026-12-01", '=HYPERLINK("http://evil.example","x")', -2345),
            ("2026-12-02", "@SUM(A1)", 250000),
            ("2026-12-03", "Tesco", -100),
        ],
    )
    path = tmp_path / "tx.csv"
    assert finance.export_transactions(VIEWER, path) == {"rows": 3, "file": "tx.csv"}
    rows = _read(path)
    assert [r[3] for r in rows[1:]] == [
        '\'=HYPERLINK("http://evil.example","x")',
        "'@SUM(A1)",
        "Tesco",
    ]
    assert [r[4] for r in rows[1:]] == ["-23.45", "2500.00", "-1.00"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    root_cursor.execute(
        "SELECT actor, action, detail FROM audit_log WHERE action = 'EXPORT'"
    )
    assert root_cursor.fetchone()["actor"] == "vera"


def test_month_filter_and_paging(app_environment, root_cursor, tmp_path):
    _seed(
        root_cursor,
        [
            ("2026-11-30", "Old", -1),
            ("2026-12-01", "A", -2),
            ("2026-12-02", "B", -3),
            ("2027-01-01", "New", -4),
        ],
    )
    path = tmp_path / "dec.csv"
    finance.export_transactions(VIEWER, path, month="2026-12")
    assert [r[3] for r in _read(path)[1:]] == ["A", "B"]
    page = tmp_path / "page.csv"
    finance.export_transactions(VIEWER, page, month="2026-12", limit=1, offset=1)
    assert [r[3] for r in _read(page)[1:]] == ["B"]


def test_existing_file_is_not_overwritten_and_nothing_is_audited(
    app_environment, root_cursor, tmp_path
):
    _seed(root_cursor, [("2026-12-01", "A", -2)])
    path = tmp_path / "tx.csv"
    path.write_text("precious")
    with pytest.raises(Exception, match="already exists"):
        finance.export_transactions(VIEWER, path)
    assert path.read_text() == "precious"
    root_cursor.execute(
        "SELECT COUNT(*) AS total FROM audit_log WHERE action = 'EXPORT'"
    )
    assert root_cursor.fetchone()["total"] == 0


def test_cli_exports_a_report_with_budget_columns(
    signed_in_admin, root_cursor, tmp_path, capsys
):
    _seed(root_cursor, [("2026-12-01", "Spar", -3500)])
    root_cursor.execute("INSERT INTO categories (name) VALUES ('Food')")
    root_cursor.execute("UPDATE transactions SET category_id = LAST_INSERT_ID()")
    assert cli.main(["finance", "set-budget", "Food", "30.00"]) == 0
    path = tmp_path / "report.csv"
    assert (
        cli.main(
            ["finance", "export", "report", "--month", "2026-12", "--output", str(path)]
        )
        == 0
    )
    assert _read(path)[1] == ["Food", "35.00", "1", "30.00", "-5.00", "yes"]
    capsys.readouterr()
    assert (
        cli.main(
            ["finance", "export", "report", "--month", "2026-12", "--output", str(path)]
        )
        == cli.EXIT_ERROR
    )
    assert "--force" in capsys.readouterr().err
