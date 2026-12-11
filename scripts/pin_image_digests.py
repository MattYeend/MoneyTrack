#!/usr/bin/env python3
"""Pin base images by digest, or check that they are pinned.

    python scripts/pin_image_digests.py          resolve and write digests (needs Docker buildx)
    python scripts/pin_image_digests.py --check  exit 1 if any third-party image is unpinned

Handles ``FROM`` lines in both Dockerfiles and ``image:`` lines in docker-compose.yml.
The project's own images (``moneytrack:...``) and ``scratch`` are left alone. Running it
again moves each image to the digest currently behind its tag.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Only spaces and tabs are matched, so a match can never swallow a following line.
DOCKERFILE_PATTERN = re.compile(
    r"^(?P<lead>FROM[ \t]+)(?P<ref>[^\s@]+)(?P<digest>@sha256:[0-9a-f]{64})?"
    r"(?P<tail>(?:[ \t]+AS[ \t]+[\w.-]+)?)[ \t]*$",
    re.MULTILINE,
)
COMPOSE_PATTERN = re.compile(
    r"^(?P<lead>[ \t]+image:[ \t]+)(?P<ref>[^\s@]+)(?P<digest>@sha256:[0-9a-f]{64})?"
    r"(?P<tail>)[ \t]*$",
    re.MULTILINE,
)
FILES = {
    ROOT / "Dockerfile": DOCKERFILE_PATTERN,
    ROOT / "docker" / "mysql" / "Dockerfile": DOCKERFILE_PATTERN,
    ROOT / "docker-compose.yml": COMPOSE_PATTERN,
}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
OWN_IMAGE_PREFIX = "moneytrack:"


def _is_third_party(ref: str) -> bool:
    return ref != "scratch" and not ref.startswith(OWN_IMAGE_PREFIX)


def find_unpinned(text: str, pattern: re.Pattern[str]) -> list[str]:
    return [
        m["ref"]
        for m in pattern.finditer(text)
        if _is_third_party(m["ref"]) and not m["digest"]
    ]


def pin_text(text: str, pattern: re.Pattern[str], resolve: Callable[[str], str]) -> str:
    """Return ``text`` with every third-party image pinned to ``resolve(ref)``."""

    def replace(match: re.Match[str]) -> str:
        ref = match["ref"]
        if not _is_third_party(ref):
            return match.group(0)
        digest = resolve(ref)
        if not DIGEST.fullmatch(digest):
            raise ValueError(f"Unexpected digest for {ref}: {digest!r}")
        return f"{match['lead']}{ref}@{digest}{match['tail']}"

    return pattern.sub(replace, text)


def resolve_with_docker(ref: str) -> str:
    docker = shutil.which("docker")
    if docker is None:
        raise SystemExit("Docker is required to resolve digests but was not found")
    result = subprocess.run(  # noqa: S603
        [
            docker,
            "buildx",
            "imagetools",
            "inspect",
            ref,
            "--format",
            "{{.Manifest.Digest}}",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout.strip()


def main(argv: list[str]) -> int:
    check = "--check" in argv
    status = 0
    for path, pattern in FILES.items():
        name = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        if check:
            for ref in find_unpinned(text, pattern):
                print(f"{name}: {ref} is not pinned by digest", file=sys.stderr)
                status = 1
        else:
            path.write_text(
                pin_text(text, pattern, resolve_with_docker), encoding="utf-8"
            )
            print(f"Pinned images in {name}")
    if check and status == 0:
        print("All third-party images are pinned by digest")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
