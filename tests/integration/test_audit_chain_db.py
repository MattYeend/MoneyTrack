"""Audit hash chain tests against a real MySQL server."""

from __future__ import annotations

import contextlib
import json
import threading

import mysql.connector
import pytest

from moneytrack import audit, cli
from moneytrack.finance import service as finance
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

EDITOR = Principal("alice", Role.EDITOR)
ADMIN = Principal("root_admin", Role.ADMIN)


@contextlib.contextmanager
def _immutability_triggers_off(cursor):
    """Simulate a database administrator who bypasses the immutability triggers."""
    cursor.execute("DROP TRIGGER trg_audit_log_block_update")
    cursor.execute("DROP TRIGGER trg_audit_log_block_delete")
    try:
        yield
    finally:
        for name, event in (("update", "UPDATE"), ("delete", "DELETE")):
            cursor.execute(
                f"CREATE TRIGGER trg_audit_log_block_{name} BEFORE {event} ON audit_log "
                "FOR EACH ROW SIGNAL SQLSTATE '45000' "
                "SET MESSAGE_TEXT = 'audit_log is immutable'"
            )


def _write_three_rows():
    finance.add_account(EDITOR, "Current")
    finance.add_category(EDITOR, "Groceries")
    finance.add_category(EDITOR, "Rent")


def test_service_writes_form_a_valid_chain(app_environment, root_cursor):
    _write_three_rows()
    root_cursor.execute("SELECT prev_hash, row_hash FROM audit_log ORDER BY id")
    rows = root_cursor.fetchall()
    assert rows[0]["prev_hash"] == audit.GENESIS_HASH
    assert rows[1]["prev_hash"] == rows[0]["row_hash"]
    assert rows[2]["prev_hash"] == rows[1]["row_hash"]
    result = audit.verify(ADMIN)
    assert (result.ok, result.checked, result.legacy_rows) == (True, 3, 0)


def test_empty_log_verifies(app_environment):
    assert audit.verify(ADMIN).ok is True


def test_legacy_rows_are_counted_not_verified(app_environment, root_cursor):
    root_cursor.execute(
        "INSERT INTO audit_log (actor, action, detail) VALUES ('old', 'LEGACY', '{}')"
    )
    _write_three_rows()
    result = audit.verify(ADMIN)
    assert (result.ok, result.checked, result.legacy_rows) == (True, 3, 1)


def test_edited_row_is_detected(app_environment, root_cursor):
    _write_three_rows()
    root_cursor.execute("SELECT id FROM audit_log ORDER BY id")
    ids = [row["id"] for row in root_cursor.fetchall()]
    with _immutability_triggers_off(root_cursor):
        root_cursor.execute(
            "UPDATE audit_log SET actor = 'mallory' WHERE id = %s", (ids[1],)
        )
    result = audit.verify(ADMIN)
    assert (result.ok, result.first_bad_id) == (False, ids[1])


def test_removed_middle_row_is_detected(app_environment, root_cursor):
    _write_three_rows()
    root_cursor.execute("SELECT id FROM audit_log ORDER BY id")
    ids = [row["id"] for row in root_cursor.fetchall()]
    with _immutability_triggers_off(root_cursor):
        root_cursor.execute("DELETE FROM audit_log WHERE id = %s", (ids[1],))
    result = audit.verify(ADMIN)
    assert (result.ok, result.first_bad_id) == (False, ids[2])


def test_removed_newest_row_is_detected(app_environment, root_cursor):
    _write_three_rows()
    with _immutability_triggers_off(root_cursor):
        root_cursor.execute("DELETE FROM audit_log ORDER BY id DESC LIMIT 1")
    result = audit.verify(ADMIN)
    assert result.ok is False
    assert "head" in result.reason


def test_concurrent_writers_cannot_fork_the_chain(app_environment, root_cursor):
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for i in range(10):
                finance.add_category(EDITOR, f"Cat{worker_id}x{i}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    root_cursor.execute(
        "SELECT COUNT(*) AS total, COUNT(DISTINCT prev_hash) AS prevs, "
        "COUNT(DISTINCT row_hash) AS hashes FROM audit_log"
    )
    counts = root_cursor.fetchone()
    assert (counts["total"], counts["prevs"], counts["hashes"]) == (40, 40, 40)
    result = audit.verify(ADMIN)
    assert (result.ok, result.checked) == (True, 40)


def test_application_user_privileges_on_the_chain_head(app_cursor):
    app_cursor.execute("SELECT last_id FROM audit_chain_head")
    assert app_cursor.fetchone() is not None
    for statement in (
        "INSERT INTO audit_chain_head (id, last_hash) VALUES (2, 'x')",
        "DELETE FROM audit_chain_head",
    ):
        with pytest.raises(mysql.connector.Error) as excinfo:
            app_cursor.execute(statement)
        assert excinfo.value.errno == 1142


def test_chain_head_check_constraint_allows_only_one_row(root_cursor):
    with pytest.raises(mysql.connector.Error) as excinfo:
        root_cursor.execute(
            "INSERT INTO audit_chain_head (id, last_hash) VALUES (2, REPEAT('0', 64))"
        )
    assert excinfo.value.errno == 3819


def test_export_returns_chained_rows_with_decoded_details(app_environment):
    _write_three_rows()
    rows = audit.export_rows(ADMIN, after_id=0, limit=2)
    assert len(rows) == 2
    assert rows[0]["detail"] == {"currency": "GBP", "name": "Current"}
    later = audit.export_rows(ADMIN, after_id=rows[-1]["id"], limit=10)
    assert len(later) == 1
    assert later[0]["prev_hash"] == rows[-1]["row_hash"]


def test_cli_verify_exit_codes(signed_in_admin, root_cursor, capsys):
    _write_three_rows()
    assert cli.main(["audit", "verify"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    with _immutability_triggers_off(root_cursor):
        root_cursor.execute("UPDATE audit_log SET action = 'FORGED' LIMIT 1")
    assert cli.main(["audit", "verify"]) == 5
    assert json.loads(capsys.readouterr().out)["ok"] is False
