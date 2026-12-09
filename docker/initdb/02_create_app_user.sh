#!/bin/bash
# Runs once, on first start of an empty MySQL data volume.
# Creates the least-privilege application user. The grants file is shared with
# the non-Docker setup, so 'localhost' is rewritten to '%' for container networking.
# Access is limited by the internal Docker network, TLS is required, and no port
# is published to the host.
set -euo pipefail

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD must be set}"
: "${MONEYTRACK_DB_PASSWORD:?MONEYTRACK_DB_PASSWORD must be set}"

# Generate the password with: openssl rand -hex 24 (hex avoids quoting problems).
if [[ ! "${MONEYTRACK_DB_PASSWORD}" =~ ^[A-Za-z0-9]+$ ]]; then
    echo "MONEYTRACK_DB_PASSWORD must be letters and digits only" >&2
    exit 1
fi

mysql --user=root --password="${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'moneytrack_app'@'%'
    IDENTIFIED BY '${MONEYTRACK_DB_PASSWORD}' REQUIRE SSL;
SQL

sed "s/'localhost'/'%'/g" /sql/002_app_grants.sql \
    | mysql --user=root --password="${MYSQL_ROOT_PASSWORD}"