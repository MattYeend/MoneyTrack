"""Request and response models. Unknown fields are refused and limits mirror the services."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from moneytrack.validation import (
    MAX_BUDGET_PENCE,
    MAX_PRICE_PENCE,
    NAME_PATTERN,
    RULE_PATTERN,
)

NAME_REGEX = f"^{NAME_PATTERN.pattern}$"
RULE_REGEX = f"^{RULE_PATTERN.pattern}$"
USERNAME_REGEX = r"^[A-Za-z0-9_.@-]{1,64}$"
MONTH_REGEX = r"^\d{4}-(0[1-9]|1[0-2])$"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(Request):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - the scheme name, not a secret
    expires_in: int


class MeResponse(BaseModel):
    username: str
    role: str


class AccountCreate(Request):
    name: str = Field(pattern=NAME_REGEX)
    currency: str = Field(default="GBP", pattern=r"^[A-Z]{3}$")


class CategoryCreate(Request):
    name: str = Field(pattern=NAME_REGEX)


class RuleCreate(Request):
    category: str = Field(pattern=NAME_REGEX)
    pattern: str = Field(pattern=RULE_REGEX)


class BudgetSet(Request):
    monthly_pence: StrictInt = Field(gt=0, le=MAX_BUDGET_PENCE)


class ProductCreate(Request):
    name: str = Field(pattern=NAME_REGEX)
    url: str = Field(min_length=1, max_length=2048)
    source: Literal["html", "json"] = "html"
    selector: str | None = Field(default=None, max_length=255)
    pointer: str | None = Field(default=None, max_length=255)
    target_pence: StrictInt | None = Field(default=None, gt=0, le=MAX_PRICE_PENCE)


class UserCreate(Request):
    username: str = Field(pattern=USERNAME_REGEX)
    password: str = Field(min_length=1, max_length=128)
    role: Literal["viewer", "editor", "admin"]


class UserOut(BaseModel):
    id: int
    username: str
    role: str
    active: bool
    locked_until: datetime | None
    created_at: datetime
