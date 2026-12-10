"""Send alert emails over TLS only, using the standard library."""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from moneytrack.config import SmtpConfig
from moneytrack.errors import MailError

TIMEOUT_SECONDS = 15
_FORBIDDEN = ("\r", "\n", "\x00")


def _header(value: str, label: str) -> str:
    """Refuse header values that could inject extra headers or recipients."""
    if any(char in value for char in _FORBIDDEN):
        raise MailError(f"{label} contains a line break")
    return value


def build_message(cfg: SmtpConfig, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = _header(subject, "Subject")
    message["From"] = _header(cfg.sender, "Sender")
    message["To"] = _header(cfg.recipient, "Recipient")
    message.set_content(body)
    return message


def send(cfg: SmtpConfig, message: EmailMessage) -> None:
    """Deliver ``message``. The connection is encrypted and the certificate verified.

    STARTTLS is required: if the server does not offer it, sending fails rather than
    falling back to plain text.
    """
    context = ssl.create_default_context()  # verifies certificate and host name
    try:
        if cfg.security == "ssl":
            with smtplib.SMTP_SSL(
                cfg.host, cfg.port, context=context, timeout=TIMEOUT_SECONDS
            ) as smtp:
                _deliver(smtp, cfg, message)
        else:
            with smtplib.SMTP(cfg.host, cfg.port, timeout=TIMEOUT_SECONDS) as smtp:
                smtp.starttls(context=context)
                _deliver(smtp, cfg, message)
    except (smtplib.SMTPException, OSError) as exc:
        # The cause is chained for logs. Its text can name the server, never the password.
        raise MailError("Could not send the alert email") from exc


def _deliver(smtp: smtplib.SMTP, cfg: SmtpConfig, message: EmailMessage) -> None:
    if cfg.username is not None and cfg.password is not None:
        smtp.login(cfg.username, cfg.password)
    smtp.send_message(message)
