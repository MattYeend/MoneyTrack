"""API tests with the service layer and user lookup mocked (no database)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from mysql.connector import Error as MySQLError

from moneytrack import config
from moneytrack.api import tokens
from moneytrack.api.app import create_app
from moneytrack.api.limits import MAX_TRACKED_KEYS, RateLimiter, client_ip
from moneytrack.api.routes import router
from moneytrack.config import ApiConfig, ConfigError
from moneytrack.errors import (
    AuthenticationError,
    DuplicateError,
    FetchError,
    NotFoundError,
    ValidationError,
)
from moneytrack.security import Principal, Role

SECRET = "0123456789abcdef0123456789abcdef-secret"
PUBLIC = {("GET", "/healthz"), ("POST", "/v1/auth/login")}
SAMPLE_PATH_VALUES = {
    "category": "Food",
    "pattern": "tesco",
    "name": "Kettle",
    "username": "bob",
}


def make_config(**overrides) -> ApiConfig:
    values = {
        "token_secret": SECRET,
        "token_ttl_seconds": 900,
        "rate_limit_per_minute": 1000,
        "login_limit_per_minute": 1000,
        "max_body_bytes": 2048,
        "enable_docs": False,
        "trust_forwarded_for": False,
    }
    values.update(overrides)
    return ApiConfig(**values)


@pytest.fixture
def client():
    return TestClient(
        create_app(make_config(), db_pool_size=3), base_url="https://testserver"
    )


def bearer(username="alice", **kwargs):
    return {
        "Authorization": f"Bearer {tokens.issue_token(SECRET, username, 900, **kwargs)}"
    }


def as_user(role: Role, username="alice"):
    """Make the user lookup return a principal with ``role``."""
    return patch(
        "moneytrack.auth.load_principal", return_value=Principal(username, role)
    )


def routes():
    return [(sorted(r.methods)[0], r.path) for r in router.routes]


def fill(path: str) -> str:
    for key, value in SAMPLE_PATH_VALUES.items():
        path = path.replace("{" + key + "}", value)
    return path


# Tokens


def test_token_round_trip():
    token = tokens.issue_token(SECRET, "alice", 60, now=1000)
    assert tokens.verify_token(SECRET, token, now=1059) == "alice"


def test_token_expires():
    token = tokens.issue_token(SECRET, "alice", 60, now=1000)
    with pytest.raises(AuthenticationError):
        tokens.verify_token(SECRET, token, now=1060)


def test_token_signed_with_another_secret_is_refused():
    token = tokens.issue_token(
        "another-secret-another-secret-another", "alice", 60, now=1000
    )
    with pytest.raises(AuthenticationError):
        tokens.verify_token(SECRET, token, now=1001)


def test_tampered_token_is_refused():
    token = tokens.issue_token(SECRET, "alice", 60, now=1000)
    payload, signature = token.split(".")
    forged_payload = tokens._b64(
        json.dumps({"u": "root_admin", "e": 9_999_999_999}).encode()
    )
    for forged in (
        f"{forged_payload}.{signature}",
        f"{payload}.{signature[:-2]}AA",
        f"{payload}.",
    ):
        with pytest.raises(AuthenticationError):
            tokens.verify_token(SECRET, forged, now=1001)


@pytest.mark.parametrize(
    "bad",
    ["", "nodot", "a.b.c", ".", "x" * 600, "é.é", "e30.e30", "bm90LWpzb24.bm90LWpzb24"],
)
def test_malformed_tokens_are_refused(bad):
    with pytest.raises(AuthenticationError):
        tokens.verify_token(SECRET, bad, now=1000)


@pytest.mark.parametrize(
    "claims",
    [
        {"u": "alice"},
        {"e": 9_999_999_999},
        {"u": 5, "e": 9_999_999_999},
        {"u": "alice", "e": "9999999999"},
        {"u": "alice", "e": True},
        {"u": "a b", "e": 9_999_999_999},
        {"u": "x" * 65, "e": 9_999_999_999},
    ],
)
def test_validly_signed_tokens_with_bad_claims_are_refused(claims):
    payload = tokens._b64(json.dumps(claims).encode())
    with pytest.raises(AuthenticationError):
        tokens.verify_token(
            SECRET, f"{payload}.{tokens._sign(SECRET, payload)}", now=1000
        )


# Configuration


def _env(monkeypatch, **values):
    for key in list(values) + ["API_TOKEN_SECRET"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("secret", ["", "short", "a" * 40, "ab" * 3])
def test_weak_token_secrets_refused(monkeypatch, secret):
    _env(monkeypatch, API_TOKEN_SECRET=secret)
    with pytest.raises(ConfigError, match="API_TOKEN_SECRET"):
        config.load_api_config()


def test_defaults_are_safe_and_the_secret_is_hidden(monkeypatch):
    _env(monkeypatch, API_TOKEN_SECRET=SECRET)
    cfg = config.load_api_config()
    assert cfg.enable_docs is False and cfg.trust_forwarded_for is False
    assert (cfg.token_ttl_seconds, cfg.max_body_bytes) == (900, 65536)
    assert SECRET not in repr(cfg)


@pytest.mark.parametrize(
    "name", ["API_TOKEN_TTL_SECONDS", "API_RATE_LIMIT_PER_MINUTE", "API_MAX_BODY_BYTES"]
)
def test_numeric_settings_are_range_checked(monkeypatch, name):
    _env(monkeypatch, API_TOKEN_SECRET=SECRET, **{name: "0"})
    with pytest.raises(ConfigError):
        config.load_api_config()


# Authentication is required everywhere except the two public routes


def test_the_route_table_is_what_we_expect():
    assert set(routes()) >= PUBLIC
    assert len(routes()) >= 21


@pytest.mark.parametrize(("method", "path"), [r for r in routes() if r not in PUBLIC])
def test_every_protected_route_refuses_anonymous_callers(client, method, path):
    response = client.request(
        method, fill(path), json={} if method in {"POST", "PUT"} else None
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(("method", "path"), [r for r in routes() if r not in PUBLIC])
def test_every_protected_route_refuses_forged_tokens(client, method, path):
    for header in ("Bearer nonsense", "Basic dXNlcjpwYXNz", "bearer", "Bearer "):
        response = client.request(method, fill(path), headers={"Authorization": header})
        assert response.status_code == 401


def test_a_valid_token_for_a_deactivated_user_is_refused(client):
    with patch("moneytrack.auth.load_principal", return_value=None):
        assert client.get("/v1/me", headers=bearer()).status_code == 401


def test_an_expired_token_is_refused(client):
    headers = bearer(now=1000)  # issued in 1970
    with as_user(Role.ADMIN):
        assert client.get("/v1/me", headers=headers).status_code == 401


def test_the_role_comes_from_the_database_not_the_token(client):
    with as_user(Role.VIEWER):
        assert client.get("/v1/me", headers=bearer()).json() == {
            "username": "alice",
            "role": "viewer",
        }
    with as_user(Role.ADMIN):
        assert client.get("/v1/me", headers=bearer()).json()["role"] == "admin"


WRITES = [
    ("POST", "/v1/accounts", {"name": "Current"}),
    ("POST", "/v1/categories", {"name": "Food"}),
    ("PUT", "/v1/budgets/Food", {"monthly_pence": 1000}),
    ("POST", "/v1/rules", {"category": "Food", "pattern": "tesco"}),
    ("DELETE", "/v1/rules/tesco", None),
    (
        "POST",
        "/v1/products",
        {"name": "Kettle", "url": "https://shop.example.com/k", "selector": "span"},
    ),
    ("DELETE", "/v1/products/Kettle", None),
]
ADMIN_ONLY = [
    ("GET", "/v1/audit/verify", None),
    ("GET", "/v1/users", None),
    (
        "POST",
        "/v1/users",
        {"username": "bob", "password": "long enough password", "role": "viewer"},
    ),
    ("POST", "/v1/users/bob/deactivate", None),
]


@pytest.mark.parametrize(("method", "path", "body"), WRITES)
def test_viewers_cannot_write(client, method, path, body):
    with as_user(Role.VIEWER):
        assert (
            client.request(method, path, json=body, headers=bearer()).status_code == 403
        )


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ONLY)
def test_editors_cannot_use_admin_routes(client, method, path, body):
    with as_user(Role.EDITOR):
        assert (
            client.request(method, path, json=body, headers=bearer()).status_code == 403
        )


# Login


def test_login_returns_a_working_token(client):
    with patch(
        "moneytrack.auth.authenticate", return_value=Principal("alice", Role.EDITOR)
    ):
        response = client.post(
            "/v1/auth/login", json={"username": "alice", "password": "pw"}
        )
    body = response.json()
    assert response.status_code == 200
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    assert tokens.verify_token(SECRET, body["access_token"]) == "alice"


def test_failed_login_is_a_plain_401(client):
    with patch(
        "moneytrack.auth.authenticate",
        side_effect=AuthenticationError("Invalid username"),
    ):
        response = client.post(
            "/v1/auth/login", json={"username": "a", "password": "b"}
        )
    assert (
        response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    )


def test_login_is_rate_limited_before_any_password_check():
    app = create_app(make_config(login_limit_per_minute=3), db_pool_size=3)
    client = TestClient(app, base_url="https://testserver")
    with patch(
        "moneytrack.auth.authenticate", side_effect=AuthenticationError("no")
    ) as check:
        statuses = [
            client.post(
                "/v1/auth/login", json={"username": "a", "password": "b"}
            ).status_code
            for _ in range(5)
        ]
        assert statuses == [401, 401, 401, 429, 429]
        assert check.call_count == 3  # blocked attempts never reach the password check
        blocked = client.post("/v1/auth/login", json={"username": "a", "password": "b"})
    assert int(blocked.headers["retry-after"]) >= 1


# Limits


def test_global_rate_limit_applies_but_health_checks_are_exempt():
    client = TestClient(
        create_app(make_config(rate_limit_per_minute=3), db_pool_size=3)
    )
    assert [client.get("/v1/me").status_code for _ in range(4)] == [401, 401, 401, 429]
    assert all(client.get("/healthz").status_code == 200 for _ in range(10))


def test_a_spoofed_forwarded_header_cannot_dodge_the_limit_by_default():
    client = TestClient(
        create_app(make_config(rate_limit_per_minute=2), db_pool_size=3)
    )
    codes = [
        client.get("/v1/me", headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code
        for i in range(4)
    ]
    assert codes == [401, 401, 429, 429]


def test_forwarded_header_is_used_only_when_a_proxy_is_trusted():
    scope = {
        "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9")],
        "client": ("172.18.0.2", 1),
    }
    assert client_ip(scope, trust_forwarded_for=False) == "172.18.0.2"
    assert (
        client_ip(scope, trust_forwarded_for=True) == "203.0.113.9"
    )  # what the proxy saw
    assert client_ip({"headers": [], "client": None}, True) == "unknown"


def test_rate_limiter_window_and_memory():
    now = [0.0]
    limiter = RateLimiter(2, window_seconds=60, clock=lambda: now[0])
    assert limiter.check("a") == (True, 0) and limiter.check("a") == (True, 0)
    allowed, wait = limiter.check("a")
    assert allowed is False and 1 <= wait <= 61
    assert limiter.check("b")[0] is True  # keys are independent
    now[0] = 61
    assert limiter.check("a")[0] is True  # the window moved on
    for i in range(MAX_TRACKED_KEYS + 50):
        limiter.check(f"key{i}")
    assert (
        len(limiter._events) <= MAX_TRACKED_KEYS
    )  # a hard bound, even if all are active


def test_oversized_declared_body_is_refused_before_it_is_read(client):
    body = json.dumps({"name": "x" * 5000})
    response = client.post(
        "/v1/accounts",
        content=body,
        headers={**bearer(), "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_chunked_uploads_are_refused(client):
    response = client.post(
        "/v1/accounts", content=iter([b'{"name":', b'"x"}']), headers=bearer()
    )
    assert response.status_code == 411


# Safe errors and headers


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NotFoundError("No product named x"), 404),
        (DuplicateError("exists"), 409),
        (ValidationError("bad input"), 422),
        (FetchError("blocked"), 502),
    ],
)
def test_domain_errors_map_to_http_statuses(client, error, status):
    with (
        as_user(Role.VIEWER),
        patch("moneytrack.finance.service.list_transactions", side_effect=error),
    ):
        response = client.get("/v1/transactions", headers=bearer())
    assert response.status_code == status
    assert response.json() == {"detail": str(error)}


@pytest.mark.parametrize(
    "error",
    [
        MySQLError(
            "1064 (42000): You have an error in your SQL syntax near 'SELECT password_hash'"
        ),
        RuntimeError("secret internal detail"),
        ConfigError("DB_PASSWORD hunter2 is wrong"),
        ZeroDivisionError("division by zero"),
    ],
)
def test_internal_errors_never_reach_the_caller(client, error):
    with (
        as_user(Role.VIEWER),
        patch("moneytrack.finance.service.list_transactions", side_effect=error),
    ):
        response = client.get("/v1/transactions", headers=bearer())
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    for word in ("SELECT", "secret", "hunter2", "Traceback", "division"):
        assert word not in response.text


def test_validation_errors_do_not_echo_what_was_sent(client):
    attack = "x'; DROP TABLE accounts;--"
    with as_user(Role.EDITOR):
        response = client.post(
            "/v1/accounts",
            json={"name": attack, "password": "hunter2"},
            headers=bearer(),
        )
    assert response.status_code == 422
    assert attack not in response.text and "hunter2" not in response.text
    fields = {tuple(item["loc"]) for item in response.json()["detail"]}
    assert ("body", "name") in fields and (
        "body",
        "password",
    ) in fields  # unknown field refused
    assert set(response.json()["detail"][0]) == {"loc", "msg", "type"}


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/v1/budgets/Food", {"monthly_pence": "abc"}),
        ("PUT", "/v1/budgets/Food", {"monthly_pence": 1.5}),
        ("PUT", "/v1/budgets/Food", {"monthly_pence": True}),
        ("PUT", "/v1/budgets/Food", {"monthly_pence": 0}),
        ("PUT", "/v1/budgets/Food", {"monthly_pence": 10**12}),
        ("POST", "/v1/rules", {"category": "Food", "pattern": "50%"}),
        ("POST", "/v1/products", {"name": "K", "url": "u", "source": "xml"}),
        ("POST", "/v1/products", {"name": "K", "url": "u", "target_pence": -1}),
        ("POST", "/v1/users", {"username": "a b", "password": "x", "role": "viewer"}),
        ("POST", "/v1/users", {"username": "bob", "password": "x", "role": "root"}),
        ("POST", "/v1/accounts", {"name": "Current", "currency": "gbp"}),
    ],
)
def test_bodies_are_validated_with_the_service_limits(client, method, path, body):
    with as_user(Role.ADMIN):
        assert (
            client.request(method, path, json=body, headers=bearer()).status_code == 422
        )


@pytest.mark.parametrize(
    "url",
    [
        "/v1/transactions?limit=0",
        "/v1/transactions?limit=201",
        "/v1/transactions?offset=-1",
        "/v1/transactions?limit=abc",
        "/v1/reports/monthly?month=2026-13",
        "/v1/reports/monthly?month=december",
        "/v1/reports/monthly",
        "/v1/rules/test?pattern=50%25",
        "/v1/products/Kettle/history?limit=500",
    ],
)
def test_query_parameters_are_validated(client, url):
    with as_user(Role.VIEWER):
        assert client.get(url, headers=bearer()).status_code == 422


def test_hostile_path_parameters_are_refused(client):
    with as_user(Role.EDITOR):
        for path in ("/v1/products/x'%3B%20DROP%20TABLE%20products", "/v1/rules/%25"):
            assert client.delete(path, headers=bearer()).status_code == 422


def test_security_headers_are_on_every_kind_of_response(client):
    cases = [
        client.get("/healthz"),
        client.get("/v1/me"),  # 401
        client.get("/nope"),  # 404
        client.post(
            "/v1/accounts", content="{}", headers={"Content-Length": "99999"}
        ),  # 413
        client.post("/v1/auth/login", json={"unknown": 1}),  # 422
    ]
    with (
        as_user(Role.VIEWER),
        patch(
            "moneytrack.finance.service.list_transactions",
            side_effect=RuntimeError("x"),
        ),
    ):
        cases.append(client.get("/v1/transactions", headers=bearer()))  # 500
    assert sorted(r.status_code for r in cases) == [200, 401, 404, 413, 422, 500]
    for response in cases:
        h = response.headers
        assert h["cache-control"] == "no-store"
        assert h["x-content-type-options"] == "nosniff"
        assert h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "no-referrer"
        assert "default-src 'none'" in h["content-security-policy"]
        assert "max-age" in h["strict-transport-security"]
        assert "server" not in h or "uvicorn" not in h["server"].lower()


def test_docs_are_off_by_default_and_on_by_explicit_choice():
    off = TestClient(create_app(make_config(), db_pool_size=3))
    assert [off.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [
        404,
        404,
        404,
    ]
    on = TestClient(create_app(make_config(enable_docs=True), db_pool_size=3))
    assert [on.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [
        200,
        200,
        200,
    ]


def test_the_app_starts_without_a_database_when_the_pool_size_is_given():
    with TestClient(create_app(make_config(), db_pool_size=3)) as running:
        assert running.get("/healthz").json() == {"status": "ok"}


def test_handlers_contain_no_sql():
    """The API layer must only call services."""
    import pathlib

    import moneytrack.api as api_package

    for path in pathlib.Path(api_package.__file__).parent.glob("*.py"):
        text = path.read_text().upper()
        for keyword in ("SELECT ", "INSERT INTO", "UPDATE ", "DELETE FROM", "CURSOR"):
            assert keyword not in text, f"{path.name} mentions {keyword.strip()}"
