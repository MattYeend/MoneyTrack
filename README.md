# MoneyTrack

A command line tool that combines a **personal finance tracker** and a **price tracker**, backed by MySQL.

- Import bank statements from CSV, categorise transactions with keyword rules and see monthly income and spend.
- Watch product prices on retailer pages, keep a price history and get alerts when a price hits your target or drops.
- Every change is written to an append-only audit log.

Built with Python 3.11+ and MySQL 8, following secure coding practice aligned to ISO 27001:2022.

## Contents

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Install](#install)
- [Run](#run)
- [Run with Docker](#run-with-docker)
- [Test](#test)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Security](#security)
- [HTTP API](#http-api)
- [Backups](#backups)
- [Maintenance: reproducible builds](#maintenance-reproducible-builds)
- [Contributing](#contributing)
- [Troubleshooting](#troubleshooting)

## What it does

### Personal finance

| Command | Purpose |
|---|---|
| `finance add-account` | Create an account such as "Current account" |
| `finance add-category` | Create a spending category |
| `finance add-rule` | Categorise any description containing some text |
| `finance set-budget` | Set or change a category's monthly budget |
| `finance budgets` | List monthly budgets |
| `finance export transactions` | Export transactions to a private CSV file (optional `--month`, paging) |
| `finance export report` | Export the monthly category report to CSV |
| `finance list-rules` | List rules in the order they are applied |
| `finance delete-rule` | Delete a rule by its pattern |
| `finance test-rule` | Dry run: show what a pattern matches, changing nothing |
| `finance import` | Import a bank statement CSV (safe to re-run, duplicates are skipped) |
| `finance apply-rules` | Categorise existing uncategorised transactions |
| `finance transactions` | List recent transactions as JSON |
| `finance report` | Income, spend and net for a month, with spend by category, budget, amount left and an `OVER BUDGET` flag |

Money is stored as integer pence and parsed with `Decimal`, never `float`.

### Categorisation rules

A rule says: a transaction whose description **contains** this text belongs to this category (case-insensitive).

```bash
moneytrack finance test-rule tesco            # what would it match? changes nothing
moneytrack finance add-rule Groceries tesco
moneytrack finance list-rules                 # shows the order rules are applied in
moneytrack finance apply-rules                # categorise transactions that have no category yet
moneytrack finance delete-rule tesco
```

- **Precedence:** the longest pattern wins, and if two patterns have the same length the older rule wins. So `tesco express` is tried before `tesco`. `list-rules` shows this order.
- A rule only ever fills in transactions **without** a category; it never overwrites one. Deleting a rule does **not** undo categories it already set.
- `test-rule` reports how many transactions contain the text, how many of those have no category yet (the ones `apply-rules` would change) and up to `--limit` examples (1 to 200). It never writes anything.
- Patterns are letters, digits, spaces and `& ' . _ -`. An underscore means a literal underscore. `%` is not allowed.
- The statement importer and `apply-rules` both ignore case. The database comparison used by `apply-rules` and `test-rule` also ignores accents (so `cafe` matches `café`); the importer does not.

### Safe CSV export

```bash
moneytrack finance export transactions --output ~/tx-2026-12.csv --month 2026-12
moneytrack finance export report --output ~/report-2026-12.csv --month 2026-12
```

- Text cells that start with `=`, `+`, `-`, `@`, a tab or a line break are prefixed with a single quote, so a malicious description cannot run as a spreadsheet formula. Amounts are exact decimal strings such as `-23.45` and are not altered.
- The file is created with mode 0600. An existing file is never overwritten unless you pass `--force`, and symbolic links are refused.
- At most 50,000 rows per export; use `--limit` and `--offset` to page.
- Every export is audited (kind, row count and month, never the file path).

### Price tracker

| Command | Purpose |
|---|---|
| `prices add` | Track a product by URL and CSS selector, with an optional target price |
| `prices check` | Fetch current prices, store them and flag drops and target hits |
| `prices history` | Show the stored price history |
| `prices list` | List tracked products |
| `prices set-url` | Point a product at a new URL (asks you to confirm) |
| `prices remove` | Stop tracking a product and delete its history |

Fetching is hardened against server-side request forgery: HTTPS only, a mandatory domain allow-list, private and loopback addresses blocked, no redirects and a response size cap.

### Audit log

| Command | Purpose |
|---|---|
| `audit verify` | Check the tamper-evident hash chain (exit code 5 if altered) |
| `audit export` | Print chained audit rows as JSON lines, for shipping to a write-once store |

See [docs/AUDIT_LOG.md](docs/AUDIT_LOG.md) for how the chain works and how to ship the log.

### Combined view

`moneytrack summary --month 2026-12` prints the monthly spend report followed by the price watchlist.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Expected error (validation, not found, duplicate, fetch problem) |
| 2 | Configuration error |
| 3 | Database error (details are in the log) |
| 4 | One or more price checks failed |
| 5 | `audit verify` found tampering in the audit log |
| 6 | Sign-in failed or your role does not allow the command |

## Requirements

- Python 3.11 or newer
- MySQL 8.0 or newer (or Docker, see [Run with Docker](#run-with-docker))
- `git`, and `openssl` for generating passwords

## Install

### 1. Clone and create a virtual environment

```bash
git clone <your-repository-url> moneytrack
cd moneytrack
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

### 2. Create the application user

Generate a password and keep it out of your shell history:

```bash
openssl rand -hex 24
MYSQL_HISTFILE=/dev/null mysql -u root -p
```

Then, inside the MySQL prompt:

```sql
CREATE USER 'moneytrack_app'@'localhost' IDENTIFIED BY '<paste the password>' REQUIRE SSL;
```

### 3. Create the schema and grants

Migrations run as a separate administrative database user, never as the application user. Set `ADMIN_DB_USER` and `ADMIN_DB_PASSWORD` in `.env` (see step 4), then:

```bash
moneytrack admin migrate --grants sql/002_app_grants.sql
```

This creates the database if needed, applies `sql/migrations/NNN_description.sql` in order, records each file's version and SHA-256 checksum in `schema_migrations`, and then applies the least-privilege grants. Running it again applies only new migrations. A migration that was edited after it was applied is refused: add a new numbered file instead.

MySQL commits schema changes (DDL) implicitly, so a migration cannot be wrapped in one rollback-able transaction. A migration is recorded only after all of its statements succeed, and a failure names the file. Write migrations so they can safely be re-run after a partial failure (`IF NOT EXISTS`, `DROP ... IF EXISTS`).

If MySQL rejects trigger creation with error 1419 (binary logging enabled), ask your DBA to enable `log_bin_trust_function_creators`.

The application user has no `GRANT ALL`, no DDL rights and only `SELECT` and `INSERT` on the audit log.

### 4. Configure

```bash
cp .env.example .env
chmod 600 .env
```

Edit `.env` and set at least:

- `DB_PASSWORD`: the password you generated
- `ADMIN_DB_USER` and `ADMIN_DB_PASSWORD`: a MySQL administrator that is **not** the application user (used only by `admin migrate`)
- `PRICE_ALLOWED_DOMAINS`: comma-separated retailer domains, for example `shop.example.com`

`.env` is git-ignored. Never commit it.

## Run

### Sign in

Every command except `admin` needs a user. Create the first admin once, using the administrative database credentials from `.env`:

```bash
export BOOTSTRAP_PASSWORD='<at least 12 characters>'
moneytrack admin bootstrap alice --password-env BOOTSTRAP_PASSWORD
unset BOOTSTRAP_PASSWORD
```

Then sign in by setting your user name. The password is read from `MONEYTRACK_PASSWORD`, or you are prompted for it in a terminal:

```bash
export MONEYTRACK_USER=alice
```

Roles: **viewer** (reports and listings), **editor** (also imports, rules, products and price checks) and **admin** (also user management, `audit verify` and `audit export`). Passwords are stored only as argon2id hashes. Five failed sign-ins lock the account for 15 minutes, and every sign-in outcome is audited. Failure messages never say whether the user or the password was wrong.

```bash
moneytrack user add bob --role viewer          # prompts for a password
moneytrack user list
moneytrack user set-password bob               # also clears a lock
moneytrack user deactivate bob
```

See [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) for the threat model and ISO 27001 control mapping.

For scheduled jobs, create a dedicated **editor** user and keep its password in a file readable only by the job's account (mode 0600), never on a command line.

### Personal finance

Statement CSVs need `date`, `description` and `amount` columns (negative amounts are spending):

```
date,description,amount
2026-12-01,TESCO STORES 1234,-23.45
2026-12-01,SALARY ACME LTD,2500.00
```

```bash
moneytrack finance add-account "Current account"
moneytrack finance add-category Groceries
moneytrack finance add-rule Groceries tesco
moneytrack finance import "Current account" statement.csv --date-format "%Y-%m-%d"
moneytrack finance apply-rules
moneytrack finance set-budget Groceries 300.00
moneytrack finance transactions --limit 20
moneytrack finance report --month 2026-12
```

Supported date formats are `%Y-%m-%d` (default) and `%d/%m/%Y`. Files over 5 MB or 50,000 rows are rejected.

### Price tracker

```bash
moneytrack prices add "Kettle" "https://shop.example.com/kettle" --selector "span.price" --target 24.99
moneytrack prices check
moneytrack prices history "Kettle"
moneytrack prices list
moneytrack prices remove "Kettle"
```

To find a selector, open the product page, right-click the price, choose Inspect and copy a CSS selector such as `span.price` or `meta[itemprop=price]`.

### Combined summary

```bash
moneytrack summary --month 2026-12
```

### Price sources: web pages and JSON APIs

A product reads its price from one of two kinds of source, chosen with `--source`:

```bash
# A web page: a CSS selector for the element holding the price (the default)
moneytrack prices add "Kettle" "https://shop.example.com/kettle" --selector "span.price"

# A JSON API endpoint: a JSON pointer (RFC 6901) to the value
moneytrack prices add "Kettle (API)" "https://api.example.com/v1/products/42" \
    --source json --pointer /offers/0/price --target 24.99
```

- Use a JSON source for shops whose pages are built by JavaScript: the page itself shows no price to this tool, but the API the page calls usually does. Find it in your browser's developer tools (Network tab) and only use endpoints the shop documents or allows.
- A pointer names the value step by step: `/offers/0/price` means key `offers`, then list item 0, then key `price`. `~1` stands for `/` and `~0` for `~` inside a key. List items are counted from 0.
- The value may be a number or text such as `"24.99"` or `"£1,299.00"`. It is read exactly, never as a binary float, and must be greater than zero and below the maximum price.
- JSON sources go through exactly the same checks as web pages: HTTPS only, domain on `PRICE_ALLOWED_DOMAINS`, public addresses only (pinned per hop), at most 3 validated redirects, a response size limit and one request per second. Each product stores either a selector or a pointer, never both (the database enforces it).

### Automated price checks and shops' terms

Checking prices automatically is only acceptable if the shop allows it. Before adding a shop:

- Read its terms of service and `robots.txt`. If automated access is forbidden, do not track it.
- Prefer an official API or price feed over scraping pages.
- Keep the default one-second gap between requests, and check at most every few hours (the cron example uses six).
- The tool identifies itself with a clear `User-Agent` and never logs in, solves captchas or tries to get around blocking. If a shop blocks you, stop.
- Use it for your own personal tracking. Do not republish or resell the prices you collect.
- You are responsible for complying with each shop's rules and the law where you live.

### Redirects

Many shops redirect old product links. The fetcher follows **at most 3 redirects**, and checks every hop from scratch: HTTPS only, default port, no credentials in the URL, a host on `PRICE_ALLOWED_DOMAINS`, and only public IP addresses (resolved once and pinned for that hop). A redirect to anything else fails with `Redirect target refused: ...` and no request is sent to it. Loops, missing or malformed `Location` headers and more than 3 hops are errors.

When a page has moved, `prices check` reports the new address in `final_url`. To store it (it is checked by the same rules as a new product and you are asked to confirm):

```bash
moneytrack prices set-url "Kettle" "https://shop.example.com/new-address"
moneytrack prices set-url "Kettle" "https://shop.example.com/new-address" --yes   # no prompt
```

The change is audited (product name and host only), and the alert memory for that product is cleared.

### Email alerts

`prices check` can email you when a price reaches its target or drops. Set the `SMTP_*` variables in `.env` (see the configuration table); with `SMTP_HOST` empty, alerts are off.

- TLS is always used: STARTTLS (default, port 587) or SMTPS (`SMTP_SECURITY=ssl`, port 465), with the server certificate and host name verified. If a server does not offer STARTTLS, nothing is sent and your password is never sent in clear.
- You get **one email per distinct price**: while the price stays the same, no repeat. If it rises above your target and falls again, you are told again.
- The email names the product and prices only. It never contains the product URL.
- If an email cannot be sent, the failure is logged (without secrets), the other products are still checked and the alert is retried on the next check.

### Schedule price checks

Add to `crontab -e` to check every six hours:

```bash
0 */6 * * * cd /path/to/moneytrack && set -a && . ./.env && set +a && .venv/bin/moneytrack prices check >> ~/moneytrack-prices.log 2>&1
```

## Run with Docker

Docker Compose runs MySQL and the tool together. MySQL has no published port and sits on an internal network. The tool container runs as a non-root user with a read-only filesystem and all capabilities dropped.

### 1. Configure

```bash
cp .env.example .env
chmod 600 .env
openssl rand -hex 24     # run twice: one value for each password below
```

Edit `.env` and set:

- `MYSQL_ROOT_PASSWORD`: the MySQL administrator password
- `MONEYTRACK_DB_PASSWORD`: the application user password (letters and digits only, which `openssl rand -hex` gives you)
- `PRICE_ALLOWED_DOMAINS`: the retailer domains you want to allow

### 2. Create certificates and start the database

MySQL is configured to accept **only** TLS connections, and the tool verifies the server certificate and its host name against a private CA that you generate once:

```bash
./scripts/generate_certs.sh        # creates certs/ (git-ignored): ca.pem, server-cert.pem, server-key.pem, ca-key.pem
mv certs/ca-key.pem ~/offline-backup/   # only needed to issue new server certificates
```

The server certificate names `db` (the Compose service) and `localhost`, and is valid for one year: run the script again (after removing `certs/`) and restart the database to renew it. The key is copied into the MySQL container with owner `mysql` and mode 0600 on every start. Never commit or share anything in `certs/` except `ca.pem` (which is public).

### 3. Start the database

```bash
mkdir -p data
chmod +x docker/initdb/02_create_app_user.sh
docker compose up -d db
docker compose ps
```

On the first start MySQL creates the database and the application user. Wait until `db` shows as `healthy`, then create the tables and grants:

```bash
docker compose run --rm migrate
```

Run the same command after pulling a release that adds migrations.

### 4. Create the first user

```bash
export BOOTSTRAP_PASSWORD='<at least 12 characters>'
docker compose run --rm -e BOOTSTRAP_PASSWORD --entrypoint moneytrack migrate \
    admin bootstrap alice --password-env BOOTSTRAP_PASSWORD
unset BOOTSTRAP_PASSWORD
```

Then set `MONEYTRACK_USER=alice` and `MONEYTRACK_PASSWORD=...` in `.env` (mode 0600) so the `app` service can sign in.

### 5. Build and run commands

```bash
docker compose build app
docker compose run --rm app finance add-account "Current account"
docker compose run --rm app finance add-category Groceries
docker compose run --rm app finance add-rule Groceries tesco
docker compose run --rm app finance report --month 2026-12
docker compose run --rm app prices check
docker compose run --rm app summary
```

Anything after `app` is passed straight to the `moneytrack` command.

### 6. Import a statement

Put the CSV in the `data/` folder (it is mounted read-only at `/data`):

```bash
cp ~/Downloads/statement.csv data/
docker compose run --rm app finance import "Current account" /data/statement.csv
```

### 7. Schedule price checks

```bash
0 */6 * * * cd /path/to/moneytrack && docker compose run --rm app prices check >> ~/moneytrack-prices.log 2>&1
```

### 8. Stop, back up and reset

```bash
docker compose stop                       # stop, keep data
docker compose down                       # remove containers, keep data
docker compose down --volumes             # remove containers AND all data
```

Back up the database (encrypt the file before storing it):

```bash
docker compose exec db sh -c 'mysqldump --user=root --password="$MYSQL_ROOT_PASSWORD" --single-transaction --routines --triggers moneytrack' > moneytrack-backup.sql
```

Changing the passwords in `.env` after the first start does not change them inside the existing data volume. To start again with new passwords, run `docker compose down --volumes` first.

## Test

The unit tests need no database and no network access.

```bash
pytest -q
```

Run the full set of quality and security gates (the same ones CI runs):

```bash
ruff check .
ruff format --check .
bandit -r src -q
pip-audit
pytest -q
```

Fix lint and formatting problems automatically:

```bash
ruff check --fix . && ruff format .
```

Run a single test file or test:

```bash
pytest tests/test_fetcher.py -q
pytest tests/test_services.py::test_check_prices_alert_flags -q
```

### Integration tests (real MySQL)

These run the schema, triggers, grants and SQL against a real MySQL server, as the least-privilege application user. They **drop and recreate the `moneytrack` database**, so use a disposable server and opt in explicitly:

```bash
export MONEYTRACK_TEST_DB_HOST=127.0.0.1
export MONEYTRACK_TEST_DB_ROOT_PASSWORD='<root password of a disposable server>'
export MONEYTRACK_TEST_ALLOW_DROP=yes
pytest -m integration -q
```

Without those variables the integration tests are skipped, so a plain `pytest -q` still needs no database. CI runs them against a MySQL 8.4 service container.

### Docker smoke test

```bash
./scripts/docker_smoke_test.sh
```

Run it in a clean checkout with Docker available (it refuses to run if a `.env` file already exists). It starts the stack with throwaway passwords, then checks that the database is healthy and the application can write, the application user requires TLS and has least-privilege grants, the container runs as UID 10001 with a read-only filesystem and no capabilities, MySQL publishes no port, the backend network is internal and a wrong password is refused. It always removes its containers and volumes. CI runs it on every push.

What the unit tests cover: exact money handling, CSV limits and line-numbered errors, duplicate-row handling, SQL-injection-shaped input, SSRF defences (private addresses, non-HTTPS URLs, other ports, embedded credentials and non-allow-listed hosts), price extraction and alert logic.

CI (GitHub Actions) runs linting, Bandit, `pip-audit`, the tests and a Docker image build on every push and pull request.

## Configuration

All settings come from environment variables (a `.env` file is loaded automatically).

| Variable | Default | Description |
|---|---|---|
| `DB_HOST` | none (required) | MySQL host |
| `DB_PORT` | `3306` | MySQL port |
| `DB_USER` | none (required) | Application database user |
| `DB_PASSWORD` | none (required) | Application database password |
| `DB_NAME` | none (required) | Database name |
| `DB_POOL_SIZE` | `5` | Connection pool size (1 to 32) |
| `DB_SSL_DISABLED` | `false` | Set `true` only for local development |
| `DB_SSL_CA` | empty | Path to the CA certificate. When set, the certificate chain **and** the server host name (`DB_HOST` must appear in the certificate) are verified |
| `MONEYTRACK_USER` | none (required except `admin`) | User name to sign in as |
| `MONEYTRACK_PASSWORD` | prompt | Password for that user (prompted for when unset in a terminal) |
| `PRICE_ALLOWED_DOMAINS` | none (required for prices) | Comma-separated domains the fetcher may contact |
| `PRICE_TIMEOUT_SECONDS` | `10` | Request timeout (1 to 60) |
| `PRICE_MAX_BYTES` | `2000000` | Maximum response size |
| `ADMIN_DB_USER` | none (required for `admin`) | Administrative user for migrations; must differ from `DB_USER` |
| `ADMIN_DB_PASSWORD` | none (required for `admin`) | Password for the administrative user |
| `SMTP_HOST` | empty (alerts off) | Mail server for price alerts |
| `SMTP_PORT` | 587 (465 for `ssl`) | Mail server port |
| `SMTP_SECURITY` | `starttls` | `starttls` or `ssl`; plain text is not supported |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | none | Set both or neither |
| `SMTP_FROM`, `SMTP_TO` | none (required with `SMTP_HOST`) | Sender and recipient addresses |
| `API_TOKEN_SECRET` | none (required for the API) | At least 32 random characters; signs access tokens |
| `API_TOKEN_TTL_SECONDS` | `900` | Token lifetime (60 to 86400) |
| `API_RATE_LIMIT_PER_MINUTE` | `120` | Requests per client address |
| `API_LOGIN_LIMIT_PER_MINUTE` | `10` | Sign-in attempts per client address |
| `API_MAX_BODY_BYTES` | `65536` | Largest request body |
| `API_ENABLE_DOCS` | `false` | Serve `/docs`, `/redoc` and `/openapi.json` |
| `API_TRUST_FORWARDED_FOR` | `false` | Use `X-Forwarded-For` from exactly one trusted proxy |
| `BACKUP_AGE_RECIPIENT` | none | age public key that backups are encrypted for |
| `BACKUP_AGE_IDENTITY` | none | Path to the age private key, used only by `verify-backup` and `backup --verify` |
| `LOG_LEVEL` | `WARNING` | Python logging level |
| `MYSQL_ROOT_PASSWORD` | none | Docker Compose only |
| `MONEYTRACK_DB_PASSWORD` | none | Docker Compose only |

## Project structure

```
moneytrack/
  .github/workflows/ci.yml       CI: lint, Bandit, pip-audit, tests, Docker build
  docker/initdb/                 First-start MySQL user creation for Docker
  docker/mysql-entrypoint.sh     Installs the TLS key with the right owner and mode
  sql/migrations/                Numbered schema migrations
  sql/002_app_grants.sql         Least-privilege grants (applied after migrations)
  src/moneytrack/
    config.py                    Environment configuration
    db.py                        TLS connection pool and transactions
    migrations.py, sqlscript.py  Migration runner and SQL script splitter
    backup.py                    Encrypted backups and verified restore
    money.py                     Exact pence parsing and formatting
    mailer.py                    TLS-only alert email sender
    api/                         Authenticated HTTP API (FastAPI)
    validation.py                Allow-list input validation
    audit.py                     Hash-chained audit log writer and verifier
    auth.py, security.py         Sign-in, roles and user management
    finance/                     CSV import, repository, service
    prices/                      Hardened fetcher, repository, service
    cli.py                       The `moneytrack` command
  tests/                         Unit tests (no database)
  tests/integration/             Tests against a real MySQL server
  Dockerfile
  docker-compose.yml
  pyproject.toml
  requirements.lock              Hash-locked runtime dependencies
  requirements-dev.lock          Hash-locked runtime and development dependencies
  scripts/                       Smoke test, lock update and image pinning tools
```

The code follows three layers: the CLI calls a service layer (validation and business rules), which calls a repository layer (parameterised SQL only).

## Security

- Users sign in with argon2id-hashed passwords and one of three roles; repeated failures lock the account and every sign-in is audited.
- All SQL is parameterised; inputs are validated against strict allow-lists.
- Credentials come from the environment only and never appear in `repr` output, logs or audit rows.
- The database user has no DDL rights and cannot modify or delete audit rows. The audit log is also hash-chained, so changes made with administrator access are detected by `moneytrack audit verify`.
- Price fetching is restricted to allow-listed HTTPS domains and refuses non-public addresses. The host is resolved once and the connection is pinned to that checked IP address (TLS is still verified against the real hostname), which defeats DNS rebinding. Proxy environment variables are ignored for price fetches.
- Database and network errors are logged, never shown to the user.

Sign-in attempts for unknown user names are audited but cannot be rate limited per user; per-address limiting belongs in front of any network API.

**Reporting a vulnerability:** do not open a public issue. Contact the maintainers privately and include steps to reproduce.

## HTTP API

An optional, authenticated JSON API over the same service layer: same roles, same audit log, no SQL of its own. It is **not published to the host**; run it behind a reverse proxy that terminates TLS.

```bash
openssl rand -hex 32          # set the result as API_TOKEN_SECRET in .env
docker compose --profile api up -d api
```

Sign in with `POST /v1/auth/login` to get a 15-minute bearer token; the role is re-read from the database on every request, so deactivating a user cuts off their token at once. Requests are rate limited, body size limited and strictly validated; errors never reveal SQL or stack traces; every response carries security headers; the interactive documentation pages are off unless you set `API_ENABLE_DOCS=true`.

Full endpoint list, examples, reverse proxy notes and limits: [docs/API.md](docs/API.md).

## Backups

Backups are encrypted with [age](https://age-encryption.org) as they are written: the database dump is piped straight into `age`, so an unencrypted copy never touches the disk. The server needs only the **public** key; keep the private key offline.

```bash
# Once, on a trusted machine (not the server)
age-keygen -o backup-key.txt          # prints the public key (age1...); keep this file offline, mode 0600
```

```bash
# On the server
export BACKUP_AGE_RECIPIENT='age1...'   # the public key only
moneytrack admin backup --directory /var/backups/moneytrack --keep 14
```

- Needs `mysqldump` and `age` on the machine, and the administrative credentials (`ADMIN_DB_USER`, `ADMIN_DB_PASSWORD`). The password is passed to the tools in an environment variable, never on a command line.
- The folder is created with mode 0700 and refused if others can read it; files are mode 0600 and named `moneytrack-YYYYMMDDTHHMMSSZ.sql.age`. A half-written file is removed on failure.
- After a successful backup only the newest `--keep` files (default 7) are kept.
- With Docker: `moneytrack admin backup --docker-service db` runs `mysqldump` inside the `db` container (from the project folder) and encrypts on the host.

### Prove a backup can be restored

A backup you have never restored is a hope, not a backup. `verify-backup` decrypts the file with your private key, restores it into a scratch database, compares the row count of every table and the number of triggers with the live database, and always drops the scratch database afterwards:

```bash
moneytrack admin verify-backup /var/backups/moneytrack/moneytrack-20261209T080000Z.sql.age \
    --identity /secure/backup-key.txt
moneytrack admin backup --verify --identity /secure/backup-key.txt   # back up, then check immediately
```

By default any difference fails (exit code 1). Right after a backup the counts should match; for an older backup, changes since then are expected, so add `--allow-drift` to report them without failing. A wrong key or a damaged file fails with the tool's message. The identity file must be mode 0600.

## Maintenance: reproducible builds

### Dependencies

`requirements.lock` (runtime) and `requirements-dev.lock` (runtime plus development tools) pin every dependency, including indirect ones, to an exact version with SHA-256 hashes. The Docker build installs `requirements.lock` with `--require-hashes`, so a tampered or substituted package fails the build. CI installs `requirements-dev.lock` the same way.

```bash
# Install exactly what CI installs
pip install --require-hashes -r requirements-dev.lock
pip install --no-deps --no-build-isolation -e .

# After changing dependencies in pyproject.toml, or to move to newer versions
./scripts/update_locks.sh             # keep current pins, apply your pyproject change
./scripts/update_locks.sh --upgrade   # newest versions allowed by pyproject.toml
pytest -q && pip-audit                # then review the diff and commit both lock files
```

Run the script with the same Python version as the image (3.12). CI fails if the lock files do not match `pyproject.toml`. Dependabot opens weekly pull requests for Python packages, base images and GitHub Actions; for a Python package update, run `./scripts/update_locks.sh --upgrade` on that branch and commit the result.

The build backend (`setuptools`) is fetched at build time and is not hash-locked.

### Base images

Pin the base images (`python`, `mysql`) by digest once, from a machine with Docker and network access, and commit the result:

```bash
python scripts/pin_image_digests.py          # writes @sha256:... into Dockerfile and docker-compose.yml
python scripts/pin_image_digests.py --check  # exits 1 if any third-party image is unpinned
```

Then set the repository variable `REQUIRE_IMAGE_DIGESTS` to `true` so CI enforces it. Run the script again to move to the current digest behind each tag (Dependabot also proposes digest updates).

### GitHub Actions

Actions in `.github/workflows/ci.yml` are pinned to full commit SHAs with the release name in a comment. To check one: `git ls-remote --tags https://github.com/actions/checkout.git`.

## Contributing

Contributions are welcome. Please follow this workflow so every change is reviewable and traceable.

### 1. Pick or open an issue

Every change starts with a GitHub issue that has a description and acceptance criteria. Comment on the issue to say you are working on it.

### 2. Branch

```bash
git checkout -b 12-short-description      # issue number first
```

### 3. Set up and keep the gates green

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements-dev.lock && pip install --no-deps --no-build-isolation -e .
ruff check --fix . && ruff format .
ruff check . && ruff format --check . && bandit -r src -q && pip-audit && pytest -q
```

### 4. Commit

Use one focused commit per logical change, with the issue number first:

```bash
git commit -m "#12 Add budget limits per category"
```

Format: `#<issue number> <imperative summary>`, in British English, with no full stop.

### 5. Open a pull request

Reference the issue (`Closes #12`) and tick the checklist below.

### Pull request checklist

- [ ] Tests added or updated, and `pytest -q` passes
- [ ] `ruff check .` and `ruff format --check .` pass
- [ ] `bandit -r src -q` and `pip-audit` report nothing new
- [ ] All SQL uses `%s` placeholders, with no string-built queries
- [ ] New inputs are validated with allow-lists and have sensible limits
- [ ] Money uses integer pence and `Decimal`, never `float`
- [ ] No secrets, URLs with tokens or personal data in code, logs, tests or audit rows
- [ ] New database privileges are the minimum needed, and `sql/002_app_grants.sql` is updated
- [ ] Documentation and `.env.example` are updated for any new setting

### Code standards

- Current Python (3.11+), type hints on public functions, `from __future__ import annotations`.
- British English in code comments, messages and documentation. No em-dashes.
- Raise domain errors from `moneytrack.errors` for expected problems; never leak raw database or network errors to the user.
- Keep database transactions short and never hold one open during a network call.
- Schema changes go in a new numbered file in `sql/migrations/` (`NNN_description.sql`), never by editing a released one.

## Troubleshooting

| Problem | Likely cause and fix |
|---|---|
| `Configuration error: Missing required environment variable` | `.env` is missing or incomplete. Check `DB_*` values. |
| `Configuration error: PRICE_ALLOWED_DOMAINS must list at least one domain` | Set `PRICE_ALLOWED_DOMAINS` before using `prices` commands. |
| `Error: a database error occurred` | Run with `LOG_LEVEL=INFO` and check the log. Common causes: wrong password, user not created with the grants, `REQUIRE SSL` without TLS. |
| `Host is not in PRICE_ALLOWED_DOMAINS` | Add the retailer's domain to the allow-list. |
| `Redirect target refused: ...` | A redirect left the allow-list, used http or another port, or pointed at a private address. Add the domain to `PRICE_ALLOWED_DOMAINS` only if you trust it, or use the final address with `prices set-url`. |
| `Too many redirects` or `Redirect loop` | The shop redirects more than 3 times or in a circle. Use the final address with `prices set-url`. |
| `Price element not found on the page` | The page is JavaScript-rendered or the selector is wrong. Check the selector, or use the retailer's API where terms allow. |
| Trigger creation fails with error 1419 | Binary logging is on. Ask your DBA to enable `log_bin_trust_function_creators`. |
| Docker: `db` never becomes healthy | Check `docker compose logs db`. If the volume was created earlier with other passwords, run `docker compose down --volumes` and start again. |
| Docker: application user missing | Make sure `docker/initdb/02_create_app_user.sh` is executable and the volume was empty on first start. |

## Licence

Under the MIT Licence.