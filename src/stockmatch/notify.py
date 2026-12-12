"""A short plain-text summary of a run, and sending it to Telegram."""

from __future__ import annotations

import re
from decimal import Decimal

from .models import Result, Status
from .report import summarize
from .tables import InputError
from .transport import SecureHTTP

TELEGRAM_URL = "https://api.telegram.org"
_TOKEN = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$")
_CHAT = re.compile(r"^(-?\d{1,20}|@[A-Za-z0-9_]{5,32})$")


def _rub(value: Decimal) -> str:
    return f"{value:,.0f}".replace(",", " ") + " ₽"


def summary_text(result: Result, label: str = "stockmatch") -> str:
    """Plain text (no markup, so names from files cannot inject formatting or links)."""
    lines = [label]
    for item in summarize(result):
        c = item.counts
        problems = c[Status.SHORTAGE] + c[Status.SURPLUS] + c[Status.MISSING_IN_CHANNEL]
        lines.append(f"{item.channel.label}: {problems} differences, shortage "
                     f"{_rub(item.amount_short)}, surplus {_rub(item.amount_over)}, "
                     f"not listed {_rub(item.amount_missing)}, review {c[Status.REVIEW]}")
    worst = sorted((ln for ln in result.lines
                    if ln.status is Status.SHORTAGE and ln.amount is not None),
                   key=lambda ln: ln.amount)[:5]
    if worst:
        lines.append("Largest shortages:")
        for ln in worst:
            lines.append(f"- {ln.name[:60]} ({ln.sku or ln.barcode}), {ln.channel.label}: "
                         f"{ln.onec_qty} → {ln.channel_qty}, {_rub(-ln.amount)}")
    for warning in result.warnings[:3]:
        lines.append(f"! {warning[:200]}")
    return "\n".join(lines)[:4000]  # Telegram's limit is 4096


def send_telegram(token: str, chat_id: str, text: str, *, base_url: str = TELEGRAM_URL) -> None:
    if not _TOKEN.match(token or ""):
        raise InputError("STOCKMATCH_TELEGRAM_TOKEN does not look like a bot token "
                         "(123456789:AA...) from @BotFather")
    if not _CHAT.match(chat_id or ""):
        raise InputError("telegram_chat must be a chat id (-100123...) or @channel")
    # The token sits in the URL path, so SecureHTTP's messages never print the URL.
    answer = SecureHTTP(base_url, "Telegram").call(
        "POST", f"/bot{token}/sendMessage",
        body={"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
    if not (isinstance(answer, dict) and answer.get("ok")):
        raise InputError("Telegram did not accept the message")
