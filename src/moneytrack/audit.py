"""Application-level audit trail written in the same transaction as the change."""

from __future__ import annotations

import json
from typing import Any

from mysql.connector.abstracts import MySQLCursorAbstract


def record(
    cursor: MySQLCursorAbstract, actor: str, action: str, detail: dict[str, Any]
) -> None:
    """Append an audit row. Never pass secrets or full URLs in ``detail``."""
    cursor.execute(
        "INSERT INTO audit_log (actor, action, detail) VALUES (%s, %s, %s)",
        (actor, action, json.dumps(detail, sort_keys=True, default=str)),
    )
