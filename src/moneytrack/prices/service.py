"""Business rules for the price tracker."""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from mysql.connector import Error as MySQLError

from moneytrack import audit, mailer
from moneytrack.config import (
    FetchConfig,
    SmtpConfig,
    load_fetch_config,
    load_smtp_config,
)
from moneytrack.db import get_cursor, is_duplicate_entry
from moneytrack.errors import DuplicateError, FetchError, MailError, NotFoundError
from moneytrack.prices import alerts, repository
from moneytrack.prices.fetcher import fetch_price, validate_url
from moneytrack.prices.sources import build_source, validate_source_spec
from moneytrack.security import Principal, Role, require
from moneytrack.validation import (
    validate_name,
    validate_paging,
    validate_price_pence,
)

REQUEST_DELAY_SECONDS = 1.0

logger = logging.getLogger(__name__)

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    price_pence: int | None
    previous_pence: int | None
    target_hit: bool
    dropped: bool
    error: str | None
    alert_sent: bool = False
    final_url: str | None = None  # set when the page redirected; see set_url


def add_product(
    principal: Principal,
    name: str,
    url: str,
    selector: str | None = None,
    target_price_pence: int | None = None,
    source_type: str = "html",
    json_pointer: str | None = None,
) -> int:
    """Track a product. ``html`` needs a CSS selector, ``json`` needs a JSON pointer."""
    require(principal, Role.EDITOR)
    actor = principal.username
    name = validate_name(name, "Product name")
    source_type, selector, json_pointer = validate_source_spec(
        source_type, selector, json_pointer
    )
    if target_price_pence is not None:
        target_price_pence = validate_price_pence(target_price_pence)
    url = url.strip()
    validate_url(url, load_fetch_config().allowed_domains)
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    try:
        with get_cursor() as cursor:
            product_id = repository.insert_product(
                cursor,
                name,
                url,
                url_hash,
                source_type,
                selector,
                json_pointer,
                target_price_pence,
            )
            audit.record(
                cursor,
                actor,
                "PRODUCT_ADD",
                {"name": name, "host": urlsplit(url).hostname, "source": source_type},
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError("That product name or URL is already tracked") from exc
        raise
    return product_id


def set_url(principal: Principal, name: str, url: str) -> str:
    """Point a product at a new URL, for example the target of a permanent redirect.

    The caller must confirm first. The URL is checked against the same rules as a
    new product. Alert memory is cleared because the page may differ.
    """
    require(principal, Role.EDITOR)
    name = validate_name(name, "Product name")
    url = url.strip()
    validate_url(url, load_fetch_config().allowed_domains)
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    try:
        with get_cursor() as cursor:
            product = repository.get_product(cursor, name)
            if product is None:
                raise NotFoundError(f"No product named {name}")
            repository.update_url(cursor, int(product["id"]), url, url_hash)
            audit.record(
                cursor,
                principal.username,
                "PRODUCT_URL_CHANGE",
                {"name": name, "host": urlsplit(url).hostname},
            )
    except MySQLError as exc:
        if is_duplicate_entry(exc):
            raise DuplicateError("Another product already tracks that URL") from exc
        raise
    return url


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


def _send_alert(
    product: Row, price: int, previous: int | None, smtp: SmtpConfig
) -> bool:
    """Send one alert. Failures are logged and never stop the other products."""
    target = product["target_price_pence"]
    message = alerts.build_alert(
        smtp,
        str(product["name"]),
        price,
        previous,
        None if target is None else int(target),
    )
    try:
        mailer.send(smtp, message)
    except MailError as exc:
        logger.warning(
            "Alert email for %r failed: %s",
            product["name"],
            type(exc.__cause__).__name__,
        )
        return False
    return True


def _check_one(product: Row, cfg: FetchConfig, smtp: SmtpConfig | None) -> CheckResult:
    name = str(product["name"])
    try:
        reading = fetch_price(str(product["url"]), build_source(product), cfg)
    except FetchError as exc:
        return CheckResult(name, None, None, False, False, str(exc))
    price = reading.price_pence
    product_id = int(product["id"])
    with get_cursor() as cursor:  # short transaction, after the network call
        previous = repository.latest_price(cursor, product_id)
        repository.insert_price(cursor, product_id, price)
    target = product["target_price_pence"]
    last_alert = product.get("last_alert_pence")
    target_hit = target is not None and price <= int(target)
    dropped = previous is not None and price < previous

    alert_sent = False
    wants_alert = alerts.should_alert(
        price,
        previous,
        None if target is None else int(target),
        None if last_alert is None else int(last_alert),
    )
    if smtp is not None and wants_alert:
        alert_sent = _send_alert(product, price, previous, smtp)
        if alert_sent:
            with get_cursor() as cursor:
                repository.set_last_alert(cursor, product_id, price)
    elif smtp is not None and not (target_hit or dropped) and last_alert is not None:
        with get_cursor() as cursor:  # back to normal: allow a future alert
            repository.set_last_alert(cursor, product_id, None)

    return CheckResult(
        name=name,
        price_pence=price,
        previous_pence=previous,
        target_hit=target_hit,
        dropped=dropped,
        error=None,
        alert_sent=alert_sent,
        final_url=reading.final_url,
    )


def check_prices(principal: Principal) -> list[CheckResult]:
    require(principal, Role.EDITOR)
    actor = principal.username
    cfg = load_fetch_config()
    smtp = load_smtp_config()  # None means email alerts are switched off
    with get_cursor() as cursor:
        products = repository.list_products(cursor, active_only=True)
    results: list[CheckResult] = []
    for index, product in enumerate(products):
        if index:
            time.sleep(REQUEST_DELAY_SECONDS)  # be polite to retailers
        results.append(_check_one(product, cfg, smtp))
    with get_cursor() as cursor:
        audit.record(
            cursor,
            actor,
            "PRICE_CHECK",
            {"checked": len(results), "failed": sum(1 for r in results if r.error)},
        )
    return results
