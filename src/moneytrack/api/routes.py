"""HTTP routes. Each handler only calls the service layer: no SQL lives here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from moneytrack import audit, auth
from moneytrack.api.deps import get_principal
from moneytrack.api.limits import client_ip
from moneytrack.api.models import (
    MONTH_REGEX,
    NAME_REGEX,
    RULE_REGEX,
    USERNAME_REGEX,
    AccountCreate,
    BudgetSet,
    CategoryCreate,
    LoginRequest,
    MeResponse,
    ProductCreate,
    RuleCreate,
    TokenResponse,
    UserCreate,
    UserOut,
)
from moneytrack.api.tokens import issue_token
from moneytrack.errors import RateLimitedError
from moneytrack.finance import service as finance
from moneytrack.prices import service as prices
from moneytrack.security import Principal

router = APIRouter()
Who = Depends(get_principal)


def name_path() -> Any:
    """A fresh path parameter each time: FastAPI binds the parameter name to the object."""
    return Path(pattern=NAME_REGEX, max_length=100)


Limit = Query(default=50, ge=1, le=200)
Offset = Query(default=0, ge=0, le=1_000_000)


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """For container health checks. Touches nothing, shows nothing."""
    return {"status": "ok"}


@router.post("/v1/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request) -> TokenResponse:
    config = request.app.state.config
    allowed, wait = request.app.state.login_limiter.check(
        client_ip(request.scope, config.trust_forwarded_for)
    )
    if not allowed:
        raise RateLimitedError("Too many sign-in attempts", wait)
    principal = auth.authenticate(body.username, body.password)
    token = issue_token(
        config.token_secret, principal.username, config.token_ttl_seconds
    )
    return TokenResponse(access_token=token, expires_in=config.token_ttl_seconds)


@router.get("/v1/me", response_model=MeResponse)
def me(who: Principal = Who) -> MeResponse:
    return MeResponse(username=who.username, role=who.role.name.lower())


# Finance


@router.get("/v1/transactions")
def list_transactions(
    who: Principal = Who, limit: int = Limit, offset: int = Offset
) -> list[dict[str, Any]]:
    return finance.list_transactions(who, limit, offset)


@router.get("/v1/reports/monthly")
def monthly_report(
    who: Principal = Who, month: str = Query(pattern=MONTH_REGEX)
) -> dict[str, Any]:
    return finance.monthly_report(who, month)


@router.post("/v1/accounts", status_code=201)
def create_account(body: AccountCreate, who: Principal = Who) -> dict[str, Any]:
    return {"id": finance.add_account(who, body.name, body.currency)}


@router.post("/v1/categories", status_code=201)
def create_category(body: CategoryCreate, who: Principal = Who) -> dict[str, Any]:
    return {"id": finance.add_category(who, body.name)}


@router.get("/v1/budgets")
def list_budgets(who: Principal = Who) -> list[dict[str, Any]]:
    return finance.list_budgets(who)


@router.put("/v1/budgets/{category}")
def set_budget(
    category: str = name_path(), body: BudgetSet = ..., who: Principal = Who
) -> dict[str, Any]:
    finance.set_budget(who, category, body.monthly_pence)
    return {"category": category, "monthly_pence": body.monthly_pence}


@router.get("/v1/rules")
def list_rules(who: Principal = Who) -> list[dict[str, Any]]:
    return finance.list_rules(who)


@router.get("/v1/rules/test")
def test_rule(
    who: Principal = Who,
    pattern: str = Query(pattern=RULE_REGEX, max_length=100),
    limit: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    return finance.test_rule(who, pattern, limit)


@router.post("/v1/rules", status_code=201)
def create_rule(body: RuleCreate, who: Principal = Who) -> dict[str, str]:
    finance.add_rule(who, body.category, body.pattern)
    return {"category": body.category, "pattern": body.pattern}


@router.delete("/v1/rules/{pattern}", status_code=204)
def delete_rule(
    pattern: str = Path(pattern=RULE_REGEX, max_length=100), who: Principal = Who
) -> None:
    finance.delete_rule(who, pattern)


# Prices


@router.get("/v1/products")
def list_products(who: Principal = Who) -> list[dict[str, Any]]:
    return prices.list_products(who)


@router.post("/v1/products", status_code=201)
def create_product(body: ProductCreate, who: Principal = Who) -> dict[str, Any]:
    product_id = prices.add_product(
        who,
        body.name,
        body.url,
        body.selector,
        body.target_pence,
        body.source,
        body.pointer,
    )
    return {"id": product_id}


@router.delete("/v1/products/{name}", status_code=204)
def delete_product(name: str = name_path(), who: Principal = Who) -> None:
    prices.remove_product(who, name)


@router.get("/v1/products/{name}/history")
def product_history(
    name: str = name_path(), who: Principal = Who, limit: int = Limit
) -> list[dict[str, Any]]:
    return prices.history(who, name, limit)


# Administration


@router.get("/v1/audit/verify")
def verify_audit(who: Principal = Who) -> dict[str, Any]:
    result = audit.verify(who)
    return {
        "ok": result.ok,
        "checked": result.checked,
        "legacy_rows": result.legacy_rows,
        "first_bad_id": result.first_bad_id,
        "reason": result.reason,
    }


@router.get("/v1/users", response_model=list[UserOut])
def list_users(who: Principal = Who) -> list[dict[str, Any]]:
    return [{**row, "active": bool(row["active"])} for row in auth.list_users(who)]


@router.post("/v1/users", status_code=201)
def create_user(body: UserCreate, who: Principal = Who) -> dict[str, Any]:
    return {"id": auth.add_user(who, body.username, body.password, body.role)}


@router.post("/v1/users/{username}/deactivate")
def deactivate_user(
    username: str = Path(pattern=USERNAME_REGEX), who: Principal = Who
) -> dict[str, str]:
    auth.deactivate_user(who, username)
    return {"deactivated": username}


__all__ = ["router"]
