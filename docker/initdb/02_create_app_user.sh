#!/bin/bash
# Creates the least-privilege application database user.
#
# This script runs during MySQL initialisation. Database migrations
# are applied separately by the moneytrack admin migrate command.

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -euo pipefail
fi

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD must be set}"
: "${MONEYTRACK_DB_PASSWORD:?MONEYTRACK_DB_PASSWORD must be set}"

# Generate the password with: openssl rand -hex 24.
if [[ ! "${MONEYTRACK_DB_PASSWORD}" =~ ^[A-Za-z0-9]+$ ]]; then
    echo "MONEYTRACK_DB_PASSWORD must be letters and digits only" >&2
    exit 1
fi

# MYSQL_PWD keeps the root password off the command line.
mysql_root() {
    MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" mysql --user=root "$@"
}

mysql_root <<SQL
CREATE USER IF NOT EXISTS 'moneytrack_app'@'%'
    IDENTIFIED WITH caching_sha2_password
    BY '${MONEYTRACK_DB_PASSWORD}' REQUIRE SSL;

ALTER USER 'moneytrack_app'@'%'
    IDENTIFIED WITH caching_sha2_password
    BY '${MONEYTRACK_DB_PASSWORD}' REQUIRE SSL;
SQL
