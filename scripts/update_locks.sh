#!/usr/bin/env bash
# Regenerate the hash-locked requirement files from pyproject.toml.
#   scripts/update_locks.sh            keep current pins, add or remove what changed
#   scripts/update_locks.sh --upgrade  move every dependency to its newest allowed version
# Run it with the same Python version as the Docker image (3.12), review the diff,
# then run the tests and `pip-audit`.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

extra_args=("$@")

pip-compile --quiet --no-header --strip-extras --allow-unsafe --generate-hashes ${extra_args[@]+"${extra_args[@]}"} \
    --output-file requirements.lock pyproject.toml
pip-compile --quiet --no-header --strip-extras --allow-unsafe --generate-hashes ${extra_args[@]+"${extra_args[@]}"} \
    --extra dev --output-file requirements-dev.lock pyproject.toml

echo "Updated requirements.lock and requirements-dev.lock"