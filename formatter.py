"""Format OTP messages for Telegram user inbox and public OTP Group."""

from __future__ import annotations

from collections import OrderedDict
import html
import re
import secrets
from typing import Any

from mk_catalog import format_country_with_flag

# Matches common OTP formats like 123456, 1234, G-482913, 123-456, or 123 456
_OTP_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,3}-)?\d{4,8}(?:-\d{3,4})?(?![A-Za-z0-9])"
)
_SPACED_OTP_PATTERN = re.compile(r"(?<!\d)(\d{3})\s(\d{3})(?!\d)")


def extract_otp(message: str) -> str | None:
    """Return the first likely OTP/verification code from an SMS body."""
    if not message:
        return None
    match = _OTP_PATTERN.search(message)
    if match:
        return match.group(0)
    spaced = _SPACED_OTP_PATTERN.search(message)
    if spaced:
        return f"{spaced.group(1)}{spaced.group(2)}"
    return None


def _esc(value: Any, default: str = "-") -> str:
    if value is None or value == "":
        return default
    return html.escape(str(value))


def mask_phone_number(number: str) -> str:
    """Mask middle digits for public OTP group display (e.g. +2347XXXX6111)."""
    digits = str(number or "").strip().lstrip("+")
    if len(digits) <= 6:
        return f"+{digits}" if digits else "-"
    if len(digits) <= 8:
        return f"+{digits[:2]}XXXX{digits[-2:]}"
    return f"+{digits[:4]}XXXX{digits[-4:]}"


def format_otp_group_message(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Format an incoming SMS into the public OTP Group card and return (text, otp)."""
    data = payload.get("data") or payload
    source = str(data.get("source") or "Service")
    number = str(data.get("number") or "")
    range_name = str(data.get("range_name") or "Unknown")
    raw_msg = str(data.get("message") or "")
    otp = extract_otp(raw_msg)

    masked = mask_phone_number(number)
    flag, country_disp = format_country_with_flag(range_name, number)
    otp_display = f"<code>{_esc(otp)}</code>" if otp else "<i>See message</i>"

    text = "\n".join([
        "╔══════════════════════╗",
        f"  📩 <b>{_esc(source)} OTP RECEIVED</b>",
        "╚══════════════════════╝",
        "",
        f"📞 {flag} <code>{_esc(masked)}</code>",
        "💬 <b>Language:</b> #EN",
        f"🌍 <b>Country:</b> {_esc(country_disp)}",
        f"🔐 <b>OTP:</b> {otp_display}",
        "",
        "──────────────────────",
    ])
    return text, otp


def format_user_otp_message(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Format an incoming SMS for the user's private bot inbox (flag + number + copy OTP button)."""
    data = payload.get("data") or payload
    number = str(data.get("number") or "").strip().lstrip("+")
    range_name = str(data.get("range_name") or "")
    raw_msg = str(data.get("message") or "")
    otp = extract_otp(raw_msg)
    flag, _ = format_country_with_flag(range_name, number)

    num_display = f"+{number}" if number else "-"
    if otp:
        return f"📱 {flag} <code>{_esc(num_display)}</code>", otp
    return f"📱 {flag} <code>{_esc(num_display)}</code>\n<pre>{_esc(raw_msg)}</pre>", None


def generate_synthetic_radar_sms(
    template: str,
    recent_codes: OrderedDict[str, None] | None = None,
    max_recent: int = 2000,
) -> str:
    """Replace each '*' in a radar SMS template with a random digit and prefix [DEMO]."""
    raw = str(template or "-")
    if "*" not in raw:
        return raw if raw.lstrip().startswith("[DEMO]") else f"[DEMO] {raw}"

    def _fill_once() -> tuple[str, str]:
        digits: list[str] = []
        out: list[str] = []
        for ch in raw:
            if ch == "*":
                d = str(secrets.randbelow(10))
                digits.append(d)
                out.append(d)
            else:
                out.append(ch)
        return "".join(out), "".join(digits)

    filled, code_sig = _fill_once()
    if recent_codes is not None:
        for _ in range(25):
            if code_sig not in recent_codes:
                break
            filled, code_sig = _fill_once()
        recent_codes[code_sig] = None
        while len(recent_codes) > max_recent:
            recent_codes.popitem(last=False)

    return filled if filled.lstrip().startswith("[DEMO]") else f"[DEMO] {filled}"


_KNOWN_PLATFORMS: tuple[str, ...] = (
    "Threads", "Facebook", "Instagram", "WhatsApp", "Telegram",
    "Google", "Gmail", "TikTok", "Discord", "Microsoft",
    "Twitter", "PayPal", "Apple", "Amazon", "LinkedIn",
    "Snapchat", "Viber", "Imo", "Uber", "Netflix", "Spotify", "Binance",
)
_GENERIC_SENDERS = {"", "sms", "otp", "verify", "auth", "code", "info", "notice", "alert", "service"}


def _infer_radar_service(item: dict[str, Any], sms_text: str) -> str:
    raw_svc = str(
        item.get("service") or item.get("platform") or item.get("app")
        or item.get("source") or item.get("sender") or ""
    ).strip()
    if raw_svc and raw_svc.lower() not in _GENERIC_SENDERS:
        return raw_svc
    low_sms = sms_text.lower()
    for plat in _KNOWN_PLATFORMS:
        if re.search(rf"\b{re.escape(plat.lower())}\b", low_sms):
            return plat
    return raw_svc or "SMS"


def format_radar_feed_message(
    item: dict[str, Any],
    recent_codes: OrderedDict[str, None] | None = None,
) -> tuple[str, str]:
    """Format a live /radar item using the exact OTP Group card layout (real masked data)."""
    country = str(item.get("country") or "Unknown").strip()
    rng = str(item.get("range") or item.get("range_code") or item.get("range_name") or "-").strip()
    sms_text = str(item.get("message") or item.get("full_sms") or item.get("sms") or "-").strip()
    service = _infer_radar_service(item, sms_text)
    num = str(item.get("number") or item.get("masked_number") or rng).strip()

    demo_sms = generate_synthetic_radar_sms(sms_text, recent_codes=recent_codes)
    demo_otp = extract_otp(demo_sms.replace("[DEMO]", "", 1).strip())
    masked_num = mask_phone_number(num) if any(ch.isdigit() for ch in num) else num
    flag, country_disp = format_country_with_flag(country, num or rng)

    text = "\n".join([
        "╔══════════════════════╗",
        f"  📩 <b>{_esc(service)} OTP RECEIVED</b>",
        "╚══════════════════════╝",
        "",
        f"📞 {flag} <code>{_esc(masked_num)}</code>",
        "💬 <b>Language:</b> #EN",
        f"🌍 <b>Country:</b> {_esc(country_disp)}",
        f"📩 <b>SMS:</b>\n<pre>{_esc(demo_sms)}</pre>",
        "──────────────────────",
    ])
    return text, (demo_otp or "")
