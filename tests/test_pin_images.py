"""Tests for the image pinning script (no Docker needed)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pin_image_digests.py"
spec = importlib.util.spec_from_file_location("pin_image_digests", SCRIPT)
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DOCKERFILE = pin.FILES[pin.ROOT / "Dockerfile"]
COMPOSE = pin.FILES[pin.ROOT / "docker-compose.yml"]

DOCKER_TEXT = (
    "FROM python:3.12-slim AS build\n"
    "RUN true\n"
    f"FROM python:3.12-slim@{DIGEST_B}\n"
    "FROM scratch\n"
)
COMPOSE_TEXT = (
    "services:\n"
    "  db:\n"
    "    image: mysql:8.4\n"
    "  local-db:\n"
    "    image: moneytrack:mysql-8.4\n"
    "  app:\n"
    "    image: moneytrack:0.1.0\n"
)

# Matches "FROM [--flag=value] <repository>:<tag>" and captures the image
# reference without any existing digest. Formatted with the repository name.
FROM_PATTERN = r"^FROM\s+(?:--\S+\s+)?({repository}:[^\s@]+)"


def test_unpinned_images_are_found_but_own_image_and_scratch_are_ignored():
    assert pin.find_unpinned(DOCKER_TEXT, DOCKERFILE) == ["python:3.12-slim"]
    assert pin.find_unpinned(COMPOSE_TEXT, COMPOSE) == ["mysql:8.4"]


def test_an_image_whose_name_only_starts_with_scratch_is_still_checked():
    assert pin.find_unpinned("FROM scratchpad:1\n", DOCKERFILE) == ["scratchpad:1"]


def test_pinning_adds_digests_and_keeps_everything_else():
    pinned = pin.pin_text(DOCKER_TEXT, DOCKERFILE, lambda ref: DIGEST_A)
    assert f"FROM python:3.12-slim@{DIGEST_A} AS build" in pinned
    assert "RUN true" in pinned and "FROM scratch" in pinned
    assert pin.find_unpinned(pinned, DOCKERFILE) == []


def test_pinning_keeps_blank_lines_and_the_final_newline():
    pinned = pin.pin_text(
        "FROM mysql:8.4\n\nRUN true\n", DOCKERFILE, lambda ref: DIGEST_A
    )
    assert pinned == f"FROM mysql:8.4@{DIGEST_A}\n\nRUN true\n"
    assert pin.pin_text("FROM mysql:8.4\n", DOCKERFILE, lambda ref: DIGEST_A) == (
        f"FROM mysql:8.4@{DIGEST_A}\n"
    )


def test_pinning_moves_an_existing_digest_to_the_new_one():
    pinned = pin.pin_text(DOCKER_TEXT, DOCKERFILE, lambda ref: DIGEST_A)
    assert DIGEST_B not in pinned


def test_compose_pins_third_party_only():
    pinned = pin.pin_text(COMPOSE_TEXT, COMPOSE, lambda ref: DIGEST_A)
    assert f"image: mysql:8.4@{DIGEST_A}" in pinned
    assert "image: moneytrack:mysql-8.4\n" in pinned
    assert "image: moneytrack:0.1.0\n" in pinned


def test_pinning_is_repeatable():
    once = pin.pin_text(DOCKER_TEXT, DOCKERFILE, lambda ref: DIGEST_A)
    assert pin.pin_text(once, DOCKERFILE, lambda ref: DIGEST_A) == once


@pytest.mark.parametrize("bad", ["", "latest", "sha256:abc", "sha256:" + "G" * 64])
def test_a_malformed_digest_from_the_resolver_is_refused(bad):
    with pytest.raises(ValueError, match="Unexpected digest"):
        pin.pin_text(DOCKER_TEXT, DOCKERFILE, lambda ref: bad)


@pytest.mark.parametrize(
    ("relative_path", "repository"),
    [
        ("Dockerfile", "python"),
        ("docker/mysql/Dockerfile", "mysql"),
    ],
)
def test_repository_dockerfiles_are_covered_by_the_script(relative_path, repository):
    """Every real Dockerfile must be registered and its base image understood.

    The tag is read from the Dockerfile itself so that routine base image
    bumps (for example from Dependabot) do not require a test edit.
    """
    path = pin.ROOT / relative_path
    assert path in pin.FILES

    text = path.read_text(encoding="utf-8")
    match = re.search(
        FROM_PATTERN.format(repository=re.escape(repository)),
        text,
        re.MULTILINE | re.IGNORECASE,
    )
    assert match is not None, f"No {repository} base image found in {path}"
    image = match.group(1)

    pinned = pin.pin_text(text, pin.FILES[path], lambda ref: DIGEST_A)
    assert f"{image}@{DIGEST_A}" in pinned


def test_repository_compose_file_has_no_unpinned_third_party_images():
    compose = (pin.ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert pin.find_unpinned(compose, COMPOSE) == []
