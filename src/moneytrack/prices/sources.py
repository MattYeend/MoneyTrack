"""Where a price is read from: an HTML page or a JSON API endpoint.

Both kinds share the same safe fetching (allow-list, pinned public address, size and
redirect limits). A source only says what to ask for and how to find the price in the
response.
"""

from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Protocol

from moneytrack.errors import FetchError, ValidationError
from moneytrack.money import parse_pence
from moneytrack.prices.fetcher import extract_price, validate_selector
from moneytrack.validation import MAX_PRICE_PENCE

SOURCE_TYPES = ("html", "json")
MAX_POINTER_LENGTH = 255
MAX_POINTER_DEPTH = 20
MAX_PRICE_POUNDS = Decimal(MAX_PRICE_PENCE) / 100
_INDEX = re.compile(r"0|[1-9][0-9]{0,8}")


class PriceSource(Protocol):
    accept: str

    def extract(self, body: str) -> int:
        """Return the price in integer pence, or raise FetchError."""


class HtmlSelectorSource:
    accept = "text/html"

    def __init__(self, selector: str) -> None:
        self.selector = selector

    def extract(self, body: str) -> int:
        return extract_price(body, self.selector)


class JsonPointerSource:
    accept = "application/json"

    def __init__(self, pointer: str) -> None:
        self.pointer = pointer

    def extract(self, body: str) -> int:
        return price_from_json(body, self.pointer)


# JSON pointer (RFC 6901), read-only


def parse_pointer(pointer: str) -> list[str]:
    """Split a JSON pointer such as ``/offers/0/price`` into its tokens."""
    if not pointer.startswith("/") or pointer == "/":
        raise ValidationError(
            "JSON pointer must start with / and name a value, e.g. /price"
        )
    if len(pointer) > MAX_POINTER_LENGTH:
        raise ValidationError("JSON pointer is too long")
    if any(ord(char) < 0x20 for char in pointer):
        raise ValidationError("JSON pointer contains control characters")
    tokens = [t.replace("~1", "/").replace("~0", "~") for t in pointer[1:].split("/")]
    if len(tokens) > MAX_POINTER_DEPTH or "" in tokens:
        raise ValidationError("JSON pointer is too deep or has an empty segment")
    return tokens


def _resolve(document: Any, tokens: list[str]) -> Any:
    node = document
    for token in tokens:
        if isinstance(node, dict):
            if token not in node:
                raise FetchError("The price was not found in the JSON response")
            node = node[token]
        elif isinstance(node, list):
            if not _INDEX.fullmatch(token) or int(token) >= len(node):
                raise FetchError("The price was not found in the JSON response")
            node = node[int(token)]
        else:
            raise FetchError("The price was not found in the JSON response")
    return node


def _reject_constant(name: str) -> None:
    raise ValueError(f"Non-finite number {name}")


def _to_pence(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise FetchError("The JSON value is not a price")
    if isinstance(value, str):
        try:
            return parse_pence(value)
        except ValueError as exc:
            raise FetchError("The JSON value is not a price") from exc
    if isinstance(value, int | Decimal):
        number = Decimal(value)
        if not number.is_finite() or abs(number) > MAX_PRICE_POUNDS:
            raise FetchError("Price is outside the accepted range")
        try:
            return int((number * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        except InvalidOperation as exc:
            raise FetchError("The JSON value is not a price") from exc
    raise FetchError("The JSON value is not a price")


def price_from_json(body: str, pointer: str) -> int:
    """Read the price at ``pointer`` from a JSON document, exactly (no floats)."""
    tokens = parse_pointer(pointer)
    try:
        document = json.loads(
            body, parse_float=Decimal, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError) as exc:
        raise FetchError("The response is not valid JSON") from exc
    price = _to_pence(_resolve(document, tokens))
    if not 0 < price <= MAX_PRICE_PENCE:
        raise FetchError("Price is outside the accepted range")
    return price


# Choosing and validating a source


def validate_source_spec(
    source_type: str, selector: str | None, pointer: str | None
) -> tuple[str, str | None, str | None]:
    """Check that exactly the right locator is given for the source type."""
    if source_type not in SOURCE_TYPES:
        raise ValidationError("Source must be html or json")
    if source_type == "html":
        if not selector or pointer:
            raise ValidationError("An html source needs --selector and no --pointer")
        return source_type, validate_selector(selector.strip()), None
    if not pointer or selector:
        raise ValidationError("A json source needs --pointer and no --selector")
    parse_pointer(pointer.strip())
    return source_type, None, pointer.strip()


def build_source(product: dict[str, Any]) -> PriceSource:
    """Create the source for a stored product row."""
    if product.get("source_type", "html") == "json":
        return JsonPointerSource(str(product["json_pointer"]))
    return HtmlSelectorSource(str(product["css_selector"]))
