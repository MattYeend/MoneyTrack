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

created_certs=0
wrong_ca_dir=""

cleanup() {
    docker compose --profile tools --profile api down --volumes --remove-orphans \
        >/dev/null 2>&1 || true
    rm -f .env
    [[ "${created_certs}" -eq 1 ]] && rm -rf certs
    [[ -n "${wrong_ca_dir}" ]] && rm -rf "${wrong_ca_dir}"
    return 0
}
trap cleanup EXIT

# Run SQL as the MySQL administrator inside the db container.
db_sql() {
    docker compose exec -T db sh -c \
        'mysql --user=root --password="$MYSQL_ROOT_PASSWORD" --batch --skip-column-names' \
        2>/dev/null <<<"$1"
}

if [[ ! -e certs ]]; then
    ./scripts/generate_certs.sh certs >/dev/null
    created_certs=1
fi

umask 077
{
    echo "MYSQL_ROOT_PASSWORD=$(openssl rand -hex 24)"
    echo "MONEYTRACK_DB_PASSWORD=$(openssl rand -hex 24)"
    echo "MONEYTRACK_USER=smoke"
    echo "MONEYTRACK_PASSWORD=$(openssl rand -hex 24)"
    echo "API_TOKEN_SECRET=$(openssl rand -hex 32)"
} > .env

set -a
# shellcheck disable=SC1091
source .env
set +a

# Compose reuses an existing moneytrack image, so rebuild it from the current source.
docker compose --profile tools build app
pass "application image built from the current source"

docker compose up -d --wait db
pass "database is healthy"

docker compose run --rm migrate >/dev/null
pass "migrations and grants applied by the administrative user"

docker compose run --rm -e BOOTSTRAP_PASSWORD="${MONEYTRACK_PASSWORD}" \
    --entrypoint moneytrack migrate admin bootstrap smoke \
    --password-env BOOTSTRAP_PASSWORD >/dev/null
pass "first admin created with the administrative user"

docker compose run --rm app finance add-account Smoke >/dev/null
pass "application can write through the least-privilege user"

create_user="$(db_sql "SHOW CREATE USER 'moneytrack_app'@'%'")"
grep -q "REQUIRE SSL" <<<"${create_user}" \
    || fail "application user does not require TLS"
pass "application user requires TLS"

grants="$(db_sql "SHOW GRANTS FOR 'moneytrack_app'@'%'")"
grep -q "ALL PRIVILEGES" <<<"${grants}" \
    && fail "application user has ALL PRIVILEGES"
grep -Eq "\b(CREATE|DROP|ALTER|GRANT OPTION)\b" <<<"${grants}" \
    && fail "application user has schema or grant privileges"
grep "audit_log" <<<"${grants}" | grep -Eq "UPDATE|DELETE" \
    && fail "application user can modify audit_log"
pass "grants are least privilege and audit_log is not modifiable"

uid="$(docker compose run --rm --no-deps --entrypoint id app -u)"
[[ "${uid}" == "10001" ]] \
    || fail "app runs as UID ${uid}, expected 10001"
pass "app runs as a non-root user"

writable="$(docker compose run --rm --no-deps --entrypoint sh app \
    -c 'touch /probe 2>/dev/null && echo writable || echo readonly')"
[[ "${writable}" == "readonly" ]] \
    || fail "app root filesystem is writable"
pass "app root filesystem is read-only"

caps="$(docker compose run --rm --no-deps --entrypoint sh app \
    -c "awk '/^CapEff/ {print \$2}' /proc/self/status")"
[[ "${caps}" == "0000000000000000" ]] \
    || fail "app has capabilities: ${caps}"
pass "app has no Linux capabilities"

db_container="$(docker compose ps -q db)"
[[ -n "${db_container}" ]] || fail "database container was not found"

ports="$(docker inspect \
    --format '{{json .NetworkSettings.Ports}}' "${db_container}")"
if grep -q '"HostPort"' <<<"${ports}"; then
    fail "db publishes a port: ${ports}"
fi
pass "db publishes no ports"

backend_network="$(
    docker inspect "${db_container}" \
        --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name}}{{end}}' \
        | grep -E '_backend$' || true
)"

[[ -n "${backend_network}" ]] \
    || fail "could not find backend network attached to database"

[[ "$(wc -l <<<"${backend_network}" | tr -d ' ')" == "1" ]] \
    || fail "expected exactly one backend network, found: ${backend_network}"

internal="$(docker network inspect "${backend_network}" \
    --format '{{.Internal}}')"

[[ "${internal}" == "true" ]] \
    || fail "backend network ${backend_network} is not internal"

pass "backend network is internal"

set +e
docker compose run --rm --no-deps \
    -e DB_PASSWORD=wrong-password app \
    finance transactions >/dev/null 2>&1
status=$?
set -e

[[ "${status}" -eq 3 ]] \
    || fail "a wrong password should exit with code 3, got ${status}"
pass "a wrong database password is refused"

[[ "$(db_sql "SELECT @@require_secure_transport")" == "1" ]] \
    || fail "the database does not require TLS for every connection"
pass "the database requires TLS for every connection"

wrong_ca_dir="$(mktemp -d)"
./scripts/generate_certs.sh "${wrong_ca_dir}" >/dev/null

set +e
docker compose run --rm --no-deps -e DB_SSL_CA=/tmp/wrong-ca.pem \
    -v "${wrong_ca_dir}/ca.pem:/tmp/wrong-ca.pem:ro" \
    app finance transactions >/dev/null 2>&1
status=$?
set -e

[[ "${status}" -eq 3 ]] \
    || fail "a connection verified against the wrong CA should exit 3, got ${status}"
pass "a server certificate from a different CA is refused"

set +e
docker compose run --rm --no-deps \
    -e MONEYTRACK_PASSWORD=wrong-password-here \
    app finance transactions >/dev/null 2>&1
status=$?
set -e

[[ "${status}" -eq 6 ]] \
    || fail "a wrong user password should exit with code 6, got ${status}"
pass "a wrong user password is refused"

docker compose --profile api up -d --wait api
pass "the API container is healthy"

api_ports="$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$(docker compose ps -q api)")"
grep -q "HostPort" <<<"${api_ports}" && fail "the API publishes a port: ${api_ports}"
pass "the API publishes no ports"

api_headers="$(docker compose exec -T api python -c "
import urllib.request
r = urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)
print(r.status, r.headers.get('x-content-type-options'), r.headers.get('server'))")"
[[ "${api_headers}" == "200 nosniff None" ]] || fail "unexpected API headers: ${api_headers}"
pass "the API sends security headers and hides its server banner"

api_docs="$(docker compose exec -T api python -c "
import urllib.request, urllib.error
try:
    urllib.request.urlopen('http://127.0.0.1:8000/openapi.json', timeout=3)
    print('open')
except urllib.error.HTTPError as e:
    print(e.code)")"
[[ "${api_docs}" == "404" ]] || fail "API docs are exposed (${api_docs})"
pass "the API documentation is switched off"

echo "All smoke checks passed."