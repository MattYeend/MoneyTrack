"""Unit tests for the audit hash chain (no database)."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from moneytrack import audit
from moneytrack.errors import PermissionDeniedError, ValidationError
from moneytrack.security import Principal, Role

ADMIN = Principal("root_admin", Role.ADMIN)
T0 = datetime(2026, 12, 8, 10, 30, 15, 123456)


def _hash(prev=audit.GENESIS_HASH, actor="alice", action="TEST", detail="{}", at=T0):
    return audit.compute_row_hash(prev, actor, action, detail, at)


def test_hash_is_deterministic_and_64_hex():
    assert _hash() == _hash()
    assert len(_hash()) == 64
    int(_hash(), 16)


@pytest.mark.parametrize(
    "change",
    [
        {"prev": "1" * 64},
        {"actor": "bob"},
        {"action": "OTHER"},
        {"detail": '{"a":1}'},
        {"at": datetime(2026, 12, 8, 10, 30, 15, 123457)},
    ],
)
def test_every_field_changes_the_hash(change):
    assert _hash(**change) != _hash()


def test_separator_prevents_field_boundary_ambiguity():
    assert _hash(actor="ab", action="c") != _hash(actor="a", action="bc")


def test_canonical_detail_ignores_key_order_and_spacing():
    assert audit.canonical_detail({"b": 1, "a": "x"}) == '{"a":"x","b":1}'
    assert audit.canonical_detail({"a": "é"}) == '{"a":"\\u00e9"}'


def test_record_chains_to_the_head_and_updates_it():
    cursor = MagicMock()
    cursor.fetchone.return_value = {"last_hash": "a" * 64}
    cursor.lastrowid = 7
    audit.record(cursor, "alice", "ACCOUNT_ADD", {"name": "Current"})

    select_sql = cursor.execute.call_args_list[0].args[0]
    assert "FOR UPDATE" in select_sql  # serialises concurrent writers
    insert_sql, insert_params = cursor.execute.call_args_list[1].args
    assert "%s" in insert_sql
    actor, action, detail, occurred_at, prev_hash, row_hash = insert_params
    assert (actor, action, prev_hash) == ("alice", "ACCOUNT_ADD", "a" * 64)
    assert row_hash == audit.compute_row_hash(
        "a" * 64, "alice", "ACCOUNT_ADD", detail, occurred_at
    )
    update_sql, update_params = cursor.execute.call_args_list[2].args
    assert "UPDATE audit_chain_head" in update_sql
    assert update_params == (row_hash, 7)


def test_record_requires_the_chain_head():
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    with pytest.raises(RuntimeError, match="admin migrate"):
        audit.record(cursor, "alice", "X", {})


class FakeAuditCursor:
    """Answers the three queries used by verify_chain from in-memory data."""

    def __init__(self, rows, head, legacy=0):
        self.rows, self.head, self.legacy = rows, head, legacy
        self._result = None

    def execute(self, sql, params=()):
        if "COUNT(*)" in sql:
            self._result = [{"total": self.legacy}]
        elif "FROM audit_chain_head" in sql:
            self._result = [self.head] if self.head else []
        else:
            after_id, size = params
            self._result = [r for r in self.rows if r["id"] > after_id][:size]

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


def _build_chain(count=5):
    rows, prev = [], audit.GENESIS_HASH
    for i in range(1, count + 1):
        detail = {"n": i}
        # The driver returns JSON columns as text with MySQL's own spacing.
        stored = json.dumps(detail)
        row_hash = audit.compute_row_hash(
            prev, "alice", "TEST", audit.canonical_detail(detail), T0
        )
        rows.append(
            {
                "id": i * 10,
                "actor": "alice",
                "action": "TEST",
                "detail": stored,
                "occurred_at": T0,
                "prev_hash": prev,
                "row_hash": row_hash,
            }
        )
        prev = row_hash
    head = {"last_hash": prev, "last_id": rows[-1]["id"]}
    return rows, head


def test_intact_chain_verifies():
    rows, head = _build_chain()
    result = audit.verify_chain(FakeAuditCursor(rows, head, legacy=3))
    assert result.ok is True
    assert (result.checked, result.legacy_rows) == (5, 3)
    assert result.first_bad_id is None


def test_empty_log_with_genesis_head_is_ok():
    head = {"last_hash": audit.GENESIS_HASH, "last_id": 0}
    assert audit.verify_chain(FakeAuditCursor([], head)).ok is True


def test_edited_row_is_detected():
    rows, head = _build_chain()
    rows[2]["actor"] = "mallory"
    result = audit.verify_chain(FakeAuditCursor(rows, head))
    assert (result.ok, result.first_bad_id) == (False, 30)
    assert "contents" in result.reason


def test_edited_detail_is_detected():
    rows, head = _build_chain()
    rows[1]["detail"] = json.dumps({"n": 999})
    result = audit.verify_chain(FakeAuditCursor(rows, head))
    assert (result.ok, result.first_bad_id) == (False, 20)


def test_removed_middle_row_is_detected():
    rows, head = _build_chain()
    del rows[2]
    result = audit.verify_chain(FakeAuditCursor(rows, head))
    assert (result.ok, result.first_bad_id) == (False, 40)
    assert "Previous hash" in result.reason


def test_removed_newest_rows_are_detected_through_the_head():
    rows, head = _build_chain()
    del rows[-2:]
    result = audit.verify_chain(FakeAuditCursor(rows, head))
    assert result.ok is False
    assert "head" in result.reason


def test_all_rows_removed_is_detected():
    _, head = _build_chain()
    result = audit.verify_chain(FakeAuditCursor([], head))
    assert result.ok is False


def test_missing_head_is_reported():
    rows, _ = _build_chain()
    result = audit.verify_chain(FakeAuditCursor(rows, None))
    assert (result.ok, result.reason) == (False, "Chain head row is missing")


def test_verification_pages_through_large_logs(monkeypatch):
    monkeypatch.setattr(audit, "BATCH_SIZE", 2)
    rows, head = _build_chain(7)
    result = audit.verify_chain(FakeAuditCursor(rows, head))
    assert (result.ok, result.checked) == (True, 7)


@pytest.mark.parametrize(
    "after_id,limit", [(-1, 10), (0, 0), (0, audit.MAX_EXPORT_ROWS + 1)]
)
def test_export_limits_validated(after_id, limit):
    with pytest.raises(ValidationError):
        audit.export_rows(ADMIN, after_id, limit)


@pytest.mark.parametrize("role", [Role.VIEWER, Role.EDITOR])
def test_only_admins_can_verify_or_export(role):
    who = Principal("someone", role)
    with pytest.raises(PermissionDeniedError):
        audit.verify(who)
    with pytest.raises(PermissionDeniedError):
        audit.export_rows(who)
