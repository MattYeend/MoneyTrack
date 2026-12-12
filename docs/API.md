# HTTP API

An optional, authenticated JSON API over the same service layer as the command line. It checks the same roles, runs no SQL of its own and writes to the same hash-chained audit log.

## Run it

```bash
openssl rand -hex 32                      # put the result in .env as API_TOKEN_SECRET
docker compose --profile api up -d api    # the API listens on the internal `edge` network only
```

Without Docker:

```bash
pip install "moneytrack[api]"
export API_TOKEN_SECRET=...               # plus the usual DB_* settings
uvicorn --factory moneytrack.api.app:create_app --host 127.0.0.1 --port 8000 --no-server-header
```

The service is **not published to the host**. Put a reverse proxy that terminates TLS in front of it. Never expose the API over plain HTTP: tokens and passwords travel in requests.

### Reverse proxy example (Caddy)

This is an example, not something the project's tests run. Caddy gets a certificate automatically for a public host name.

```
api.example.com {
    reverse_proxy api:8000
}
```

Join the proxy container to the Compose `edge` network (it must also be on a network that publishes ports 80 and 443). The proxy sets `X-Forwarded-For`. Only when exactly one such proxy sits in front, set `API_TRUST_FORWARDED_FOR=true` so rate limits use the real client address. With the default `false`, a caller cannot dodge limits by sending that header.

## Sign in

```bash
curl -s https://api.example.com/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username": "alice", "password": "..."}'
# {"access_token": "...", "token_type": "bearer", "expires_in": 900}

curl -s https://api.example.com/v1/me -H "Authorization: Bearer $TOKEN"
```

- Tokens last `API_TOKEN_TTL_SECONDS` (default 15 minutes) and are signed with `API_TOKEN_SECRET` (HMAC-SHA256). They hold only the user name and expiry.
- The user's **role is read from the database on every request**, so deactivating a user or changing a role takes effect immediately, even for an unexpired token. There is no refresh token: sign in again.
- Changing `API_TOKEN_SECRET` signs everyone out.
- Sign-in uses the same rules as the command line: argon2id, five failures lock the account for 15 minutes, every outcome is audited and every failure message is identical.

## Endpoints

All paths except `/healthz` and `/v1/auth/login` need `Authorization: Bearer <token>`.

| Method and path | Role | What it does |
|---|---|---|
| `GET /healthz` | none | Health check. Touches nothing. |
| `POST /v1/auth/login` | none | Exchange a user name and password for a token |
| `GET /v1/me` | any | Who you are and your role |
| `GET /v1/transactions?limit&offset` | viewer | List transactions (limit 1 to 200) |
| `GET /v1/reports/monthly?month=YYYY-MM` | viewer | Income, spend and budgets for a month |
| `POST /v1/accounts` | editor | Create an account |
| `POST /v1/categories` | editor | Create a category |
| `GET /v1/budgets` | viewer | List budgets |
| `PUT /v1/budgets/{category}` | editor | Set a monthly budget in pence |
| `GET /v1/rules` | viewer | Rules in the order they apply |
| `GET /v1/rules/test?pattern&limit` | viewer | Dry run of a rule |
| `POST /v1/rules` | editor | Add a rule |
| `DELETE /v1/rules/{pattern}` | editor | Delete a rule |
| `GET /v1/products` | viewer | Tracked products |
| `POST /v1/products` | editor | Track a product (`source` is `html` or `json`) |
| `DELETE /v1/products/{name}` | editor | Stop tracking a product |
| `GET /v1/products/{name}/history?limit` | viewer | Price history |
| `GET /v1/audit/verify` | admin | Check the audit hash chain |
| `GET /v1/users` | admin | List users (never includes password hashes) |
| `POST /v1/users` | admin | Create a user |
| `POST /v1/users/{username}/deactivate` | admin | Deactivate a user |

Not available over HTTP on purpose: statement import, CSV export and backups (they read or write files on the server), price checks (slow, one request per second per product; keep using the scheduled command) and anything that changes your own password.

## Limits and protections

| Protection | Behaviour |
|---|---|
| Rate limit | `API_RATE_LIMIT_PER_MINUTE` requests per client address (default 120); `429` with `Retry-After`. `/healthz` is exempt. |
| Sign-in limit | `API_LOGIN_LIMIT_PER_MINUTE` attempts per client address (default 10), checked **before** any password work. |
| Body size | `API_MAX_BODY_BYTES` (default 64 KiB). Requests that carry a body must declare `Content-Length`; chunked uploads get `411`; too large gets `413`. |
| Validation | Every body, query and path value is validated. Unknown fields are refused. Amounts are strict integers within the service limits. The `422` reply names the field and rule but never repeats what you sent. |
| Errors | Database, configuration and unexpected errors return `{"detail": "Internal server error"}`. Details go to the server log only. |
| Headers | Every response, including errors, carries `Cache-Control: no-store`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, a locked-down `Content-Security-Policy`, `Strict-Transport-Security` and `Permissions-Policy`. The `Server` header is removed. |
| Documentation pages | `/docs`, `/redoc` and `/openapi.json` are **off** unless `API_ENABLE_DOCS=true`. Leave them off in production. |
| Concurrency | Worker threads are limited to the database pool size, so a burst cannot exhaust connections. |

Rate limit counters live in the memory of one process. If you run several workers or replicas, each counts separately, so set limits with that in mind or limit at the proxy as well.

## Known limits

- No refresh tokens, no logout endpoint (tokens simply expire) and no per-token revocation other than deactivating the user or changing the secret.
- No multi-factor authentication and no per-user (as opposed to per-address) request throttling.
- The reverse proxy, its TLS settings and certificate renewal are your responsibility.