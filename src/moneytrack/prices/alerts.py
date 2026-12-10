"""Decide when to alert and what the alert says. Pure functions, no I/O."""

from __future__ import annotations

from email.message import EmailMessage

from moneytrack.config import SmtpConfig
from moneytrack.mailer import build_message
from moneytrack.money import format_pence


def should_alert(
    price_pence: int,
    previous_pence: int | None,
    target_pence: int | None,
    last_alert_pence: int | None,
) -> bool:
    """Alert on a target hit or a drop, once per distinct price."""
    interesting = (target_pence is not None and price_pence <= target_pence) or (
        previous_pence is not None and price_pence < previous_pence
    )
    return interesting and price_pence != last_alert_pence


def build_alert(
    cfg: SmtpConfig,
    name: str,
    price_pence: int,
    previous_pence: int | None,
    target_pence: int | None,
) -> EmailMessage:
    """Build the email. It names the product and prices only: no URL, no tokens."""
    lines = [f"{name} is now {format_pence(price_pence)}."]
    if previous_pence is not None:
        lines.append(f"Previous price: {format_pence(previous_pence)}.")
    if target_pence is not None:
        reached = "reached" if price_pence <= target_pence else "not reached"
        lines.append(f"Your target of {format_pence(target_pence)} is {reached}.")
    return build_message(
        cfg, f"MoneyTrack: {name} is now {format_pence(price_pence)}", "\n".join(lines)
    )
