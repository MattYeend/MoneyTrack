"""Safe CSV export: exact decimal amounts, formula neutralising and private files."""

from __future__ import annotations

import csv
import os
import stat
from collections.abc import Iterable, Sequence
from pathlib import Path

from moneytrack.errors import ValidationError

MAX_EXPORT_ROWS = 50_000
DEFAULT_EXPORT_ROWS = 10_000
FILE_MODE = 0o600
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")


def neutralise(value: object) -> str:
    """Make a text cell safe to open in a spreadsheet.

    A cell that starts with ``=``, ``+``, ``-``, ``@``, a tab or a line break (after
    any leading spaces) could run as a formula, so it is prefixed with a single quote.
    Use this for text columns only. Money columns are numbers we generate ourselves.
    """
    text = "" if value is None else str(value)
    if text.lstrip(" ").startswith(_FORMULA_STARTS):
        return "'" + text
    return text


def pence_to_decimal(pence: int) -> str:
    """Format integer pence as an exact decimal string such as -23.45."""
    sign = "-" if pence < 0 else ""
    pounds, remainder = divmod(abs(pence), 100)
    return f"{sign}{pounds}.{remainder:02d}"


def check_paging(limit: int, offset: int) -> tuple[int, int]:
    if not 1 <= limit <= MAX_EXPORT_ROWS or offset < 0:
        raise ValidationError(
            f"Limit must be 1 to {MAX_EXPORT_ROWS}; offset must be 0 or more"
        )
    return limit, offset


def _open_private(path: Path, force: bool) -> int:
    """Open ``path`` for writing with mode 0600, never following a symbolic link."""
    parent = path.parent
    if not parent.is_dir():
        raise ValidationError("The output folder does not exist")
    if path.is_symlink() or path.is_dir():
        raise ValidationError(
            "The output path must be a regular file, not a link or folder"
        )
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_TRUNC if force else os.O_EXCL
    try:
        fd = os.open(path, flags, FILE_MODE)
    except FileExistsError as exc:
        raise ValidationError(
            f"{path.name} already exists; use --force to replace it"
        ) from exc
    except OSError as exc:
        raise ValidationError("Could not create the output file") from exc
    mode = stat.S_IMODE(os.fstat(fd).st_mode)
    if mode != FILE_MODE:
        os.fchmod(fd, FILE_MODE)  # a replaced file keeps its old mode otherwise
    return fd


def write_csv(
    path: Path,
    header: Sequence[str],
    rows: Iterable[Sequence[str]],
    *,
    force: bool = False,
) -> int:
    """Write ``rows`` to ``path`` and return how many were written."""
    fd = _open_private(path, force)
    count = 0
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count
