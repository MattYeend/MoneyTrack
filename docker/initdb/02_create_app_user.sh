#!/bin/bash
# Runs on first start of an empty MySQL data volume, after 01_schema.sql.
# Applies the SQL migrations, then creates the least-privilege application user.
# It is safe to run again, which is how an existing volume is upgraded:
#   docker compose exec db bash /docker-entrypoint-initdb.d/02_create_app_user.sh
#
# The grants file is shared with the non-Docker setup, so 'localhost' is rewritten
# to '%' for container networking. Access is limited by the internal Docker
# network, TLS is required, and no port is published to the host.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -euo pipefail
fi

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD must be set}"
: "${MONEYTRACK_DB_PASSWORD:?MONEYTRACK_DB_PASSWORD must be set}"

# Generate the password with: openssl rand -hex 24 (hex avoids quoting problems).
if [[ ! "${MONEYTRACK_DB_PASSWORD}" =~ ^[A-Za-z0-9]+$ ]]; then
    echo "MONEYTRACK_DB_PASSWORD must be letters and digits only" >&2
    exit 1
fi

# MYSQL_PWD keeps the root password off the command line and out of process lists.
mysql_root() {
    MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" mysql --user=root "$@"
}

# Same tracking table as `moneytrack admin migrate`, so neither repeats the other.
mysql_root moneytrack <<'SQL'
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename   VARCHAR(255) NOT NULL,
    applied_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (filename)
) ENGINE = InnoDB;
SQL

for migration in /sql/migrations/*.sql; do
    name="$(basename "${migration}")"

    # The name is placed in SQL below, so only allow safe characters.
    if [[ ! "${name}" =~ ^[A-Za-z0-9_]+\.sql$ ]]; then
        echo "Unexpected migration filename: ${name}" >&2
        exit 1
    fi

    applied="$(mysql_root --batch --skip-column-names moneytrack \
        --execute="SELECT COUNT(*) FROM schema_migrations WHERE filename = '${name}'")"

    if [[ "${applied}" == "0" ]]; then
        echo "Applying migration ${name}"
        mysql_root moneytrack < "${migration}"
        mysql_root moneytrack \
            --execute="INSERT INTO schema_migrations (filename) VALUES ('${name}')"
    fi
done

mysql_root <<SQL
CREATE USER IF NOT EXISTS 'moneytrack_app'@'%'
    IDENTIFIED BY '${MONEYTRACK_DB_PASSWORD}' REQUIRE SSL;
SQL

# Grants run last because they name tables that the migrations create.
sed "s/'localhost'/'%'/g" /sql/002_app_grants.sql | mysql_root