"""Business rules for the price tracker."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from mysql.connector import Error as MySQLError

from moneytrack import audit
from moneytrack.config import FetchConfig, load_fetch_config
from moneytrack.db import get_cursor, is_duplicate_entry
from moneytrack.errors import DuplicateError, FetchError, NotFoundError
from moneytrack.prices import repository
from moneytrack.prices.fetcher import fetch_price, validate_selector, validate_url
from moneytrack.security import Principal, Role, require
from moneytrack.validation import (
    validate_name,
    validate_paging,
    validate_price_pence,
)

REQUEST_DELAY_SECONDS = 1.0

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    price_pence: int | None
    previous_pence: int | None
    target_hit: bool
    dropped: bool
    error: str | None


def add_product(
    principal: Principal,
    name: str,
    url: str,
    selector: str,
    target_price_pence: int | None = None,
) -> int:
    require(principal, Role.EDITOR)
    actor = principal.username
    name = validate_name(name, "Product name")
    selector = validate_selector(selector.strip())
    if target_price_pence is not None:
        target_price_pence = validate_price_pence(target_price_pence)
    url = url.strip()
    validate_url(url, load_fetch_config().allowed_domains)
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    try:
        with get_cursor() as cursor:
            product_id = repository.insert_product(
                cursor, name, url, url_hash, selector, target_price_pence
            )
            audit.record(
                cursor,
                actor,
                "PRODUCT_ADD",
                {"name": name, "host": urlsplit(url).hostname},
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError("That product name or URL is already tracked") from exc
        raise
    return product_id


def remove_product(principal: Principal, name: str) -> None:
    require(principal, Role.EDITOR)
    actor = principal.username
    name = validate_name(name, "Product name")
    with get_cursor() as cursor:
        if repository.delete_product(cursor, name) == 0:
            raise NotFoundError(f"No product named {name}")
        audit.record(cursor, actor, "PRODUCT_REMOVE", {"name": name})


def list_products(principal: Principal) -> list[Row]:
    require(principal, Role.VIEWER)
    with get_cursor() as cursor:
        return repository.list_products(cursor, active_only=False)


def history(principal: Principal, name: str, limit: int = 50) -> list[Row]:
    require(principal, Role.VIEWER)
    name = validate_name(name, "Product name")
    limit, _ = validate_paging(limit, 0)
    with get_cursor() as cursor:
        product = repository.get_product(cursor, name)
        if product is None:
            raise NotFoundError(f"No product named {name}")
        return repository.price_history(cursor, int(product["id"]), limit)


def watchlist_status(principal: Principal) -> list[Row]:
    require(principal, Role.VIEWER)
    with get_cursor() as cursor:
        return repository.watchlist(cursor)


def _check_one(product: Row, cfg: FetchConfig) -> CheckResult:
    name = str(product["name"])
    try:
        price = fetch_price(str(product["url"]), str(product["css_selector"]), cfg)
    except FetchError as exc:
        return CheckResult(name, None, None, False, False, str(exc))
    with get_cursor() as cursor:  # short transaction, after the network call
        previous = repository.latest_price(cursor, int(product["id"]))
        repository.insert_price(cursor, int(product["id"]), price)
    target = product["target_price_pence"]
    return CheckResult(
        name=name,
        price_pence=price,
        previous_pence=previous,
        target_hit=target is not None and price <= int(target),
        dropped=previous is not None and price < previous,
        error=None,
    )


def check_prices(principal: Principal) -> list[CheckResult]:
    require(principal, Role.EDITOR)
    actor = principal.username
    cfg = load_fetch_config()
    with get_cursor() as cursor:
        products = repository.list_products(cursor, active_only=True)
    results: list[CheckResult] = []
    for index, product in enumerate(products):
        if index:
            time.sleep(REQUEST_DELAY_SECONDS)  # be polite to retailers
        results.append(_check_one(product, cfg))
    with get_cursor() as cursor:
        audit.record(
            cursor,
            actor,
            "PRICE_CHECK",
            {"checked": len(results), "failed": sum(1 for r in results if r.error)},
        )
    return results
