"""Tamper-evident audit trail written in the same transaction as the change.

Every row stores the SHA-256 hash of the previous row and its own hash, so editing,
removing or reordering rows breaks the chain. See ``docs/AUDIT_LOG.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mysql.connector.abstracts import MySQLCursorAbstract

from moneytrack.db import get_cursor
from moneytrack.errors import ValidationError
from moneytrack.security import Principal, Role, require

GENESIS_HASH = "0" * 64
BATCH_SIZE = 1000
MAX_EXPORT_ROWS = 10_000
_SEPARATOR = "\x1f"  # cannot appear in validated actors or action names


@dataclass(frozen=True, slots=True)
class VerificationResult:
    ok: bool
    checked: int
    legacy_rows: int
    first_bad_id: int | None
    reason: str | None


def canonical_detail(detail: dict[str, Any]) -> str:
    """Serialise details identically on write and on verification."""
    return json.dumps(
        detail, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
    )


def compute_row_hash(
    prev_hash: str,
    actor: str,
    action: str,
    detail_json: str,
    occurred_at: datetime,
) -> str:
    material = _SEPARATOR.join(
        (
            prev_hash,
            actor,
            action,
            detail_json,
            occurred_at.strftime("%Y-%m-%d %H:%M:%S.%f"),
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def record(
    cursor: MySQLCursorAbstract, actor: str, action: str, detail: dict[str, Any]
) -> None:
    """Append a chained audit row. Never pass secrets or full URLs in ``detail``.

    The chain head row is locked first, which makes concurrent writers take turns.
    """
    detail_json = canonical_detail(detail)
    cursor.execute("SELECT last_hash FROM audit_chain_head WHERE id = 1 FOR UPDATE")
    head = cursor.fetchone()
    if head is None:
        raise RuntimeError(
            "audit_chain_head is missing; run `moneytrack admin migrate`"
        )
    prev_hash = str(head["last_hash"])
    occurred_at = datetime.now(UTC).replace(tzinfo=None)  # session time zone is UTC
    row_hash = compute_row_hash(prev_hash, actor, action, detail_json, occurred_at)
    cursor.execute(
        "INSERT INTO audit_log "
        "(actor, action, detail, occurred_at, prev_hash, row_hash) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (actor, action, detail_json, occurred_at, prev_hash, row_hash),
    )
    cursor.execute(
        "UPDATE audit_chain_head SET last_hash = %s, last_id = %s WHERE id = 1",
        (row_hash, int(cursor.lastrowid)),
    )


def _as_json_text(value: Any) -> str:
    """Normalise the JSON column value returned by the driver."""
    if isinstance(value, bytes | str):
        value = json.loads(value)
    return canonical_detail(value)


def _chained_rows(
    cursor: MySQLCursorAbstract, after_id: int = 0, limit: int | None = None
) -> Iterator[dict[str, Any]]:
    """Yield chained rows in id order using keyset pagination."""
    last_id = after_id
    remaining = limit
    while remaining is None or remaining > 0:
        size = BATCH_SIZE if remaining is None else min(BATCH_SIZE, remaining)
        cursor.execute(
            "SELECT id, actor, action, detail, occurred_at, prev_hash, row_hash "
            "FROM audit_log WHERE row_hash IS NOT NULL AND id > %s "
            "ORDER BY id LIMIT %s",
            (last_id, size),
        )
        rows = cursor.fetchall()
        if not rows:
            return
        yield from rows
        last_id = int(rows[-1]["id"])
        if remaining is not None:
            remaining -= len(rows)


def verify_chain(cursor: MySQLCursorAbstract) -> VerificationResult:
    """Walk the whole chain and report the first problem found."""
    cursor.execute("SELECT COUNT(*) AS total FROM audit_log WHERE row_hash IS NULL")
    legacy = int(cursor.fetchone()["total"])
    cursor.execute("SELECT last_hash, last_id FROM audit_chain_head WHERE id = 1")
    head = cursor.fetchone()
    if head is None:
        return VerificationResult(False, 0, legacy, None, "Chain head row is missing")

    expected_prev = GENESIS_HASH
    checked = 0
    last_id = 0
    for row in _chained_rows(cursor):
        row_id = int(row["id"])
        if row["prev_hash"] != expected_prev:
            return VerificationResult(
                False,
                checked,
                legacy,
                row_id,
                "Previous hash does not match: a row was removed, inserted or reordered",
            )
        expected_hash = compute_row_hash(
            expected_prev,
            str(row["actor"]),
            str(row["action"]),
            _as_json_text(row["detail"]),
            row["occurred_at"],
        )
        if row["row_hash"] != expected_hash:
            return VerificationResult(
                False, checked, legacy, row_id, "Row contents do not match their hash"
            )
        expected_prev = str(row["row_hash"])
        last_id = row_id
        checked += 1

    if head["last_hash"] != expected_prev or int(head["last_id"]) != last_id:
        return VerificationResult(
            False,
            checked,
            legacy,
            last_id or None,
            "Chain head does not match the newest row: newest rows were removed "
            "or the head was altered",
        )
    return VerificationResult(True, checked, legacy, None, None)


def verify(principal: Principal) -> VerificationResult:
    require(principal, Role.ADMIN)
    with get_cursor() as cursor:
        return verify_chain(cursor)


def export_rows(
    principal: Principal, after_id: int = 0, limit: int = 1000
) -> list[dict[str, Any]]:
    """Return chained rows after ``after_id`` for shipping to a write-once store."""
    require(principal, Role.ADMIN)
    if after_id < 0 or not 1 <= limit <= MAX_EXPORT_ROWS:
        raise ValidationError(
            f"after-id must be 0 or more and limit must be 1 to {MAX_EXPORT_ROWS}"
        )
    with get_cursor() as cursor:
        rows = list(_chained_rows(cursor, after_id, limit))
    for row in rows:
        row["detail"] = json.loads(_as_json_text(row["detail"]))
    return rows
