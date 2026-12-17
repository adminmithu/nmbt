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


_VIET_CHARS = set("ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ")
_LATIN_LANG_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("FR", ("votre", "pour", "partager", "sécurité", "veuillez", "réinitialiser", "compte", "utiliser", "ne le", "jamais")),
    ("ES", ("código", "codigo", "compartas", "nadie", "verificación", "seguridad", "cuenta", "ingresa", "válido", "para")),
    ("PT", ("código", "codigo", "não", "compartilhe", "ninguém", "verificação", "segurança", "conta", "digite", "seu")),
    ("IT", ("codice", "condividere", "nessuno", "verifica", "sicurezza", "inserisci", "tuo", "per")),
    ("DE", ("bestätigungscode", "sicherheitscode", "nicht", "teilen", "ihr", "dein", "für", "konto")),
    ("ID", ("kode", "verifikasi", "jangan", "berikan", "siapapun", "rahasia", "untuk", "akun", "masukkan", "anda")),
    ("TR", ("doğrulama", "kodunuz", "kimseyle", "paylaşmayın", "şifre", "için", "güvenlik")),
    ("NL", ("verificatiecode", "deel", "niemand", "beveiligingscode", "uw")),
    ("PL", ("twój", "nikomu", "udostępniaj", "weryfikacyjny")),
    ("SW", ("msimbo", "wako", "usimpe", "yeyote", "thibitisha")),
)


def detect_sms_language(message: str) -> str:
    """Detect the language tag (e.g. EN, AR, FR, ES, RU, BN, VI) from the full SMS body."""
    text = str(message or "").strip()
    if not text:
        return "EN"

    for ch in text:
        cp = ord(ch)
        if 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F:
            if any(c in text for c in "پچژگ"):
                return "FA"
            if any(c in text for c in "ٹڈڑںےہ"):
                return "UR"
            return "AR"
        if 0x0980 <= cp <= 0x09FF:
            return "BN"
        if 0x0900 <= cp <= 0x097F:
            return "HI"
        if 0x0400 <= cp <= 0x04FF:
            if any(c in text.lower() for c in "єіїґ"):
                return "UK"
            return "RU"
        if 0x4E00 <= cp <= 0x9FFF:
            return "ZH"
        if 0x3040 <= cp <= 0x30FF:
            return "JA"
        if 0xAC00 <= cp <= 0xD7AF:
            return "KO"
        if 0x0E00 <= cp <= 0x0E7F:
            return "TH"
        if 0x0370 <= cp <= 0x03FF:
            return "EL"
        if 0x0590 <= cp <= 0x05FF:
            return "HE"
        if 0x1200 <= cp <= 0x137F:
            return "AM"
        if 0x1000 <= cp <= 0x109F:
            return "MY"
        if 0x1780 <= cp <= 0x17FF:
            return "KM"

    if sum(1 for c in text if c in _VIET_CHARS) >= 2:
        return "VI"

    low = text.lower()
    words = set(re.findall(r"[a-zA-ZÀ-ÿ]+", low))
    best_lang = "EN"
    best_hits = 0
    for lang, kws in _LATIN_LANG_KEYWORDS:
        hits = sum(1 for kw in kws if (kw in words if " " not in kw else kw in low))
        if hits > best_hits:
            best_hits = hits
            best_lang = lang
    return best_lang if best_hits >= 2 else "EN"


def _esc(value: Any, default: str = "-") -> str:
    if value is None or value == "":
        return default
    return html.escape(str(value).replace("\x1b", ""))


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
    lang_tag = detect_sms_language(raw_msg)
    otp_display = f"<code>{_esc(otp)}</code>" if otp else "<i>See message</i>"

    text = "\n".join([
        "╔══════════════════════╗",
        f"  📩 <b>{_esc(source)} OTP RECEIVED</b>",
        "╚══════════════════════╝",
        "",
        f"📞 {flag} <code>{_esc(masked)}</code>",
        f"💬 <b>Language:</b> #{lang_tag}",
        f"🌍 <b>Country:</b> {_esc(country_disp)}",
        f"🔐 <b>OTP:</b> {otp_display}",
        "",
        "──────────────────────",
    ])
    return text, otp


def circled_code_count(count: int) -> str:
    """Return a circled counter like ❶ ❷ ❸ … for the Nth code on a number."""
    if count < 1:
        return ""
    if count <= 10:  # ❶-❿
        return chr(0x2775 + count)
    if count <= 20:  # ⓫-⓴
        return chr(0x24EA + count - 10)
    return f"({count})"


def format_user_otp_message(
    payload: dict[str, Any], code_count: int | None = None
) -> tuple[str, str | None]:
    """Format an incoming SMS for the user's private bot inbox (flag + number + copy OTP button).

    code_count is how many codes this number has received for this user so
    far (1 for the first); it is shown as a circled counter after the number,
    e.g. "📱 🇳🇬 +2347012345678 ❶", then ❷, ❸, … for later codes.
    """
    data = payload.get("data") or payload
    number = str(data.get("number") or "").strip().lstrip("+")
    range_name = str(data.get("range_name") or "")
    raw_msg = str(data.get("message") or "")
    otp = extract_otp(raw_msg)
    flag, _ = format_country_with_flag(range_name, number)

    num_display = f"+{number}" if number else "-"
    counter = circled_code_count(code_count) if code_count else ""
    suffix = f" {counter}" if counter else ""
    if otp:
        return f"📱 {flag} <code>{_esc(num_display)}</code>{suffix}", otp
    return f"📱 {flag} <code>{_esc(num_display)}</code>{suffix}\n<pre>{_esc(raw_msg)}</pre>", None


def generate_synthetic_radar_sms(
    template: str,
    recent_codes: OrderedDict[str, None] | None = None,
    max_recent: int = 2000,
) -> str:
    """Replace each '*' in a radar SMS template with a random digit."""
    raw = str(template or "-")
    if "*" not in raw:
        return raw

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

    return filled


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
    lang_tag = detect_sms_language(demo_sms)

    text = "\n".join([
        "╔══════════════════════╗",
        f"  📩 <b>{_esc(service)} OTP RECEIVED</b>",
        "╚══════════════════════╝",
        "",
        f"📞 {flag} <code>{_esc(masked_num)}</code>",
        f"💬 <b>Language:</b> #{lang_tag}",
        f"🌍 <b>Country:</b> {_esc(country_disp)}",
        f"📩 <b>SMS:</b>\n<pre>{_esc(demo_sms)}</pre>",
        "──────────────────────",
    ])
    return text, (demo_otp or "")
