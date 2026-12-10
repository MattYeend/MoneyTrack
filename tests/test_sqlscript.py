"""Tests for the SQL script splitter."""

from pathlib import Path

import pytest

from moneytrack.sqlscript import split_statements

SCHEMA = (
    Path(__file__).resolve().parents[1]
    / "sql"
    / "migrations"
    / "001_initial_schema.sql"
)


def test_splits_plain_statements_and_skips_comments():
    script = "-- note\nSELECT 1;\n\nSELECT 2;\n"
    assert split_statements(script) == ["SELECT 1", "SELECT 2"]


def test_delimiter_directive_keeps_trigger_body_together():
    script = (
        "DELIMITER $$\n"
        "CREATE TRIGGER t BEFORE UPDATE ON x FOR EACH ROW\n"
        "BEGIN\n"
        "    SIGNAL SQLSTATE '45000';\n"
        "END$$\n"
        "DELIMITER ;\n"
        "SELECT 1;\n"
    )
    statements = split_statements(script)
    assert len(statements) == 2
    assert statements[0].startswith("CREATE TRIGGER t")
    assert "SIGNAL SQLSTATE '45000';" in statements[0]
    assert statements[0].endswith("END")
    assert statements[1] == "SELECT 1"


def test_incomplete_statement_rejected():
    with pytest.raises(ValueError, match="middle of a statement"):
        split_statements("SELECT 1")


def test_real_schema_splits_into_expected_statements():
    statements = split_statements(SCHEMA.read_text())
    triggers = [s for s in statements if s.startswith("CREATE TRIGGER")]
    tables = [s for s in statements if s.startswith("CREATE TABLE")]
    assert len(tables) == 7
    assert len(triggers) == 2
