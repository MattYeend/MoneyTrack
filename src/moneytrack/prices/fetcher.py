"""Hardened price fetching and parsing."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

import requests
import soupsieve
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

from moneytrack.config import FetchConfig
from moneytrack.errors import FetchError, ValidationError
from moneytrack.money import extract_price_pence
from moneytrack.validation import MAX_PRICE_PENCE

if TYPE_CHECKING:
    from moneytrack.prices.sources import PriceSource

MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 3
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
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


def resolve_public_addresses(host: str) -> list[str]:
    """Resolve ``host`` once and return its addresses, all of which must be public.

    The caller connects to one of these exact addresses, so a second DNS lookup
    (the DNS rebinding attack) can never redirect the request.
    """
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("Could not resolve host") from exc
    addresses: list[str] = []
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise FetchError("Host resolved to an unreadable address") from exc
        if not address.is_global:
            raise FetchError("Host resolves to a non-public address")
        text = str(address)
        if text not in addresses:
            addresses.append(text)
    if not addresses:
        raise FetchError("Could not resolve host")
    return addresses


class PinnedHTTPSAdapter(HTTPAdapter):
    """Connect to a pre-resolved IP address while verifying TLS for the real host.

    The request URL carries the IP address. TLS server name indication and
    certificate verification still use the original hostname.
    """

    def __init__(self, hostname: str, **kwargs: Any) -> None:
        self._hostname = hostname  # must be set before the pool manager is built
        super().__init__(**kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["server_hostname"] = self._hostname
        kwargs["assert_hostname"] = self._hostname
        super().init_poolmanager(*args, **kwargs)


def _pinned_url(url: str, address: str, port: int | None = None) -> str:
    parts = urlsplit(url)
    host = f"[{address}]" if ":" in address else address
    netloc = f"{host}:{port}" if port else host
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


def validate_selector(selector: str) -> str:
    """Compile the CSS selector once so mistakes are caught at add time."""
    try:
        soupsieve.compile(selector)
    except (soupsieve.SelectorSyntaxError, ValueError) as exc:
        raise ValidationError("CSS selector is not valid") from exc
    return selector


@dataclass(frozen=True, slots=True)
class Page:
    html: str
    final_url: str
    redirects: int


@dataclass(frozen=True, slots=True)
class PriceReading:
    price_pence: int
    final_url: str | None  # set only when the page redirected to a different URL


def _request_once(
    url: str,
    host: str,
    address: str,
    cfg: FetchConfig,
    port: int | None = None,
    ca_bundle: str | None = None,
    accept: str = "text/html",
) -> tuple[int, str | None, str]:
    """GET ``url`` once from one pinned address, never following a redirect itself.

    Returns ``(status, Location header or None, body)``. The body is read only for a
    200 response. ``port`` and ``ca_bundle`` exist for tests.
    """
    headers = {"User-Agent": cfg.user_agent, "Accept": accept, "Host": host}
    body = bytearray()
    with requests.Session() as session:
        session.trust_env = False  # never let proxy variables bypass the pin
        session.verify = ca_bundle if ca_bundle else True
        session.mount("https://", PinnedHTTPSAdapter(host))
        with session.get(
            _pinned_url(url, address, port),
            headers=headers,
            timeout=cfg.timeout_seconds,
            allow_redirects=False,
            stream=True,
        ) as response:
            status = response.status_code
            if status in REDIRECT_STATUSES:
                return status, response.headers.get("Location"), ""
            if status != 200:
                raise FetchError(f"Unexpected HTTP status {status}")
            for chunk in response.iter_content(READ_CHUNK_BYTES):
                body.extend(chunk)
                if len(body) > cfg.max_bytes:
                    raise FetchError("Response is too large")
    return 200, None, body.decode("utf-8", errors="replace")


def _download(
    url: str,
    host: str,
    address: str,
    cfg: FetchConfig,
    port: int | None = None,
    ca_bundle: str | None = None,
) -> str:
    """Fetch one page body from one pinned address; any non-200 status is an error."""
    status, _, body = _request_once(url, host, address, cfg, port, ca_bundle)
    if status != 200:
        raise FetchError(f"Unexpected HTTP status {status}")
    return body


def _request_hop(
    url: str, host: str, addresses: list[str], cfg: FetchConfig, accept: str
) -> tuple[int, str | None, str]:
    for address in addresses:
        try:
            return _request_once(url, host, address, cfg, accept=accept)
        except requests.ConnectionError:
            continue  # try the next pre-checked address
        except requests.RequestException as exc:
            raise FetchError("Request failed") from exc
    raise FetchError("Request failed")


def _redirect_target(current: str, location: str | None) -> str:
    if not location:
        raise FetchError("Redirect without a Location header")
    if len(location) > MAX_URL_LENGTH or any(char in location for char in "\r\n\x00"):
        raise FetchError("Redirect location is not valid")
    target, _fragment = urldefrag(urljoin(current, location.strip()))
    return target


def fetch_page(url: str, cfg: FetchConfig, accept: str = "text/html") -> Page:
    """Fetch a page, following at most ``MAX_REDIRECTS`` redirects.

    Every hop is checked from scratch: HTTPS only, allow-listed host, default port, no
    credentials, and only public IP addresses (resolved once and then pinned).
    """
    current = url
    visited = {url}
    for redirects in range(MAX_REDIRECTS + 1):
        try:
            host = validate_url(current, cfg.allowed_domains)
            addresses = resolve_public_addresses(host)
        except FetchError as exc:
            if redirects:
                raise FetchError(f"Redirect target refused: {exc}") from exc
            raise
        status, location, body = _request_hop(current, host, addresses, cfg, accept)
        if status == 200:
            return Page(body, current, redirects)
        if redirects == MAX_REDIRECTS:
            raise FetchError("Too many redirects")
        current = _redirect_target(current, location)
        if current in visited:
            raise FetchError("Redirect loop")
        visited.add(current)
    raise FetchError("Too many redirects")  # pragma: no cover


def fetch_html(url: str, cfg: FetchConfig) -> str:
    return fetch_page(url, cfg).html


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


def fetch_price(url: str, source: PriceSource, cfg: FetchConfig) -> PriceReading:
    """Fetch ``url`` safely and read the price with ``source``."""
    page = fetch_page(url, cfg, source.accept)
    return PriceReading(
        source.extract(page.html), page.final_url if page.redirects else None
    )
