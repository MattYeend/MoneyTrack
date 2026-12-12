"""Redirects are followed only when every hop passes the full safety checks."""

from __future__ import annotations

import socket
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest
import requests

from moneytrack.config import FetchConfig
from moneytrack.errors import (
    DuplicateError,
    FetchError,
    NotFoundError,
    PermissionDeniedError,
)
from moneytrack.prices import fetcher
from moneytrack.prices import service as prices
from moneytrack.security import Principal, Role

HTML = b'<span class="price">GBP 12.34</span>'
CFG = FetchConfig(
    frozenset({"shop.example.com", "cdn.example.com"}), 5, 100_000, "test"
)
EDITOR = Principal("alice", Role.EDITOR)
VIEWER = Principal("vera", Role.VIEWER)


class FakeWeb:
    """Routes are keyed by (host, path and query); DNS maps host name to one address."""

    def __init__(self, monkeypatch, routes, dns=None):
        self.routes = routes
        self.dns = {"shop.example.com": "8.8.8.8", "cdn.example.com": "8.8.4.4"} | (
            dns or {}
        )
        self.lookups: list[str] = []
        self.requests: list[tuple[str, str]] = []
        monkeypatch.setattr(fetcher.socket, "getaddrinfo", self._resolve)
        monkeypatch.setattr(
            fetcher.PinnedHTTPSAdapter,
            "send",
            lambda adapter, request, **kwargs: self._send(request),
        )

    def _resolve(self, host, *args, **kwargs):
        self.lookups.append(host)
        address = self.dns[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    def _send(self, request):
        host = request.headers["Host"]
        parts = urlsplit(request.url)
        key = (host, parts.path + (f"?{parts.query}" if parts.query else ""))
        self.requests.append((host, request.url))
        status, location, body = self.routes[key]
        response = requests.Response()
        response.status_code = status
        response.request = request  # the real adapter sets these two
        response.url = request.url
        response._content = body  # noqa: SLF001
        response._content_consumed = True  # noqa: SLF001
        if location is not None:
            response.headers["Location"] = location
        return response


def _redirect(location, status=301):
    return (status, location, b"")


def _page():
    return (200, None, HTML)


def test_redirect_inside_the_allow_list_is_followed_and_each_hop_is_pinned(monkeypatch):
    web = FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/old"): _redirect("https://cdn.example.com/new?id=7"),
            ("cdn.example.com", "/new?id=7"): _page(),
        },
    )
    page = fetcher.fetch_page("https://shop.example.com/old", CFG)
    assert (page.final_url, page.redirects) == ("https://cdn.example.com/new?id=7", 1)
    assert web.lookups == ["shop.example.com", "cdn.example.com"]  # resolved per hop
    assert web.requests == [
        ("shop.example.com", "https://8.8.8.8/old"),
        (
            "cdn.example.com",
            "https://8.8.4.4/new?id=7",
        ),  # each hop pinned to its own IP
    ]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_all_redirect_statuses_are_followed(monkeypatch, status):
    FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/a"): _redirect("/b", status),
            ("shop.example.com", "/b"): _page(),
        },
    )
    assert (
        fetcher.fetch_page("https://shop.example.com/a", CFG).final_url
        == "https://shop.example.com/b"
    )


def test_relative_location_and_fragment_are_resolved(monkeypatch):
    FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/dir/old"): _redirect("../new/page?x=1#section"),
            ("shop.example.com", "/new/page?x=1"): _page(),
        },
    )
    page = fetcher.fetch_page("https://shop.example.com/dir/old", CFG)
    assert page.final_url == "https://shop.example.com/new/page?x=1"


def test_redirect_to_a_host_outside_the_allow_list_is_refused_without_a_request(
    monkeypatch,
):
    web = FakeWeb(
        monkeypatch,
        {("shop.example.com", "/old"): _redirect("https://evil.example.net/steal")},
        dns={"evil.example.net": "8.8.8.8"},
    )
    with pytest.raises(
        FetchError, match="Redirect target refused.*PRICE_ALLOWED_DOMAINS"
    ):
        fetcher.fetch_page("https://shop.example.com/old", CFG)
    assert [host for host, _ in web.requests] == ["shop.example.com"]
    assert "evil.example.net" not in web.lookups  # not even resolved


@pytest.mark.parametrize(
    "address", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.1"]
)
def test_allowed_host_that_resolves_to_a_private_address_is_refused(
    monkeypatch, address
):
    web = FakeWeb(
        monkeypatch,
        {("shop.example.com", "/old"): _redirect("https://cdn.example.com/new")},
        dns={"cdn.example.com": address},
    )
    with pytest.raises(FetchError, match="Redirect target refused.*non-public"):
        fetcher.fetch_page("https://shop.example.com/old", CFG)
    assert [host for host, _ in web.requests] == ["shop.example.com"]


@pytest.mark.parametrize(
    "location",
    [
        "http://shop.example.com/new",  # downgrade to plain http
        "https://shop.example.com:8443/new",  # other port
        "https://user:pw@shop.example.com/new",  # credentials
        "ftp://shop.example.com/new",
        "//evil.example.net/new",  # scheme-relative to another host
        "https://127.0.0.1/new",
    ],
)
def test_unsafe_redirect_targets_are_refused(monkeypatch, location):
    FakeWeb(monkeypatch, {("shop.example.com", "/old"): _redirect(location)})
    with pytest.raises(FetchError, match="Redirect target refused"):
        fetcher.fetch_page("https://shop.example.com/old", CFG)


def test_redirect_loop_is_detected(monkeypatch):
    FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/a"): _redirect("/b"),
            ("shop.example.com", "/b"): _redirect("/a"),
        },
    )
    with pytest.raises(FetchError, match="Redirect loop"):
        fetcher.fetch_page("https://shop.example.com/a", CFG)


def test_three_redirects_are_allowed_but_four_are_not(monkeypatch):
    chain = {("shop.example.com", f"/{i}"): _redirect(f"/{i + 1}") for i in range(4)}
    chain[("shop.example.com", "/3")] = _page()
    FakeWeb(monkeypatch, chain)
    assert fetcher.fetch_page("https://shop.example.com/0", CFG).redirects == 3

    longer = {("shop.example.com", f"/{i}"): _redirect(f"/{i + 1}") for i in range(5)}
    longer[("shop.example.com", "/4")] = _page()
    FakeWeb(monkeypatch, longer)
    with pytest.raises(FetchError, match="Too many redirects"):
        fetcher.fetch_page("https://shop.example.com/0", CFG)


@pytest.mark.parametrize(
    "location",
    [None, "", "/new\r\nSet-Cookie: x=1", "/new\x00", "/" + "a" * 3000],
)
def test_missing_or_malformed_location_is_refused(monkeypatch, location):
    FakeWeb(monkeypatch, {("shop.example.com", "/old"): (302, location, b"")})
    with pytest.raises(FetchError, match="Redirect"):
        fetcher.fetch_page("https://shop.example.com/old", CFG)


@pytest.mark.parametrize("status", [300, 304, 404, 500])
def test_other_statuses_are_not_followed(monkeypatch, status):
    FakeWeb(monkeypatch, {("shop.example.com", "/p"): (status, "/other", b"")})
    with pytest.raises(FetchError):
        fetcher.fetch_page("https://shop.example.com/p", CFG)


def test_price_reading_reports_the_final_url_only_after_a_redirect(monkeypatch):
    FakeWeb(
        monkeypatch,
        {
            ("shop.example.com", "/old"): _redirect("/new"),
            ("shop.example.com", "/new"): _page(),
        },
    )
    moved = fetcher.fetch_price("https://shop.example.com/old", "span.price", CFG)
    assert (moved.price_pence, moved.final_url) == (
        1234,
        "https://shop.example.com/new",
    )
    direct = fetcher.fetch_price("https://shop.example.com/new", "span.price", CFG)
    assert direct.final_url is None


# Changing the stored URL


@contextmanager
def _fake_cursor():
    yield MagicMock()


@contextmanager
def _service_patches(product=None, duplicate=False):
    with (
        patch("moneytrack.prices.service.get_cursor", side_effect=_fake_cursor),
        patch("moneytrack.prices.service.repository") as repo,
        patch("moneytrack.prices.service.audit") as audit_mock,
        patch(
            "moneytrack.prices.service.load_fetch_config",
            return_value=CFG,
        ),
    ):
        repo.get_product.return_value = product
        if duplicate:
            from mysql.connector import errors

            repo.update_url.side_effect = errors.IntegrityError(msg="dup", errno=1062)
        yield repo, audit_mock


def test_set_url_updates_and_audits_the_host_only():
    with _service_patches({"id": 3}) as (repo, audit_mock):
        url = prices.set_url(
            EDITOR, "Kettle", "https://shop.example.com/new?token=secret"
        )
    assert url == "https://shop.example.com/new?token=secret"
    repo.update_url.assert_called_once()
    detail = audit_mock.record.call_args.args[3]
    assert detail == {"name": "Kettle", "host": "shop.example.com"}
    assert "token" not in str(audit_mock.record.call_args)


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com/x",
        "https://evil.example.net/x",
        "https://shop.example.com:99/x",
    ],
)
def test_set_url_applies_the_same_rules_as_a_new_product(url):
    with _service_patches({"id": 3}) as (repo, _), pytest.raises(FetchError):
        prices.set_url(EDITOR, "Kettle", url)
    repo.update_url.assert_not_called()


def test_set_url_unknown_product_and_duplicate_and_permission():
    with _service_patches(None), pytest.raises(NotFoundError):
        prices.set_url(EDITOR, "Missing", "https://shop.example.com/x")
    with _service_patches({"id": 3}, duplicate=True), pytest.raises(DuplicateError):
        prices.set_url(EDITOR, "Kettle", "https://shop.example.com/x")
    with pytest.raises(PermissionDeniedError):
        prices.set_url(VIEWER, "Kettle", "https://shop.example.com/x")
