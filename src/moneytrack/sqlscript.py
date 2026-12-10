"""Split SQL scripts that use the mysql client DELIMITER directive.

The MySQL connector executes one statement at a time and does not understand
``DELIMITER``, which trigger definitions need. Limitations: a line that is only a
``--`` comment is skipped, trailing comments are not parsed, and a string literal
must not end a line with the active delimiter.
"""

from __future__ import annotations


def split_statements(script: str) -> list[str]:
    """Return the individual statements of ``script`` without delimiters."""
    delimiter = ";"
    statements: list[str] = []
    buffer: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        if not buffer:
            if not stripped:
                continue
            if stripped.upper().startswith("DELIMITER "):
                delimiter = stripped.split(None, 1)[1].strip()
                continue
        buffer.append(line)
        if stripped.endswith(delimiter):
            text = "\n".join(buffer).rstrip()
            statements.append(text[: -len(delimiter)].rstrip())
            buffer = []
    if buffer:
        raise ValueError("Script ends in the middle of a statement")
    return statements
