"""Hardened price fetching and parsing."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import requests
import soupsieve
from bs4 import BeautifulSoup

from moneytrack.config import FetchConfig
from moneytrack.errors import FetchError, ValidationError
from moneytrack.money import extract_price_pence
from moneytrack.validation import MAX_PRICE_PENCE

MAX_URL_LENGTH = 2048
READ_CHUNK_BYTES = 8192


def validate_url(url: str, allowed_domains: frozenset[str]) -> str:
    """Check the URL against the policy and return its lower-case host."""
    if len(url) > MAX_URL_LENGTH:
        raise FetchError("URL is too long")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise FetchError("URL is malformed") from exc
    if parts.scheme != "https" or parts.username or parts.password:
        raise FetchError("Only plain https URLs without credentials are allowed")
    if port not in (None, 443):
        raise FetchError("Only the default https port is allowed")
    host = (parts.hostname or "").lower()
    if not any(host == d or host.endswith(f".{d}") for d in allowed_domains):
        raise FetchError("Host is not in PRICE_ALLOWED_DOMAINS")
    return host


def assert_public_host(host: str) -> None:
    """Refuse hosts that resolve to non-public addresses (SSRF defence)."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("Could not resolve host") from exc
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise FetchError("Host resolved to an unreadable address") from exc
        if not address.is_global:
            raise FetchError("Host resolves to a non-public address")


def validate_selector(selector: str) -> str:
    """Compile the CSS selector once so mistakes are caught at add time."""
    try:
        soupsieve.compile(selector)
    except (soupsieve.SelectorSyntaxError, ValueError) as exc:
        raise ValidationError("CSS selector is not valid") from exc
    return selector


def fetch_html(url: str, cfg: FetchConfig) -> str:
    host = validate_url(url, cfg.allowed_domains)
    assert_public_host(host)
    headers = {"User-Agent": cfg.user_agent, "Accept": "text/html"}
    body = bytearray()
    try:
        with requests.get(
            url,
            headers=headers,
            timeout=cfg.timeout_seconds,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise FetchError(f"Unexpected HTTP status {response.status_code}")
            for chunk in response.iter_content(READ_CHUNK_BYTES):
                body.extend(chunk)
                if len(body) > cfg.max_bytes:
                    raise FetchError("Response is too large")
    except requests.RequestException as exc:
        raise FetchError("Request failed") from exc
    return body.decode("utf-8", errors="replace")


def extract_price(html: str, selector: str) -> int:
    soup = BeautifulSoup(html, "html.parser")
    try:
        node = soup.select_one(selector)
    except (soupsieve.SelectorSyntaxError, ValueError) as exc:
        raise FetchError("CSS selector is not valid") from exc
    if node is None:
        raise FetchError("Price element not found on the page")
    if node.has_attr("content"):
        text = str(node.get("content"))
    else:
        text = node.get_text(" ", strip=True)
    try:
        price = extract_price_pence(text)
    except ValueError as exc:
        raise FetchError("Could not read a price from the element") from exc
    if not 0 < price <= MAX_PRICE_PENCE:
        raise FetchError("Price is outside the accepted range")
    return price


def fetch_price(url: str, selector: str, cfg: FetchConfig) -> int:
    return extract_price(fetch_html(url, cfg), selector)
