"""JSON price sources: pointer rules, exact money, and the shared safety checks."""

from __future__ import annotations

import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from moneytrack.config import FetchConfig
from moneytrack.errors import FetchError, ValidationError
from moneytrack.prices import fetcher, sources
from moneytrack.prices import service as prices
from moneytrack.prices.sources import (
    HtmlSelectorSource,
    JsonPointerSource,
    build_source,
)
from moneytrack.security import Principal, Role
from tests.fakeweb import FakeWeb

CFG = FetchConfig(
    frozenset({"shop.example.com", "api.example.com"}), 5, 100_000, "test"
)
EDITOR = Principal("alice", Role.EDITOR)


def price(body, pointer):
    return sources.price_from_json(
        body if isinstance(body, str) else json.dumps(body), pointer
    )


# Pointer parsing


@pytest.mark.parametrize(
    ("pointer", "tokens"),
    [
        ("/price", ["price"]),
        ("/offers/0/price", ["offers", "0", "price"]),
        ("/a~1b/c~0d", ["a/b", "c~d"]),
    ],
)
def test_valid_pointers(pointer, tokens):
    assert sources.parse_pointer(pointer) == tokens


@pytest.mark.parametrize(
    "pointer",
    [
        "",
        "/",
        "price",
        "offers/0",
        "/a//b",
        "/a/",
        "/" + "x" * 300,
        "/a\nb",
        "/" + "/".join("a" * 21),
    ],
)
def test_bad_pointers_rejected(pointer):
    with pytest.raises(ValidationError):
        sources.parse_pointer(pointer)


# Reading values


@pytest.mark.parametrize(
    ("body", "pointer", "expected"),
    [
        ({"price": "24.99"}, "/price", 2499),
        ({"price": "£1,299.00"}, "/price", 129900),
        ({"price": 24.99}, "/price", 2499),  # a float in JSON, read exactly
        ({"price": 24}, "/price", 2400),
        ({"price": 0.1}, "/price", 10),
        ({"offers": [{"price": "5.00"}, {"price": "7.50"}]}, "/offers/1/price", 750),
        ({"a/b": {"c~d": 3}}, "/a~1b/c~0d", 300),
    ],
)
def test_prices_are_read_exactly(body, pointer, expected):
    assert price(body, pointer) == expected


def test_float_text_is_parsed_without_binary_rounding():
    # 0.1 + 0.2 style values must not drift: 1.005 is rounded half up, not 1.00
    assert price('{"price": 1.005}', "/price") == 101


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"price": True}, "/price"),
        ({"price": None}, "/price"),
        ({"price": [1]}, "/price"),
        ({"price": {"v": 1}}, "/price"),
        ({"price": "free"}, "/price"),
        ({"price": "1e5"}, "/price"),
        ({"price": 0}, "/price"),
        ({"price": -5}, "/price"),
        ({"price": 10**9}, "/price"),
        ({"price": 1e300}, "/price"),
        ({"other": 1}, "/price"),
        ({"offers": []}, "/offers/0/price"),
        ({"offers": [{"price": 1}]}, "/offers/01/price"),  # leading zero index
        ({"offers": [{"price": 1}]}, "/offers/-/price"),
        ({"offers": [{"price": 1}]}, "/offers/x/price"),
        ([1, 2], "/price"),
        ("text", "/price"),
    ],
)
def test_wrong_shapes_and_values_are_refused(body, pointer):
    with pytest.raises(FetchError):
        price(body, pointer)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "{'price': 1}",
        '{"price": NaN}',
        '{"price": Infinity}',
        "[" * 100000,
    ],
)
def test_invalid_or_hostile_json_is_a_fetch_error(text):
    with pytest.raises(FetchError, match="valid JSON"):
        sources.price_from_json(text, "/price")


# Choosing a source


@pytest.mark.parametrize(
    ("kind", "selector", "pointer"),
    [
        ("html", None, None),
        ("html", "span.price", "/p"),
        ("json", None, None),
        ("json", "span", "/p"),
        ("xml", "a", None),
    ],
)
def test_source_spec_needs_exactly_the_right_locator(kind, selector, pointer):
    with pytest.raises(ValidationError):
        sources.validate_source_spec(kind, selector, pointer)


def test_valid_source_specs():
    assert sources.validate_source_spec("html", " span.price ", None) == (
        "html",
        "span.price",
        None,
    )
    assert sources.validate_source_spec("json", None, " /offers/0/price ") == (
        "json",
        None,
        "/offers/0/price",
    )


def test_invalid_selector_is_rejected_for_html():
    with pytest.raises(ValidationError):
        sources.validate_source_spec("html", "div[", None)


def test_build_source_follows_the_stored_type():
    assert isinstance(build_source({"css_selector": "span"}), HtmlSelectorSource)
    assert isinstance(
        build_source(
            {"source_type": "json", "json_pointer": "/price", "css_selector": None}
        ),
        JsonPointerSource,
    )


# The same safety checks apply to JSON endpoints


def _api(monkeypatch, body=b'{"price": "12.34"}', routes=None, dns=None):
    routes = routes or {("api.example.com", "/p/1"): (200, None, body)}
    return FakeWeb(
        monkeypatch, routes, dns={"api.example.com": "8.8.4.4"} | (dns or {})
    )


def test_json_source_asks_for_json_and_is_pinned(monkeypatch):
    web = _api(monkeypatch)
    reading = fetcher.fetch_price(
        "https://api.example.com/p/1", JsonPointerSource("/price"), CFG
    )
    assert reading.price_pence == 1234
    assert web.headers[0]["Accept"] == "application/json"
    assert web.requests == [("api.example.com", "https://8.8.4.4/p/1")]


def test_html_source_still_asks_for_html(monkeypatch):
    web = FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/p"): (
                200,
                None,
                b'<span class="price">GBP 1.00</span>',
            )
        },
    )
    fetcher.fetch_price(
        "https://shop.example.com/p", HtmlSelectorSource("span.price"), CFG
    )
    assert web.headers[0]["Accept"] == "text/html"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com/p/1",
        "https://evil.example.net/p/1",
        "https://api.example.com:8443/p/1",
        "https://user:pw@api.example.com/p/1",
    ],
)
def test_json_endpoints_obey_the_allow_list_and_url_rules(monkeypatch, url):
    web = _api(monkeypatch)
    with pytest.raises(FetchError):
        fetcher.fetch_price(url, JsonPointerSource("/price"), CFG)
    assert web.requests == []


@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1", "169.254.169.254"])
def test_json_endpoints_cannot_resolve_to_private_addresses(monkeypatch, address):
    web = _api(monkeypatch, dns={"api.example.com": address})
    with pytest.raises(FetchError, match="non-public"):
        fetcher.fetch_price(
            "https://api.example.com/p/1", JsonPointerSource("/price"), CFG
        )
    assert web.requests == []


def test_json_responses_are_size_limited(monkeypatch):
    big = b'{"price": "1.00", "pad": "' + b"x" * 200_000 + b'"}'
    _api(monkeypatch, body=big)
    with pytest.raises(FetchError, match="too large"):
        fetcher.fetch_price(
            "https://api.example.com/p/1", JsonPointerSource("/price"), CFG
        )


def test_json_redirects_are_checked_hop_by_hop(monkeypatch):
    web = _api(
        monkeypatch,
        routes={("api.example.com", "/p/1"): (301, "https://evil.example.net/x", b"")},
    )
    with pytest.raises(FetchError, match="Redirect target refused"):
        fetcher.fetch_price(
            "https://api.example.com/p/1", JsonPointerSource("/price"), CFG
        )
    assert len(web.requests) == 1


# Service


@contextmanager
def _cursor():
    yield MagicMock()


@contextmanager
def _service():
    with (
        patch("moneytrack.prices.service.get_cursor", side_effect=_cursor),
        patch("moneytrack.prices.service.repository") as repo,
        patch("moneytrack.prices.service.audit") as audit_mock,
        patch("moneytrack.prices.service.load_fetch_config", return_value=CFG),
    ):
        repo.insert_product.return_value = 1
        yield repo, audit_mock


def test_add_json_product_stores_the_pointer_only():
    with _service() as (repo, audit_mock):
        prices.add_product(
            EDITOR, "Kettle", "https://api.example.com/p/1",
            source_type="json", json_pointer="/offers/0/price",
        )  # fmt: skip
    args = repo.insert_product.call_args.args
    assert args[4:7] == ("json", None, "/offers/0/price")
    assert audit_mock.record.call_args.args[3]["source"] == "json"


def test_add_html_product_is_unchanged():
    with _service() as (repo, _):
        prices.add_product(EDITOR, "Kettle", "https://shop.example.com/k", "span.price")
    assert repo.insert_product.call_args.args[4:7] == ("html", "span.price", None)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source_type": "json"},  # no pointer
        {"source_type": "json", "json_pointer": "price"},  # bad pointer
        {"source_type": "json", "json_pointer": "/p", "selector": "span"},  # both
        {"source_type": "html"},  # no selector
        {"source_type": "html", "selector": "span", "json_pointer": "/p"},  # both
    ],
)
def test_add_product_rejects_a_wrong_locator_before_the_database(kwargs):
    with _service() as (repo, _), pytest.raises(ValidationError):
        prices.add_product(EDITOR, "Kettle", "https://shop.example.com/k", **kwargs)
    repo.insert_product.assert_not_called()
