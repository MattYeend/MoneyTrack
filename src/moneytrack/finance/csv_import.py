"""Bank statement CSV parsing with strict limits."""

from __future__ import annotations

import csv
import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from moneytrack.errors import ValidationError
from moneytrack.money import parse_pence
from moneytrack.validation import parse_date

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50_000
MAX_DESCRIPTION = 255
REQUIRED_COLUMNS = frozenset({"date", "description", "amount"})


@dataclass(frozen=True, slots=True)
class ParsedRow:
    booked_on: date
    description: str
    amount_pence: int
    seq: int  # nth occurrence of an identical row within the file


def dedupe_hash(account_id: int, row: ParsedRow) -> str:
    """Stable hash so re-importing the same statement is idempotent."""
    key = (
        f"{account_id}|{row.booked_on.isoformat()}|{row.description}"
        f"|{row.amount_pence}|{row.seq}"
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def parse_rows(lines: Iterable[str], date_format: str) -> list[ParsedRow]:
    reader = csv.DictReader(lines)
    if reader.fieldnames is None:
        raise ValidationError("Statement is empty")
    columns = {name.strip().lower(): name for name in reader.fieldnames if name}
    missing = REQUIRED_COLUMNS - columns.keys()
    if missing:
        raise ValidationError("Missing columns: " + ", ".join(sorted(missing)))

    seen: Counter[tuple[date, str, int]] = Counter()
    rows: list[ParsedRow] = []
    for line_no, record in enumerate(reader, start=2):
        if len(rows) >= MAX_ROWS:
            raise ValidationError(f"Statement exceeds {MAX_ROWS} rows")
        try:
            booked_on = parse_date(record[columns["date"]] or "", date_format)
            description = " ".join((record[columns["description"]] or "").split())
            amount = parse_pence(record[columns["amount"]] or "")
        except (ValidationError, ValueError) as exc:
            raise ValidationError(f"Line {line_no}: {exc}") from exc
        if not description or len(description) > MAX_DESCRIPTION or amount == 0:
            raise ValidationError(
                f"Line {line_no}: description must be 1 to {MAX_DESCRIPTION} "
                "characters and the amount must not be zero"
            )
        key = (booked_on, description, amount)
        seen[key] += 1
        rows.append(ParsedRow(booked_on, description, amount, seen[key]))
    return rows


def read_statement(path: Path, date_format: str) -> list[ParsedRow]:
    """Read a statement file, enforcing size limits."""
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_file() or resolved.stat().st_size > MAX_FILE_BYTES:
            raise ValidationError("Statement must be a regular file under 5 MB")
        with resolved.open("r", encoding="utf-8-sig", newline="") as handle:
            return parse_rows(handle, date_format)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise ValidationError("Could not read the statement file") from exc
