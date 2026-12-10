"""Tests for the hardened fetcher. No network access is used."""

import socket

import pytest

from moneytrack import config
from moneytrack.errors import FetchError
from moneytrack.prices import fetcher

ALLOWED = frozenset({"shop.example.com"})


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com/p",
        "ftp://shop.example.com/p",
        "https://user:pw@shop.example.com/p",
        "https://evil.example.net/p",
        "https://127.0.0.1/p",
        "https://shop.example.com:8443/p",
        "https://shop.example.com.evil.net/p",
        "https://shop.example.com:notaport/p",
    ],
)
def test_validate_url_rejects(url):
    with pytest.raises(FetchError):
        fetcher.validate_url(url, ALLOWED)


def test_validate_url_accepts_host_and_subdomain():
    assert fetcher.validate_url("https://shop.example.com/p?id=1", ALLOWED) == (
        "shop.example.com"
    )
    assert fetcher.validate_url("https://www.shop.example.com/p", ALLOWED).endswith(
        "shop.example.com"
    )


@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1", "169.254.169.254"])
def test_private_addresses_blocked(monkeypatch, address):
    monkeypatch.setattr(
        fetcher.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))],
    )
    with pytest.raises(FetchError, match="non-public"):
        fetcher.resolve_public_addresses("shop.example.com")


def test_public_address_allowed(monkeypatch):
    monkeypatch.setattr(
        fetcher.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))],
    )
    fetcher.resolve_public_addresses("shop.example.com")


def test_extract_price_from_text_node():
    html = '<div><span class="price">£24.99</span></div>'
    assert fetcher.extract_price(html, "span.price") == 2499


def test_extract_price_from_meta_content():
    html = '<meta itemprop="price" content="1049.00">'
    assert fetcher.extract_price(html, "meta[itemprop=price]") == 104900


def test_extract_price_missing_element():
    with pytest.raises(FetchError, match="not found"):
        fetcher.extract_price("<p>hi</p>", "span.price")


def test_extract_price_unreadable_text():
    with pytest.raises(FetchError, match="Could not read"):
        fetcher.extract_price('<span class="price">Sold out</span>', "span.price")


def test_fetch_config_requires_domains(monkeypatch):
    monkeypatch.delenv("PRICE_ALLOWED_DOMAINS", raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    with pytest.raises(config.ConfigError):
        config.load_fetch_config()
