#!/usr/bin/env bash
set -euo pipefail

NAME="moneytrack-test-db"

# Always start from a clean container, so the password cannot be stale.
docker rm -f "$NAME" >/dev/null 2>&1 || true

# Reuse the existing run command from your current setup here, passing
# MYSQL_ROOT_PASSWORD from the exported variable.
: "${MONEYTRACK_TEST_DB_ROOT_PASSWORD:?Export the disposable root password first}"

# <your existing docker run ... command>

until docker exec "$NAME" mysqladmin ping -h 127.0.0.1 --silent; do
    sleep 2
done