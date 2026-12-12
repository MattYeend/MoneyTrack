"""The HTTP API against a real MySQL server, real argon2 and the real service layer."""

from __future__ import annotations

import hashlib
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from moneytrack import auth
from moneytrack.api.app import create_app
from moneytrack.config import ApiConfig, FetchConfig
from moneytrack.security import Principal, Role

pytestmark = pytest.mark.integration

SECRET = "0123456789abcdef0123456789abcdef-secret"
PASSWORD = "correct horse battery"
SETUP = Principal("setup", Role.ADMIN)
FETCH = FetchConfig(
    frozenset({"shop.example.com", "api.example.com"}), 10, 100_000, "test"
)


def make_client(**overrides):
    values = {
        "token_secret": SECRET, "token_ttl_seconds": 900, "rate_limit_per_minute": 10_000,
        "login_limit_per_minute": 10_000, "max_body_bytes": 65_536, "enable_docs": False,
        "trust_forwarded_for": False,
    }  # fmt: skip
    values.update(overrides)
    return TestClient(
        create_app(ApiConfig(**values), db_pool_size=4), base_url="https://testserver"
    )


@pytest.fixture
def api(app_environment):
    for name, role in (("alice", "editor"), ("vera", "viewer"), ("carol", "admin")):
        auth.add_user(SETUP, name, PASSWORD, role)
    return make_client()


def login(api, username, password=PASSWORD):
    return api.post("/v1/auth/login", json={"username": username, "password": password})


def headers(api, username):
    token = login(api, username).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_login_then_me_with_the_database_role(api):
    response = login(api, "alice")
    assert response.status_code == 200
    me = api.get(
        "/v1/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    )
    assert me.json() == {"username": "alice", "role": "editor"}


def test_wrong_password_and_unknown_user_look_identical(api):
    wrong = login(api, "alice", "not the password")
    unknown = login(api, "nobody")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.headers["www-authenticate"] == "Bearer"


def test_lockout_applies_through_the_api(api):
    for _ in range(5):
        assert login(api, "alice", "wrong password here").status_code == 401
    assert login(api, "alice").status_code == 401  # correct password, but locked


def test_a_token_stops_working_the_moment_the_user_is_deactivated(api):
    token = headers(api, "vera")
    assert api.get("/v1/me", headers=token).status_code == 200
    auth.deactivate_user(SETUP, "vera")
    assert api.get("/v1/me", headers=token).status_code == 401


def test_roles_are_enforced_by_the_real_service_layer(api, root_cursor):
    viewer, editor, admin = (
        headers(api, "vera"),
        headers(api, "alice"),
        headers(api, "carol"),
    )
    assert (
        api.post("/v1/categories", json={"name": "Food"}, headers=viewer).status_code
        == 403
    )
    assert (
        api.post("/v1/categories", json={"name": "Food"}, headers=editor).status_code
        == 201
    )
    assert api.get("/v1/users", headers=editor).status_code == 403
    assert api.get("/v1/users", headers=admin).status_code == 200
    root_cursor.execute("SELECT COUNT(*) AS n FROM categories")
    assert root_cursor.fetchone()["n"] == 1


def test_a_finance_workflow_end_to_end(api, root_cursor):
    editor, viewer = headers(api, "alice"), headers(api, "vera")
    assert (
        api.post("/v1/accounts", json={"name": "Current"}, headers=editor).status_code
        == 201
    )
    assert (
        api.post("/v1/categories", json={"name": "Food"}, headers=editor).status_code
        == 201
    )
    assert (
        api.put(
            "/v1/budgets/Food", json={"monthly_pence": 30000}, headers=editor
        ).status_code
        == 200
    )
    assert (
        api.post(
            "/v1/rules", json={"category": "Food", "pattern": "tesco"}, headers=editor
        ).status_code
        == 201
    )
    root_cursor.execute("SELECT id FROM accounts")
    account = root_cursor.fetchone()["id"]
    root_cursor.execute(
        "INSERT INTO transactions (account_id, booked_on, description, amount_pence, dedupe_hash) "
        "VALUES (%s, '2026-12-03', 'TESCO 1', -35000, %s)",
        (account, hashlib.sha256(b"t").hexdigest()),
    )
    transactions = api.get("/v1/transactions", headers=viewer).json()
    assert [t["description"] for t in transactions] == ["TESCO 1"]
    report = api.get("/v1/reports/monthly?month=2026-12", headers=viewer).json()
    food = next(
        row for row in report["categories"] if row["category"] == "Uncategorised"
    )
    assert food["spent_pence"] == 35000
    assert (
        api.get("/v1/rules/test?pattern=tesco", headers=viewer).json()[
            "would_be_categorised"
        ]
        == 1
    )
    assert api.get("/v1/rules", headers=viewer).json()[0]["pattern"] == "tesco"
    assert api.delete("/v1/rules/tesco", headers=editor).status_code == 204
    assert api.get("/v1/budgets", headers=viewer).json() == [
        {"category": "Food", "budget_pence": 30000}
    ]


def test_products_for_both_source_kinds(api):
    editor, viewer = headers(api, "alice"), headers(api, "vera")
    with patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH):
        page = {
            "name": "Kettle",
            "url": "https://shop.example.com/k",
            "selector": "span.price",
        }
        feed = {
            "name": "Kettle API", "url": "https://api.example.com/k", "source": "json",
            "pointer": "/offers/0/price", "target_pence": 2499,
        }  # fmt: skip
        assert api.post("/v1/products", json=page, headers=editor).status_code == 201
        assert api.post("/v1/products", json=feed, headers=editor).status_code == 201
        assert api.post("/v1/products", json=page, headers=editor).status_code == 409
        bad = {**feed, "name": "Bad", "url": "https://evil.example.net/x"}
        assert api.post("/v1/products", json=bad, headers=editor).status_code == 502
    listed = {p["name"]: p for p in api.get("/v1/products", headers=viewer).json()}
    assert listed["Kettle API"]["json_pointer"] == "/offers/0/price"
    assert api.get("/v1/products/Kettle/history", headers=viewer).json() == []
    assert api.delete("/v1/products/Kettle", headers=editor).status_code == 204
    assert api.delete("/v1/products/Kettle", headers=editor).status_code == 404


def test_hostile_input_is_refused_and_changes_nothing(api, root_cursor):
    editor = headers(api, "alice")
    attack = "x'; DROP TABLE accounts;--"
    assert (
        api.post("/v1/accounts", json={"name": attack}, headers=editor).status_code
        == 422
    )
    assert (
        api.post("/v1/categories", json={"name": "a" * 500}, headers=editor).status_code
        == 422
    )
    assert api.delete("/v1/products/" + "x%27%3B--", headers=editor).status_code == 422
    root_cursor.execute("SELECT COUNT(*) AS n FROM accounts")
    assert root_cursor.fetchone()["n"] == 0


def test_user_management_never_exposes_password_hashes(api):
    admin = headers(api, "carol")
    new_user = {"username": "dave", "password": PASSWORD, "role": "viewer"}
    assert api.post("/v1/users", json=new_user, headers=admin).status_code == 201
    assert api.post("/v1/users", json=new_user, headers=admin).status_code == 409
    weak = {**new_user, "username": "erin", "password": "short"}
    assert api.post("/v1/users", json=weak, headers=admin).status_code == 422
    listing = api.get("/v1/users", headers=admin)
    assert "password" not in listing.text and "argon2" not in listing.text
    assert {u["username"] for u in listing.json()} == {"alice", "vera", "carol", "dave"}
    assert login(api, "dave").status_code == 200  # the new user can sign in
    assert api.post("/v1/users/dave/deactivate", headers=admin).status_code == 200
    assert login(api, "dave").status_code == 401


def test_audit_verification_is_admin_only_and_reports_a_healthy_chain(api):
    assert api.get("/v1/audit/verify", headers=headers(api, "alice")).status_code == 403
    result = api.get("/v1/audit/verify", headers=headers(api, "carol")).json()
    assert result["ok"] is True and result["checked"] >= 3


def test_api_actions_are_audited_under_the_real_user(api, root_cursor):
    api.post("/v1/categories", json={"name": "Food"}, headers=headers(api, "alice"))
    root_cursor.execute("SELECT actor FROM audit_log WHERE action = 'CATEGORY_ADD'")
    assert root_cursor.fetchone()["actor"] == "alice"


def test_blocked_login_attempts_leave_no_audit_trail_and_cost_no_password_checks(
    app_environment, root_cursor
):
    auth.add_user(SETUP, "alice", PASSWORD, "editor")
    limited = make_client(login_limit_per_minute=2)
    codes = [
        login(limited, "alice", "wrong password here").status_code for _ in range(4)
    ]
    assert codes == [401, 401, 429, 429]
    root_cursor.execute(
        "SELECT COUNT(*) AS n FROM audit_log WHERE action = 'LOGIN_FAILED'"
    )
    assert root_cursor.fetchone()["n"] == 2
