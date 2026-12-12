"""Tests for IP pinning in the price fetcher (DNS rebinding defence)."""

from __future__ import annotations

import http.server
import shutil
import socket
import ssl
import subprocess  # noqa: S404
import threading

import pytest
import requests

from moneytrack.config import FetchConfig
from moneytrack.errors import FetchError
from moneytrack.prices import fetcher

HOST = "shop.example.com"
HTML = b'<span class="price">GBP 12.34</span>'


import ssl
import sys


class _QuietHTTPServer(http.server.HTTPServer):
    """Test server that stays silent on expected client-side TLS aborts."""

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError)):
            return
        super().handle_error(request, client_address)

def _cfg() -> FetchConfig:
    return FetchConfig(frozenset({HOST}), 5, 100_000, "test")


def _info(address: str):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (address, 443))


def _response(status: int = 200, body: bytes = HTML) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body  # noqa: SLF001
    response._content_consumed = True  # noqa: SLF001
    return response


def test_second_dns_answer_is_never_used(monkeypatch):
    """A resolver that turns private on the second lookup cannot redirect us."""
    lookups: list[str] = []

    def rebinding_resolver(host, *args, **kwargs):
        lookups.append(host)
        return [_info("8.8.8.8")] if len(lookups) == 1 else [_info("10.0.0.5")]

    seen: dict[str, object] = {}

    def fake_send(self, request, **kwargs):
        seen["url"] = request.url
        seen["host_header"] = request.headers["Host"]
        seen["sni"] = self.poolmanager.connection_pool_kw["server_hostname"]
        seen["assert_hostname"] = self.poolmanager.connection_pool_kw["assert_hostname"]
        return _response()

    monkeypatch.setattr(fetcher.socket, "getaddrinfo", rebinding_resolver)
    monkeypatch.setattr(fetcher.PinnedHTTPSAdapter, "send", fake_send)

    html = fetcher.fetch_html(f"https://{HOST}/kettle?id=7", _cfg())

    assert html == HTML.decode()
    assert lookups == [HOST]  # resolved exactly once
    assert seen["url"] == "https://8.8.8.8/kettle?id=7"
    assert seen["host_header"] == HOST
    assert seen["sni"] == HOST
    assert seen["assert_hostname"] == HOST


def test_mixed_public_and_private_answers_are_refused(monkeypatch):
    monkeypatch.setattr(
        fetcher.socket,
        "getaddrinfo",
        lambda *a, **k: [_info("8.8.8.8"), _info("192.168.1.10")],
    )
    with pytest.raises(FetchError, match="non-public"):
        fetcher.fetch_html(f"https://{HOST}/p", _cfg())


def test_falls_back_to_the_next_checked_address(monkeypatch):
    monkeypatch.setattr(
        fetcher.socket,
        "getaddrinfo",
        lambda *a, **k: [_info("8.8.8.8"), _info("8.8.4.4")],
    )
    tried: list[str] = []

    def fake_send(self, request, **kwargs):
        tried.append(request.url)
        if "8.8.8.8" in request.url:
            raise requests.ConnectionError("refused")
        return _response()

    monkeypatch.setattr(fetcher.PinnedHTTPSAdapter, "send", fake_send)
    assert fetcher.fetch_html(f"https://{HOST}/p", _cfg()) == HTML.decode()
    assert tried == ["https://8.8.8.8/p", "https://8.8.4.4/p"]


def test_failure_on_every_address_raises_fetch_error(monkeypatch):
    monkeypatch.setattr(
        fetcher.socket, "getaddrinfo", lambda *a, **k: [_info("8.8.8.8")]
    )

    def fake_send(self, request, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(fetcher.PinnedHTTPSAdapter, "send", fake_send)
    with pytest.raises(FetchError, match="Request failed"):
        fetcher.fetch_html(f"https://{HOST}/p", _cfg())


def test_unexpected_status_is_reported(monkeypatch):
    monkeypatch.setattr(
        fetcher.socket, "getaddrinfo", lambda *a, **k: [_info("8.8.8.8")]
    )
    monkeypatch.setattr(
        fetcher.PinnedHTTPSAdapter, "send", lambda self, request, **kw: _response(500)
    )
    with pytest.raises(FetchError, match="HTTP status 500"):
        fetcher.fetch_html(f"https://{HOST}/p", _cfg())


@pytest.mark.parametrize(
    ("url", "address", "expected"),
    [
        (f"https://{HOST}/p?id=1", "8.8.8.8", "https://8.8.8.8/p?id=1"),
        (f"https://{HOST}", "8.8.8.8", "https://8.8.8.8/"),
        (
            f"https://{HOST}/a/b",
            "2001:4860:4860::8888",
            "https://[2001:4860:4860::8888]/a/b",
        ),
    ],
)
def test_pinned_url(url, address, expected):
    assert fetcher._pinned_url(url, address) == expected


# A real TLS handshake against a local server proves that the certificate is checked
# against the hostname, not against the pinned IP address.

pytestmark_tls = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl is not installed"
)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/moved"):
            self.send_response(301)
            self.send_header("Location", "/target?id=1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(HTML)))
        self.end_headers()
        self.wfile.write(HTML)

    def log_message(self, *args):
        pass


@pytest.fixture
def tls_server(tmp_path):
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    openssl = shutil.which("openssl")
    subprocess.run(  # noqa: S603
        [
            str(openssl),
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            f"/CN={HOST}",
            "-addext",
            f"subjectAltName=DNS:{HOST}",
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = _QuietHTTPServer(("127.0.0.1", 0), _Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], str(cert)
    server.shutdown()
    server.server_close()


@pytestmark_tls
def test_tls_is_verified_against_the_hostname(tls_server):
    port, cert = tls_server
    html = fetcher._download(
        f"https://{HOST}/p", HOST, "127.0.0.1", _cfg(), port=port, ca_bundle=cert
    )
    assert html == HTML.decode()


@pytestmark_tls
def test_certificate_for_another_hostname_is_rejected(tls_server):
    port, cert = tls_server
    with pytest.raises(requests.exceptions.SSLError):
        fetcher._download(
            "https://other.example.com/p",
            "other.example.com",
            "127.0.0.1",
            _cfg(),
            port=port,
            ca_bundle=cert,
        )


@pytestmark_tls
def test_a_real_redirect_is_reported_not_followed(tls_server):
    port, cert = tls_server
    status, location, body = fetcher._request_once(
        f"https://{HOST}/moved", HOST, "127.0.0.1", _cfg(), port=port, ca_bundle=cert
    )
    assert (status, location, body) == (301, "/target?id=1", "")
