"""Tests for TLS email alerts. A fake SMTP class stands in for the network."""

from __future__ import annotations

import smtplib
import ssl
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from moneytrack import config, mailer
from moneytrack.config import FetchConfig, SmtpConfig
from moneytrack.errors import MailError
from moneytrack.prices import alerts
from moneytrack.prices import service as prices
from moneytrack.prices.fetcher import PriceReading
from moneytrack.security import Principal, Role

EDITOR = Principal("alice", Role.EDITOR)


def _cfg(**overrides):
    values = {
        "host": "smtp.example.com",
        "port": 587,
        "username": "mailer",
        "password": "mail-secret-value",
        "sender": "tracker@example.com",
        "recipient": "me@example.com",
        "security": "starttls",
    }
    values.update(overrides)
    return SmtpConfig(**values)


# Configuration


def _env(monkeypatch, **values):
    for key in (
        "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USERNAME",
        "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO",
    ):  # fmt: skip
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_alerts_are_off_without_smtp_host(monkeypatch):
    _env(monkeypatch)
    assert config.load_smtp_config() is None


def test_valid_smtp_config_and_default_ports(monkeypatch):
    _env(
        monkeypatch,
        SMTP_HOST="smtp.example.com",
        SMTP_FROM="a@example.com",
        SMTP_TO="b@example.com",
    )
    assert config.load_smtp_config().port == 587
    monkeypatch.setenv("SMTP_SECURITY", "ssl")
    assert config.load_smtp_config().port == 465


@pytest.mark.parametrize(
    "bad",
    [
        {"SMTP_SECURITY": "none"},
        {"SMTP_USERNAME": "user"},  # username without password
        {"SMTP_FROM": "not-an-address"},
        {"SMTP_TO": "me@example.com\r\nBcc: evil@example.net"},
        {"SMTP_PORT": "99999"},
    ],
)
def test_invalid_smtp_config_rejected(monkeypatch, bad):
    values = {
        "SMTP_HOST": "smtp.example.com",
        "SMTP_FROM": "a@example.com",
        "SMTP_TO": "b@example.com",
    }
    _env(monkeypatch, **{**values, **bad})
    with pytest.raises(config.ConfigError):
        config.load_smtp_config()


def test_smtp_password_not_in_repr():
    assert "mail-secret-value" not in repr(_cfg())


# Message building and header injection


def test_message_headers_and_body():
    message = mailer.build_message(_cfg(), "Price drop", "Body text")
    assert (message["From"], message["To"], message["Subject"]) == (
        "tracker@example.com", "me@example.com", "Price drop",
    )  # fmt: skip
    assert message.get_content().strip() == "Body text"


@pytest.mark.parametrize(
    "subject", ["Hi\r\nBcc: evil@example.net", "Hi\nX: y", "Hi\x00"]
)
def test_header_injection_in_subject_refused(subject):
    with pytest.raises(MailError, match="line break"):
        mailer.build_message(_cfg(), subject, "body")


def test_header_injection_in_recipient_refused():
    with pytest.raises(MailError):
        mailer.build_message(_cfg(recipient="a@b.com\r\nBcc: x@y.com"), "s", "b")


# Sending: TLS is mandatory and certificates are verified


class FakeSMTP:
    """Records calls. Class attributes configure failures."""

    instances: list[FakeSMTP] = []
    starttls_error: Exception | None = None
    login_error: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):
        self.calls: list[str] = []
        self.context = context
        self.host, self.port = host, port
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append("starttls")
        self.context = context
        if FakeSMTP.starttls_error:
            raise FakeSMTP.starttls_error

    def login(self, user, password):
        self.calls.append("login")
        if FakeSMTP.login_error:
            raise FakeSMTP.login_error

    def send_message(self, message):
        self.calls.append("send_message")


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.starttls_error = None
    FakeSMTP.login_error = None
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def test_starttls_then_login_then_send_with_verifying_context(fake_smtp):
    mailer.send(_cfg(), mailer.build_message(_cfg(), "s", "b"))
    smtp = fake_smtp.instances[0]
    assert smtp.calls == ["starttls", "login", "send_message"]
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED
    assert smtp.context.check_hostname is True


def test_implicit_tls_mode_uses_smtps(fake_smtp):
    cfg = _cfg(security="ssl", port=465)
    mailer.send(cfg, mailer.build_message(cfg, "s", "b"))
    smtp = fake_smtp.instances[0]
    assert smtp.calls == ["login", "send_message"]
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED


def test_no_starttls_support_means_no_plaintext_fallback(fake_smtp):
    fake_smtp.starttls_error = smtplib.SMTPNotSupportedError("no STARTTLS")
    with pytest.raises(MailError):
        mailer.send(_cfg(), mailer.build_message(_cfg(), "s", "b"))
    assert "send_message" not in fake_smtp.instances[0].calls
    assert "login" not in fake_smtp.instances[0].calls  # password never sent in clear


def test_login_failure_never_leaks_the_password(fake_smtp):
    fake_smtp.login_error = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    with pytest.raises(MailError) as excinfo:
        mailer.send(_cfg(), mailer.build_message(_cfg(), "s", "b"))
    assert "mail-secret-value" not in str(excinfo.value)
    assert "mail-secret-value" not in repr(excinfo.value)


def test_network_errors_become_mail_errors(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(mailer.smtplib, "SMTP", refuse)
    with pytest.raises(MailError):
        mailer.send(_cfg(), mailer.build_message(_cfg(), "s", "b"))


def test_no_credentials_means_no_login(fake_smtp):
    cfg = _cfg(username=None, password=None)
    mailer.send(cfg, mailer.build_message(cfg, "s", "b"))
    assert fake_smtp.instances[0].calls == ["starttls", "send_message"]


# Alert rules


@pytest.mark.parametrize(
    ("price", "previous", "target", "last", "expected"),
    [
        (2400, 3000, 2500, None, True),  # target hit and dropped
        (2400, 2400, 2500, None, True),  # target hit, unchanged since last check
        (2400, 2400, 2500, 2400, False),  # same price already alerted
        (2300, 2400, 2500, 2400, True),  # new lower price
        (2900, 3000, None, None, True),  # drop with no target
        (3100, 3000, 3500, None, True),  # below target even though it rose
        (3100, 3000, 2500, None, False),  # rose, above target
        (3000, None, None, None, False),  # first check, no target
    ],
)
def test_should_alert(price, previous, target, last, expected):
    assert alerts.should_alert(price, previous, target, last) is expected


def test_alert_text_has_name_and_prices_only():
    message = alerts.build_alert(_cfg(), "Kettle", 2400, 3000, 2500)
    text = message["Subject"] + message.get_content()
    assert (
        "Kettle" in text and "£24.00" in text and "£30.00" in text and "£25.00" in text
    )
    assert "http" not in text.lower()


# Service behaviour


FETCH_CFG = FetchConfig(frozenset({"shop.example.com"}), 10, 100_000, "test")


def _product(product_id, name, last_alert=None, target=2500):
    return {
        "id": product_id,
        "name": name,
        "url": f"https://shop.example.com/{name}",
        "css_selector": "span.price",
        "target_price_pence": target,
        "last_alert_pence": last_alert,
    }


@contextmanager
def _run(products, price_by_name, smtp, previous=3000, send=None):
    repo = MagicMock()
    repo.list_products.return_value = products
    repo.latest_price.return_value = previous
    mail_send = send or MagicMock()
    with (
        patch("moneytrack.prices.service.get_cursor", side_effect=lambda: _ctx()),
        patch("moneytrack.prices.service.repository", repo),
        patch("moneytrack.prices.service.audit"),
        patch("moneytrack.prices.service.load_fetch_config", return_value=FETCH_CFG),
        patch("moneytrack.prices.service.load_smtp_config", return_value=smtp),
        patch(
            "moneytrack.prices.service.fetch_price",
            side_effect=lambda url, selector, cfg: PriceReading(
                price_by_name[url.rsplit("/", 1)[1]], None
            ),
        ),
        patch("moneytrack.prices.service.mailer.send", mail_send),
        patch("moneytrack.prices.service.time.sleep"),
    ):
        yield repo, mail_send


@contextmanager
def _ctx():
    yield MagicMock()


def test_alert_is_sent_and_remembered():
    with _run([_product(1, "Kettle")], {"Kettle": 2400}, _cfg()) as (repo, send):
        results = prices.check_prices(EDITOR)
    assert results[0].alert_sent is True
    send.assert_called_once()
    repo.set_last_alert.assert_called_once()
    assert repo.set_last_alert.call_args.args[1:] == (1, 2400)


def test_unchanged_price_is_not_alerted_twice():
    with _run(
        [_product(1, "Kettle", last_alert=2400)],
        {"Kettle": 2400},
        _cfg(),
        previous=2400,
    ) as (repo, send):
        results = prices.check_prices(EDITOR)
    assert results[0].alert_sent is False
    send.assert_not_called()
    repo.set_last_alert.assert_not_called()


def test_price_back_to_normal_resets_the_alert_memory():
    with _run(
        [_product(1, "Kettle", last_alert=2400)],
        {"Kettle": 2900},
        _cfg(),
        previous=2800,
    ) as (repo, send):
        prices.check_prices(EDITOR)
    send.assert_not_called()
    assert repo.set_last_alert.call_args.args[1:] == (1, None)


def test_alerts_do_nothing_when_smtp_is_not_configured():
    with _run([_product(1, "Kettle")], {"Kettle": 2400}, None) as (repo, send):
        results = prices.check_prices(EDITOR)
    assert results[0].target_hit is True and results[0].alert_sent is False
    send.assert_not_called()
    repo.set_last_alert.assert_not_called()


def test_a_failed_email_does_not_stop_other_products_or_get_remembered(caplog):
    outcomes = [MailError("down"), None]

    def flaky_send(cfg, message):
        outcome = outcomes.pop(0)
        if outcome:
            raise outcome

    products = [_product(1, "Kettle"), _product(2, "Toaster")]
    with _run(products, {"Kettle": 2400, "Toaster": 2300}, _cfg(), send=flaky_send) as (
        repo,
        _,
    ):
        results = prices.check_prices(EDITOR)
    assert [r.alert_sent for r in results] == [False, True]
    assert [c.args[1:] for c in repo.set_last_alert.call_args_list] == [(2, 2300)]
    assert "mail-secret-value" not in caplog.text
