"""Tests for safe CSV export (no database)."""

from __future__ import annotations

import csv
import os
import stat
from contextlib import contextmanager
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from moneytrack.errors import ValidationError
from moneytrack.finance import export, service
from moneytrack.security import Principal, Role

VIEWER = Principal("vera", Role.VIEWER)


@pytest.mark.parametrize(
    "value",
    [
        '=HYPERLINK("http://evil.example","click")',
        "@SUM(A1:A9)",
        "+1+1",
        "-2+3",
        "\t=1+1",
        "\r=1+1",
        "\n=1+1",
        "   =1+1",  # leading spaces do not hide a formula
        "=cmd|' /C calc'!A0",
    ],
)
def test_formula_cells_are_neutralised(value):
    cleaned = export.neutralise(value)
    assert cleaned == "'" + value
    assert not cleaned.lstrip(" ").startswith(export._FORMULA_STARTS)


@pytest.mark.parametrize("value", ["Tesco", "a=b", "100% sure", "Cafe Nero", "", None])
def test_ordinary_text_is_unchanged(value):
    assert export.neutralise(value) == ("" if value is None else value)


@pytest.mark.parametrize(
    ("pence", "expected"),
    [
        (-2345, "-23.45"),
        (5, "0.05"),
        (-5, "-0.05"),
        (0, "0.00"),
        (123456789, "1234567.89"),
        (100, "1.00"),
    ],
)
def test_amounts_are_exact_decimal_strings(pence, expected):
    assert export.pence_to_decimal(pence) == expected


@pytest.mark.parametrize(
    ("limit", "offset"), [(0, 0), (-1, 0), (export.MAX_EXPORT_ROWS + 1, 0), (10, -1)]
)
def test_paging_limits(limit, offset):
    with pytest.raises(ValidationError):
        export.check_paging(limit, offset)


def _read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def test_written_file_is_private_and_round_trips(tmp_path):
    path = tmp_path / "out.csv"
    count = export.write_csv(path, ["a", "b"], [["x", "1.00"], ["y,z", 'say "hi"']])
    assert count == 2
    assert _read(path) == [["a", "b"], ["x", "1.00"], ["y,z", 'say "hi"']]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_mode_is_private_even_with_a_permissive_umask(tmp_path):
    old = os.umask(0)
    try:
        path = tmp_path / "out.csv"
        export.write_csv(path, ["a"], [["1"]])
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_existing_file_is_refused_without_force(tmp_path):
    path = tmp_path / "out.csv"
    path.write_text("keep me")
    with pytest.raises(ValidationError, match="--force"):
        export.write_csv(path, ["a"], [["1"]])
    assert path.read_text() == "keep me"


def test_force_replaces_and_tightens_the_mode(tmp_path):
    path = tmp_path / "out.csv"
    path.write_text("old")
    path.chmod(0o644)
    export.write_csv(path, ["a"], [["1"]], force=True)
    assert _read(path) == [["a"], ["1"]]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_symbolic_links_are_refused(tmp_path):
    target = tmp_path / "target.csv"
    target.write_text("do not touch")
    link = tmp_path / "link.csv"
    link.symlink_to(target)
    for force in (False, True):
        with pytest.raises(ValidationError, match="not a link"):
            export.write_csv(link, ["a"], [["1"]], force=force)
    assert target.read_text() == "do not touch"


def test_folder_and_missing_parent_are_refused(tmp_path):
    with pytest.raises(ValidationError):
        export.write_csv(tmp_path, ["a"], [])
    with pytest.raises(ValidationError, match="folder does not exist"):
        export.write_csv(tmp_path / "nope" / "out.csv", ["a"], [])


# Service


@contextmanager
def _fake_cursor(cursor):
    yield cursor


def _rows():
    return [
        {
            "id": 1,
            "booked_on": date(2026, 12, 1),
            "account": "Current",
            "category": None,
            "description": '=HYPERLINK("http://evil.example","x")',
            "amount_pence": -2345,
        },
        {
            "id": 2,
            "booked_on": date(2026, 12, 2),
            "account": "Current",
            "category": "Pay",
            "description": "@SUM(A1)",
            "amount_pence": 250000,
        },
    ]


def test_service_export_neutralises_text_but_not_amounts(tmp_path):
    cursor = MagicMock()
    path = tmp_path / "tx.csv"
    with (
        patch(
            "moneytrack.finance.service.get_cursor",
            side_effect=lambda: _fake_cursor(cursor),
        ),
        patch("moneytrack.finance.service.repository") as repo,
        patch("moneytrack.finance.service.audit") as audit_mock,
    ):
        repo.export_transactions.return_value = _rows()
        result = service.export_transactions(VIEWER, path)
    rows = _read(path)
    assert rows[0] == ["date", "account", "category", "description", "amount"]
    assert rows[1][3].startswith("'=HYPERLINK")
    assert rows[1][4] == "-23.45"  # a real amount keeps its minus sign
    assert rows[2][3] == "'@SUM(A1)"
    assert rows[2][4] == "2500.00"
    assert result == {"rows": 2, "file": "tx.csv"}
    detail = audit_mock.record.call_args.args[3]
    assert detail["kind"] == "transactions" and "tx.csv" not in str(detail)


def test_service_export_passes_month_bounds_and_paging(tmp_path):
    with (
        patch(
            "moneytrack.finance.service.get_cursor",
            side_effect=lambda: _fake_cursor(MagicMock()),
        ),
        patch("moneytrack.finance.service.repository") as repo,
        patch("moneytrack.finance.service.audit"),
    ):
        repo.export_transactions.return_value = []
        service.export_transactions(VIEWER, tmp_path / "a.csv", "2026-12", 5, 10)
    args = repo.export_transactions.call_args.args
    assert (args[1].isoformat(), args[2].isoformat(), args[3], args[4]) == (
        "2026-12-01", "2027-01-01", 5, 10,
    )  # fmt: skip


def test_invalid_paging_stops_before_any_database_or_file_work(tmp_path):
    with patch("moneytrack.finance.service.get_cursor") as cursor_mock:
        with pytest.raises(ValidationError):
            service.export_transactions(VIEWER, tmp_path / "a.csv", limit=0)
        cursor_mock.assert_not_called()
    assert not (tmp_path / "a.csv").exists()


def test_report_export_columns(tmp_path):
    report = {
        "month": "2026-12",
        "categories": [
            {"category": "=EVIL()", "spent_pence": 35000, "transactions": 3,
             "budget_pence": 30000, "remaining_pence": -5000, "over_budget": True},
            {"category": "Fun", "spent_pence": 100, "transactions": 1,
             "budget_pence": None, "remaining_pence": None, "over_budget": False},
        ],
    }  # fmt: skip
    path = tmp_path / "report.csv"
    with (
        patch("moneytrack.finance.service.monthly_report", return_value=report),
        patch(
            "moneytrack.finance.service.get_cursor",
            side_effect=lambda: _fake_cursor(MagicMock()),
        ),
        patch("moneytrack.finance.service.audit"),
    ):
        service.export_report(VIEWER, path, "2026-12")
    assert _read(path) == [
        ["category", "spent", "transactions", "budget", "remaining", "over_budget"],
        ["'=EVIL()", "350.00", "3", "300.00", "-50.00", "yes"],
        ["Fun", "1.00", "1", "", "", "no"],
    ]
