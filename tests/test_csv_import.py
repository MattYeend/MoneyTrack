"""Tests for statement parsing."""

import io

import pytest

from moneytrack.errors import ValidationError
from moneytrack.finance import csv_import


def _parse(text, fmt="%Y-%m-%d"):
    return csv_import.parse_rows(io.StringIO(text), fmt)


def test_valid_rows_and_sequence_numbers():
    rows = _parse(
        "date,description,amount\n2026-12-01,Coffee,-2.50\n2026-12-01,Coffee,-2.50\n"
    )
    assert [r.seq for r in rows] == [1, 2]
    assert rows[0].amount_pence == -250
    first = csv_import.dedupe_hash(1, rows[0])
    second = csv_import.dedupe_hash(1, rows[1])
    assert first != second
    assert first == csv_import.dedupe_hash(1, rows[0])


def test_uk_date_format():
    rows = _parse("date,description,amount\n01/12/2026,Rent,-500\n", "%d/%m/%Y")
    assert rows[0].booked_on.isoformat() == "2026-12-01"


def test_missing_column_rejected():
    with pytest.raises(ValidationError, match="Missing columns"):
        _parse("date,amount\n2026-12-01,1\n")


def test_bad_date_reports_line_number():
    with pytest.raises(ValidationError, match="Line 3"):
        _parse("date,description,amount\n2026-12-01,A,1\nnot-a-date,B,2\n")


def test_zero_amount_rejected():
    with pytest.raises(ValidationError):
        _parse("date,description,amount\n2026-12-01,Nothing,0\n")


def test_unsupported_date_format_rejected():
    with pytest.raises(ValidationError, match="Unsupported"):
        _parse("date,description,amount\n2026-12-01,A,1\n", "%d-%b-%Y")


def test_missing_file_rejected(tmp_path):
    with pytest.raises(ValidationError):
        csv_import.read_statement(tmp_path / "missing.csv", "%Y-%m-%d")


def test_oversized_file_rejected(tmp_path, monkeypatch):
    path = tmp_path / "big.csv"
    path.write_text("date,description,amount\n2026-12-01,A,1\n")
    monkeypatch.setattr(csv_import, "MAX_FILE_BYTES", 5)
    with pytest.raises(ValidationError):
        csv_import.read_statement(path, "%Y-%m-%d")
