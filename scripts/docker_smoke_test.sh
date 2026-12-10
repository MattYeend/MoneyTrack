#!/usr/bin/env bash
# End-to-end smoke test for the Docker Compose stack.
# Needs Docker with the Compose plugin. Run it in a clean checkout (it creates and
# deletes a throwaway .env and removes its containers and volumes afterwards).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ -e .env ]]; then
    echo "Refusing to run: .env already exists. Use a clean checkout." >&2
    exit 2
fi

export COMPOSE_PROJECT_NAME="moneytrack-smoke-$$"

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "ok: $*"; }

cleanup() {
    status=$?

    if [[ "${status}" -ne 0 ]]; then
        echo "Docker Compose status:" >&2
        docker compose ps >&2 || true

        echo "Docker Compose logs:" >&2
        docker compose logs --no-color db >&2 || true

        echo "MySQL container inspection:" >&2
        docker inspect "$(docker compose ps -aq db)" \
            --format '{{json .State.Health}}' >&2 || true
    fi

    docker compose --profile tools down \
        --volumes --remove-orphans >/dev/null 2>&1 || true

    rm -f .env
}
trap cleanup EXIT

# Run SQL as the MySQL administrator inside the db container (SQL comes from stdin).
db_sql() {
    docker compose exec -T db sh -c \
        'mysql --user=root --password="$MYSQL_ROOT_PASSWORD" --batch --skip-column-names' \
        2>/dev/null <<<"$1"
}

umask 077
{
    echo "MYSQL_ROOT_PASSWORD=$(openssl rand -hex 24)"
    echo "MONEYTRACK_DB_PASSWORD=$(openssl rand -hex 24)"
    echo "MONEYTRACK_USER=smoke"
    echo "MONEYTRACK_PASSWORD=$(openssl rand -hex 24)"
} > .env

set -a
# shellcheck disable=SC1091
source .env
set +a

docker compose --profile tools build db app migrate

docker compose up -d --wait db
pass "database is healthy"

docker compose run --rm migrate >/dev/null
pass "migrations and grants applied by the administrative user"

docker compose run --rm \
    -e BOOTSTRAP_PASSWORD="${MONEYTRACK_PASSWORD}" \
    --entrypoint moneytrack migrate admin bootstrap smoke \
    --password-env BOOTSTRAP_PASSWORD >/dev/null
pass "first admin created with the administrative user"

docker compose run --rm app finance add-account Smoke >/dev/null
pass "application can write through the least-privilege user"

docker compose run --rm app audit verify >/dev/null
pass "audit chain verifies"

docker compose exec -T db \
    bash /docker-entrypoint-initdb.d/02_create_app_user.sh \
    >/dev/null 2>&1 || fail "database setup script cannot be run a second time"
pass "database setup script is safe to re-run"

create_user="$(db_sql "SHOW CREATE USER 'moneytrack_app'@'%'")"
grep -q "REQUIRE SSL" <<<"${create_user}" || fail "application user does not require TLS"
pass "application user requires TLS"

grants="$(db_sql "SHOW GRANTS FOR 'moneytrack_app'@'%'")"
grep -q "ALL PRIVILEGES" <<<"${grants}" && fail "application user has ALL PRIVILEGES"
grep -Eq "\b(CREATE|DROP|ALTER|GRANT OPTION)\b" <<<"${grants}" \
    && fail "application user has schema or grant privileges"
grep "audit_log" <<<"${grants}" | grep -Eq "UPDATE|DELETE" \
    && fail "application user can modify audit_log"
pass "grants are least privilege and audit_log is not modifiable"

uid="$(docker compose run --rm --no-deps --entrypoint id app -u)"
[[ "${uid}" == "10001" ]] || fail "app runs as UID ${uid}, expected 10001"
pass "app runs as a non-root user"

writable="$(docker compose run --rm --no-deps --entrypoint sh app \
    -c 'touch /probe 2>/dev/null && echo writable || echo readonly')"
[[ "${writable}" == "readonly" ]] || fail "app root filesystem is writable"
pass "app root filesystem is read-only"

caps="$(docker compose run --rm --no-deps --entrypoint sh app \
    -c "awk '/^CapEff/ {print \$2}' /proc/self/status")"
[[ "${caps}" == "0000000000000000" ]] || fail "app has capabilities: ${caps}"
pass "app has no Linux capabilities"

ports="$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$(docker compose ps -q db)")"
grep -q "HostPort" <<<"${ports}" && fail "db publishes a port: ${ports}"
pass "db publishes no ports"

internal="$(docker network inspect "${COMPOSE_PROJECT_NAME}_backend" --format '{{.Internal}}')"
[[ "${internal}" == "true" ]] || fail "backend network is not internal"
pass "backend network is internal"

set +e
docker compose run --rm --no-deps \
    -e DB_PASSWORD=wrong-password app \
    finance transactions >/dev/null 2>&1
status=$?
set -e
[[ "${status}" -eq 3 ]] || fail "a wrong database password should exit with code 3, got ${status}"
pass "a wrong database password is refused"

set +e
docker compose run --rm --no-deps \
    -e MONEYTRACK_PASSWORD=wrong-password-here app \
    finance transactions >/dev/null 2>&1
status=$?
set -e
[[ "${status}" -eq 6 ]] || fail "a wrong user password should exit with code 6, got ${status}"
pass "a wrong user password is refused"

echo "All smoke checks passed."