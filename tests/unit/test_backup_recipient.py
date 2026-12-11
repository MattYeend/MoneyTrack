"""Unit tests for age recipient validation."""

from __future__ import annotations

import pytest

from moneytrack.backup import validate_recipient
from moneytrack.errors import BackupError

CLASSIC = "age1" + "q" * 58
POST_QUANTUM = "age1pq1" + "q" * 1950


@pytest.mark.parametrize(
    "value",
    [CLASSIC, POST_QUANTUM, f"  {CLASSIC}\n", f"\t{POST_QUANTUM} "],
    ids=["classic", "post-quantum", "classic-padded", "post-quantum-padded"],
)
def test_valid_recipients_are_accepted_and_trimmed(value: str) -> None:
    assert validate_recipient(value) == value.strip()


@pytest.mark.parametrize(
    "value",
    [
        "",
        "age1",
        "-" + CLASSIC,
        "--help",
        CLASSIC + "\n--help",
        CLASSIC + " --armor",
        CLASSIC[:-1],
        CLASSIC + "q",
        "AGE1" + "q" * 58,
        "age1" + "Q" * 58,
        "age1pq1" + "q" * 10,
        "age1pq1" + "q" * 5000,
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA",
        "age1" + "q" * 29 + ";" + "q" * 28,
    ],
    ids=[
        "empty",
        "prefix-only",
        "leading-dash",
        "option-only",
        "embedded-newline",
        "embedded-space",
        "too-short",
        "too-long",
        "upper-case-prefix",
        "upper-case-body",
        "post-quantum-too-short",
        "post-quantum-oversized",
        "ssh-key",
        "shell-metacharacter",
    ],
)
def test_invalid_recipients_are_refused(value: str) -> None:
    with pytest.raises(BackupError, match="age public key"):
        validate_recipient(value)
