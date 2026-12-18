"""Interactive Telegram Bot logic using ReplyKeyboardMarkup only (no inline buttons)."""

from __future__ import annotations

import asyncio
import datetime
import html
import logging
import os
import random
import re
import secrets
import signal
import tempfile
import time
from typing import Any

import httpx

from db import BotDatabase
from mk_catalog import (
    COUNTRY_META,
    DEFAULT_PROVIDER_RATE_BDT,
    MK_CATALOG,
    RANGE_RATES,
    SERVICE_CHOICES,
    country_for_range,
    find_country_by_label,
    flag_for_number,
    format_country_with_flag,
    get_all_services,
    get_countries_for_service,
    get_default_user_rate,
)
from ivas_client import IVASClient, IVASError
from miahsms_client import MiahSMSClient, MiahSMSError
from mk_client import MKNetworkClient, MKNetworkError
from stex_client import DEFAULT_VOLTX_BASE_URL, StexSMSClient, StexSMSError

logger = logging.getLogger("mk-telegram-bot")

_RANGE_BTN_PATTERN = re.compile(r"^(.+?)\s*\(\d+\)$")
_HIDE_BTN_PATTERN = re.compile(r"^[✅🚫]\s+.+?\(([^)]+)\)$")
# "Get Number", "Get Number 5", "Get Number 15" (max 15), "/number 5"
_GET_NUMBER_PATTERN = re.compile(
    r"^(?:𝗚𝗘𝗧\s+𝗡𝗨𝗠𝗕𝗘𝗥|get\s+number|/number)(?:\s+(\d{1,2}))?$",
    re.IGNORECASE,
)
_TRAFFIC_SERVICES = ("Facebook", "Instagram", "Imo", "Discord", "TikTok", "PayPal")
_PICK_SERVICES = SERVICE_CHOICES
_WITHDRAW_METHODS = ("bKash", "Nagad", "Rocket", "Binance")
# The WITHDRAW button appears in the user menu only once the user's balance
# reaches this amount (admins always see it).
WITHDRAW_UNLOCK_BALANCE = 205.0

_FAKE_NAME_POOLS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "🇦🇪 Arabic",
        ("مها", "حبيب", "نور", "سارة", "عمر", "فاطمة", "علي", "ليلى", "أحمد", "مريم", "خالد", "زينب", "يوسف", "هدى"),
        ("حسن", "العتيبي", "المنصور", "الحربي", "الزهراني", "القحطاني", "الشمري", "السيد", "محمود", "إبراهيم", "سالم", "ناصر"),
    ),
    (
        "🇺🇸 English",
        ("Liam", "Olivia", "Noah", "Emma", "Ethan", "Sophia", "Mason", "Ava", "Lucas", "Mia", "James", "Chloe"),
        ("Carter", "Bennett", "Parker", "Brooks", "Hayes", "Foster", "Reed", "Morgan", "Cooper", "Bailey", "Walker", "Price"),
    ),
    (
        "🇫🇷 French",
        ("Lucas", "Camille", "Léo", "Chloé", "Gabriel", "Manon", "Louis", "Léa", "Hugo", "Inès", "Arthur", "Jade"),
        ("Martin", "Bernard", "Dubois", "Moreau", "Laurent", "Simon", "Lefèvre", "Girard", "Roux", "Fournier", "Mercier", "Blanc"),
    ),
    (
        "🇪🇸 Spanish",
        ("Mateo", "Sofía", "Santiago", "Valentina", "Diego", "Lucía", "Alejandro", "Camila", "Daniel", "Valeria", "Hugo", "Paula"),
        ("García", "Rodríguez", "Martínez", "López", "González", "Pérez", "Sánchez", "Ramírez", "Torres", "Flores", "Rivera", "Díaz"),
    ),
    (
        "🇮🇩 Indonesian",
        ("Rizky", "Putri", "Aditya", "Siti", "Dimas", "Aulia", "Fajar", "Nadia", "Bagas", "Dewi", "Ilham", "Rani"),
        ("Pratama", "Saputra", "Wijaya", "Santoso", "Kusuma", "Hidayat", "Nugroho", "Ramadhan", "Siregar", "Setiawan", "Utama", "Lestari"),
    ),
    (
        "🇹🇷 Turkish",
        ("Emre", "Zeynep", "Yusuf", "Elif", "Kerem", "Defne", "Mert", "Aslı", "Can", "Ece", "Burak", "Nehir"),
        ("Yılmaz", "Kaya", "Demir", "Şahin", "Çelik", "Yıldız", "Aydın", "Öztürk", "Arslan", "Doğan", "Koç", "Kurt"),
    ),
    (
        "🇷🇺 Russian",
        ("Алексей", "Анна", "Дмитрий", "Мария", "Иван", "Елена", "Максим", "Ольга", "Сергей", "Наталья", "Артём", "Дарья"),
        ("Иванов", "Смирнов", "Кузнецов", "Попов", "Соколов", "Лебедев", "Козлов", "Новиков", "Морозов", "Волков", "Зайцев", "Павлов"),
    ),
    (
        "🇧🇩 Bengali",
        ("আরিফ", "তানিয়া", "রাফি", "নুসরাত", "সাকিব", "মিম", "তাহমিদ", "সাদিয়া", "নাফিস", "জেরিন", "ইমরান", "ফারহানা"),
        ("আহমেদ", "রহমান", "ইসলাম", "খান", "হোসেন", "চৌধুরী", "মাহমুদ", "হাসান", "করিম", "সরকার", "তালুকদার", "আলী"),
    ),
)


def _build_fake_name_card() -> tuple[str, dict[str, Any]]:
    lang_label, first_pool, last_pool = secrets.choice(_FAKE_NAME_POOLS)
    first_name = secrets.choice(first_pool)
    last_name = secrets.choice(last_pool)
    text = "\n".join([
        "╔══════════════════════╗",
        "  👤 <b>FAKE NAME GENERATOR</b>",
        "╚══════════════════════╝",
        "",
        f"🌐 <b>Language:</b> {html.escape(lang_label)}",
        "👇 <i>Tap the names below to copy instantly</i>",
    ])
    markup = {
        "inline_keyboard": [
            [{"text": f"👤 {first_name}", "copy_text": {"text": first_name}, "style": "primary"}],
            [{"text": f"👤 {last_name}", "copy_text": {"text": last_name}, "style": "primary"}],
            [{"text": "🔄 Change Name", "callback_data": "fake_name_next", "style": "success"}],
        ]
    }
    return text, markup

_TWO_DIGIT_CC = {
    "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44",
    "45", "46", "47", "48", "49", "51", "52", "53", "54", "55", "56", "57", "58",
    "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86", "90", "91",
    "92", "93", "94", "95", "98",
}


def _strip_country_code(number: str) -> str:
    """Remove leading international country code from a phone number."""
    digits = number.strip().lstrip("+")
    if len(digits) <= 7:
        return digits
    if digits[0] in ("1", "7") and len(digits) >= 10:
        return digits[1:]
    if digits[:2] in _TWO_DIGIT_CC and len(digits) >= 9:
        return digits[2:]
    if len(digits) >= 9:
        return digits[3:]
    return digits


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.add(int(part))
    return ids


def user_menu_keyboard(
    is_admin: bool = False, balance: float | None = None
) -> dict[str, Any]:
    """Main user menu. The WITHDRAW button only appears once the user's
    balance reaches WITHDRAW_UNLOCK_BALANCE (205 tk); admins always see it."""
    show_withdraw = is_admin or (
        balance is not None and balance >= WITHDRAW_UNLOCK_BALANCE
    )
    # Live Radar lives in the Admin Panel only (Prime, 2026-12-17).
    if show_withdraw:
        rows = [
            [
                {"text": "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥", "style": "success"},
                {"text": "𝗠𝗬 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", "style": "primary"},
            ],
            [
                {"text": "𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪", "style": "success"},
                {"text": "𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗨𝗠𝗕𝗘𝗥", "style": "primary"},
            ],
            [
                {"text": "𝗙𝗔𝗞𝗘 𝗡𝗔𝗠𝗘", "style": "primary"},
                {"text": "𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "style": "success"},
            ],
        ]
    else:
        rows = [
            [
                {"text": "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥", "style": "success"},
                {"text": "𝗠𝗬 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", "style": "primary"},
            ],
            [
                {"text": "𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗨𝗠𝗕𝗘𝗥", "style": "primary"},
                {"text": "𝗙𝗔𝗞𝗘 𝗡𝗔𝗠𝗘", "style": "primary"},
            ],
            [
                {"text": "𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "style": "success"},
            ],
        ]
    if is_admin:
        rows.append([{"text": "Admin Panel", "style": "danger"}])
    return {
        "keyboard": rows,
        "resize_keyboard": True,
    }


def service_select_keyboard(
    enabled_services: set[str] | None = None,
    dynamic_rows: list[dict[str, Any]] | None = None,
    hidden_services: set[str] | None = None,
) -> dict[str, Any]:
    """User service list: default-hide, only admin-ON services show."""
    enabled = enabled_services or set()
    hidden = hidden_services or set()
    rows: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for svc in get_all_services(dynamic_rows):
        if svc not in enabled or svc in hidden:
            continue
        style = "success" if svc == "All Platforms" else "primary"
        row.append({"text": svc, "style": style})
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "Back to Menu", "style": "danger"}])
    return {"keyboard": rows, "resize_keyboard": True}


def admin_service_select_keyboard(
    enabled_services: set[str],
    dynamic_rows: list[dict[str, Any]] | None = None,
    hidden_services: set[str] | None = None,
) -> dict[str, Any]:
    """Admin pick list: every service, ✅ = ON for users, 🚫 = hidden."""
    hidden = hidden_services or set()
    rows: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for svc in get_all_services(dynamic_rows):
        on = svc in enabled_services and svc not in hidden
        row.append({
            "text": f"{'✅' if on else '🚫'} {svc}",
            "style": "success" if on else "danger",
        })
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([
        {"text": "Back to Admin", "style": "primary"},
        {"text": "Back to Menu", "style": "danger"},
    ])
    return {"keyboard": rows, "resize_keyboard": True}


def service_countries_keyboard(
    service_name: str,
    enabled_ranges: set[str] | None = None,
    hot_ranges: set[str] | None = None,
    dynamic_rows: list[dict[str, Any]] | None = None,
    include_mk: bool = True,
    include_miahsms: bool = False,
    include_stex: bool = False,
    include_voltx: bool = False,
    hidden_ranges: set[str] | None = None,
) -> dict[str, Any]:
    """User country list: default-hide, only admin-ON countries show."""
    enabled = enabled_ranges or set()
    hidden = hidden_ranges or set()
    hot = hot_ranges or set()
    countries = [
        c for c in get_countries_for_service(
            service_name,
            dynamic_rows=dynamic_rows,
            include_mk=include_mk,
            include_voltx=include_voltx,
            include_miahsms=include_miahsms,
            include_stex=include_stex,
        )
        if c.range_code in enabled and c.range_code not in hidden
    ]
    countries.sort(key=lambda c: 0 if (c.range_code in hot or c.country.lower() in hot) else 1)

    rows: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for c in countries:
        is_hot = c.range_code in hot or c.country.lower() in hot
        text = f"{c.label} 🔥" if is_hot else c.label
        row.append({"text": text, "style": "success" if is_hot else "primary"})
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "Back to Menu", "style": "danger"}])
    return {"keyboard": rows, "resize_keyboard": True}


def admin_hide_countries_keyboard(
    service_name: str,
    enabled_ranges: set[str],
    service_enabled: bool,
    dynamic_rows: list[dict[str, Any]] | None = None,
    hidden_ranges: set[str] | None = None,
    include_mk: bool = True,
    include_miahsms: bool = True,
    include_stex: bool = True,
    include_voltx: bool = True,
    ivas_ranges: list[str] | None = None,
) -> dict[str, Any]:
    """Admin ON/OFF list: ✅ = ON for users, 🚫 = hidden (default)."""
    hidden = hidden_ranges or set()
    countries = get_countries_for_service(
        service_name,
        dynamic_rows=dynamic_rows,
        include_mk=include_mk,
        include_voltx=include_voltx,
        include_miahsms=include_miahsms,
        include_stex=include_stex,
    )
    svc_btn = (
        {"text": f"OFF Service ({service_name})", "style": "danger"}
        if service_enabled
        else {"text": f"ON Service ({service_name})", "style": "success"}
    )
    rows: list[list[dict[str, str]]] = [
        [
            {"text": f"OFF All ({service_name})", "style": "danger"},
            {"text": f"ON All ({service_name})", "style": "success"},
        ],
        [svc_btn],
    ]
    items: list[tuple[str, str]] = [(c.label, c.range_code) for c in countries]
    for rng in ivas_ranges or []:
        items.append((f"IVAS {rng}", f"IV:{rng}"))
    row: list[dict[str, str]] = []
    for label, code in items:
        on = code in enabled_ranges and code not in hidden
        row.append({
            "text": f"{'✅' if on else '🚫'} {label} ({code})",
            "style": "success" if on else "danger",
        })
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([
        {"text": "Back to Admin", "style": "primary"},
        {"text": "Back to Menu", "style": "danger"},
    ])
    return {"keyboard": rows, "resize_keyboard": True}


_NUMBER_TIMER_MINUTES = 60


def number_card_inline_keyboard(
    service_name: str,
    numbers: list[str] | str,
    cc_removed: bool = False,
    otp_group_url: str = "",
    country: str = "",
) -> dict[str, Any]:
    num_list = [numbers] if isinstance(numbers, str) else list(numbers)
    cc_btn_text = "ADD CC" if cc_removed else "REMOVE CC"

    keyboard: list[list[dict[str, Any]]] = []
    if len(num_list) == 1:
        keyboard.append([{"text": service_name or "All Platforms", "callback_data": "noop", "style": "success"}])

    for raw_num in num_list:
        clean = str(raw_num).strip().lstrip("+")
        display_num = _strip_country_code(clean) if cc_removed else f"+{clean}"
        copy_val = display_num
        flag, _ = format_country_with_flag(country, clean)
        keyboard.append([{"text": f"{flag} {display_num}", "copy_text": {"text": copy_val}, "style": "primary"}])

    row_change: list[dict[str, Any]] = [
        {"text": "CHANGE NUMBER", "callback_data": "change_same_range", "style": "danger"}
    ]
    if otp_group_url.startswith(("http://", "https://")):
        row_change.append({"text": "OTP GROUP", "url": otp_group_url, "style": "primary"})

    keyboard.append(row_change)
    if _NUMBER_TIMER_MINUTES > 0:
        keyboard.append([
            {"text": f"⏳ Active {_NUMBER_TIMER_MINUTES} min", "callback_data": "noop", "style": "primary"}
        ])
    keyboard.append([
        {"text": cc_btn_text, "callback_data": "toggle_cc", "style": "primary"},
        {"text": "⬅️ BACK", "callback_data": "back_to_menu", "style": "danger"},
    ])
    return {"inline_keyboard": keyboard}


def otp_group_inline_keyboard(otp: str | None, bot_username: str) -> dict[str, Any] | None:
    row: list[dict[str, Any]] = []
    if otp:
        row.append({"text": otp, "copy_text": {"text": otp}, "style": "success"})
    if bot_username:
        row.append({"text": "📞 Get Number", "url": f"https://t.me/{bot_username}", "style": "primary"})
    if not row:
        return None
    return {"inline_keyboard": [row]}


def user_otp_inline_keyboard(otp: str | None, added_tk: float = 0.0) -> dict[str, Any] | None:
    rows: list[list[dict[str, Any]]] = []
    if otp:
        rows.append([{"text": otp, "copy_text": {"text": otp}, "style": "success"}])
    if added_tk > 0:
        amt_str = f"{added_tk:g}" if round(added_tk, 2) == round(added_tk, 1) else f"{added_tk:.2f}"
        rows.append([{"text": f"Added {amt_str} tk", "callback_data": "noop", "style": "primary"}])
    if not rows:
        return None
    return {"inline_keyboard": rows}


def radar_group_inline_keyboard(range_code: str, bot_username: str) -> dict[str, Any] | None:
    row: list[dict[str, Any]] = []
    if range_code and range_code != "-":
        row.append({"text": range_code, "copy_text": {"text": range_code}, "style": "success"})
    if bot_username:
        row.append({"text": "📞 Get Number", "url": f"https://t.me/{bot_username}", "style": "primary"})
    if not row:
        return None
    return {"inline_keyboard": [row]}


def live_traffic_keyboard() -> dict[str, Any]:
    return {
        "keyboard": [
            [
                {"text": "Facebook", "style": "primary"},
                {"text": "Instagram", "style": "primary"},
                {"text": "Imo", "style": "primary"},
            ],
            [
                {"text": "Discord", "style": "primary"},
                {"text": "TikTok", "style": "primary"},
                {"text": "PayPal", "style": "primary"},
            ],
            [
                {"text": "All Services", "style": "success"},
                {"text": "Back to Menu", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
    }


def admin_panel_keyboard(
    maintenance_on: bool = False,
    otp_group_on: bool = True,
    radar_feed_on: bool = True,
    hot_post_on: bool = True,
    dead_guard_on: bool = True,
) -> dict[str, Any]:
    maint_btn = (
        {"text": "Maintenance: ON", "style": "danger"}
        if maintenance_on
        else {"text": "Maintenance: OFF", "style": "success"}
    )
    group_btn = (
        {"text": "OTP Group: ON", "style": "success"}
        if otp_group_on
        else {"text": "OTP Group: OFF", "style": "danger"}
    )
    radar_btn = (
        {"text": "Radar Feed: ON", "style": "success"}
        if radar_feed_on
        else {"text": "Radar Feed: OFF", "style": "danger"}
    )
    hot_btn = (
        {"text": "Hot Post: ON", "style": "success"}
        if hot_post_on
        else {"text": "Hot Post: OFF", "style": "danger"}
    )
    dead_btn = (
        {"text": "Dead Guard: ON", "style": "success"}
        if dead_guard_on
        else {"text": "Dead Guard: OFF", "style": "danger"}
    )
    return {
        "keyboard": [
            [{"text": "Stats", "style": "primary"}, {"text": "Daily OTPs", "style": "primary"}],
            [{"text": "Today Profit", "style": "primary"}, {"text": "Success Rate %", "style": "primary"}],
            [{"text": "Withdraw History", "style": "primary"}, dead_btn],
            [{"text": "Users List", "style": "primary"}, {"text": "Top Users", "style": "primary"}],
            [{"text": "All User IDs", "style": "primary"}, {"text": "User Balance", "style": "success"}],
            [{"text": "Send Message", "style": "success"}, {"text": "Logs", "style": "primary"}],
            [{"text": "Access List", "style": "primary"}, {"text": "Recent SMS", "style": "primary"}],
            [{"text": "Live Radar", "style": "primary"}, {"text": "Prime Whoami", "style": "primary"}],
            [{"text": "Active Orders", "style": "primary"}, {"text": "UserID Lookup", "style": "primary"}],
            [{"text": "Set Limit", "style": "success"}, {"text": "Set Rate", "style": "success"}],
            [{"text": "Global Rate %", "style": "success"}, {"text": "User Rate %", "style": "success"}],
            [{"text": "Min Withdraw", "style": "success"}, {"text": "Withdraw Methods", "style": "primary"}],
            [{"text": "Lucky Code", "style": "success"}, {"text": "Number Timer", "style": "primary"}],
            [{"text": "Reset User PIN", "style": "danger"}, {"text": "API Number", "style": "success"}],
            [{"text": "API Providers", "style": "primary"}, {"text": "Set Notice", "style": "primary"}],
            [{"text": "Broadcast", "style": "success"}, {"text": "Ban / Unban", "style": "danger"}],
            [{"text": "Hide / Show", "style": "primary"}, {"text": "Delete Range", "style": "danger"}],
            [{"text": "Backup DB", "style": "primary"}, {"text": "Full Report", "style": "primary"}],
            [{"text": "Reset Used", "style": "danger"}, {"text": "Clear Available", "style": "danger"}],
            [group_btn, radar_btn, hot_btn],
            [maint_btn, {"text": "Restart Bot", "style": "danger"}],
            [{"text": "Back to Menu", "style": "danger"}],
        ],
        "resize_keyboard": True,
    }


def cancel_keyboard() -> dict[str, Any]:
    return {
        "keyboard": [[{"text": "Cancel", "style": "danger"}]],
        "resize_keyboard": True,
    }


class TelegramBotHandler:
    """Handles Telegram updates with ReplyKeyboard menus for users and admins."""

    def __init__(self, db: BotDatabase, client: httpx.AsyncClient) -> None:
        self.db = db
        self.client = client
        self.mk = MKNetworkClient(client)
        saved_mk_url = self.db.get_setting("mk_api_base_url", "").strip()
        if saved_mk_url:
            self.mk.set_base_url(saved_mk_url)
        self.ivas = IVASClient(client)
        self.miahsms = MiahSMSClient(client)
        self.stex = StexSMSClient(client)
        self.voltx = StexSMSClient(
            client,
            api_key=os.getenv("VOLTX_API_KEY", ""),
            base_url=os.getenv("VOLTX_API_BASE_URL", DEFAULT_VOLTX_BASE_URL),
            origin_url="https://voltxsms.com",
            provider_label="VoltxSMS",
        )
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.admin_ids = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
        self.support_contact = os.getenv("SUPPORT_CONTACT", "@YourSupportUsername").strip()
        self.otp_group_url = os.getenv("OTP_GROUP_URL", "").strip()
        self.force_join_chat_id = (
            os.getenv("FORCE_JOIN_CHAT_ID", "").strip()
            or os.getenv("TELEGRAM_LOG_CHAT_ID", "").strip()
        )
        self.force_join_enabled = os.getenv("FORCE_JOIN_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        self.bot_username = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
        self.mk_api_key = os.getenv("MK_API_KEY", "").strip()
        self.mk_api_base = self.mk.base_url
        global _NUMBER_TIMER_MINUTES
        try:
            _NUMBER_TIMER_MINUTES = int(float(self.db.get_setting("number_timer_minutes", "60") or 60))
        except ValueError:
            _NUMBER_TIMER_MINUTES = 60
        self._user_state: dict[int, str] = {}
        self._tg_group_lock = asyncio.Lock()
        self._tg_group_last = 0.0
        self._user_service: dict[int, str] = {}
        self._user_number_count: dict[int, int] = {}
        self._last_range: dict[int, str] = {}
        self._admin_hide_service: dict[int, str] = {}
        self._apinum: dict[int, dict] = {}
        # API Number: default shob API ON (one-time, admin OFF korle shetai thakbe)
        if self.db.get_setting("api_default_on_v2", "") != "done":
            for _prov in ("mk", "ivas", "miahsms", "stex", "voltx"):
                self.db.set_setting(f"api_{_prov}_number_enabled", "on")
                self.db.set_setting(f"api_{_prov}_console_enabled", "on")
            self.db.set_setting("api_default_on_v2", "done")
        self._user_cc_removed: dict[int, bool] = {}
        self._last_num_action: dict[int, float] = {}
        self._started_at: float = time.monotonic()
        self._dm_target: dict[int, int] = {}
        self._withdraw_method: dict[int, str] = {}
        self._withdraw_amount: dict[int, float] = {}
        self._withdraw_account: dict[int, str] = {}
        self._pin_new: dict[int, str] = {}
        self._flood_tracker: dict[int, list[float]] = {}
        self._traffic_tasks: dict[int, asyncio.Task[None]] = {}
        self._profile_tasks: dict[int, asyncio.Task[None]] = {}
        self._hot_ranges_cache: dict[str, tuple[float, set[str]]] = {}
        self._group_member_cache: dict[int, float] = {}
        self._mk_reserve_sem = asyncio.Semaphore(25)
        self._mk_consecutive_failures: int = 0
        # Maps (admin_chat_id, forwarded_msg_id) -> target_user_id for direct replies
        self._relay_map: dict[tuple[int, int], int] = {}

    async def tg_call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.token:
            return None
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        chat_id = payload.get("chat_id")
        is_group = isinstance(chat_id, int) and chat_id < 0
        try:
            if is_group and method in ("sendMessage", "editMessageText"):
                async with self._tg_group_lock:
                    wait = self._tg_group_last + 1.1 - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait)
                    self._tg_group_last = time.monotonic()
            resp = await self.client.post(url, json=payload, timeout=35.0)
            data = resp.json()
            for _try in range(3):
                if data.get("error_code") != 429:
                    break
                retry_after = int((data.get("parameters") or {}).get("retry_after") or 5)
                logger.warning("Telegram 429, %ss wait kore abar pathacchi", retry_after)
                await asyncio.sleep(min(retry_after + 1, 60))
                resp = await self.client.post(url, json=payload, timeout=35.0)
                data = resp.json()
            if data.get("ok"):
                logger.info("Telegram %s sent ok", method)
            if not data.get("ok"):
                desc = str(data.get("description") or "").lower()
                if "message is not modified" in desc or "message can't be edited" in desc or "query is too old" in desc:
                    logger.debug("Telegram %s skipped: %s", method, data.get("description"))
                else:
                    logger.error("Telegram %s failed: %s", method, data)
            return data
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Telegram %s error: %s", method, exc)
            return None

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        return await self.tg_call("sendMessage", payload)

    async def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self.tg_call("editMessageText", payload)

    async def edit_message_reply_markup(
        self,
        chat_id: int | str,
        message_id: int,
        reply_markup: dict[str, Any],
    ) -> dict[str, Any] | None:
        return await self.tg_call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": reply_markup,
            },
        )

    async def answer_callback(self, callback_id: str, text: str = "", show_alert: bool = False) -> None:
        await self.tg_call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text, "show_alert": show_alert},
        )

    async def send_document(self, chat_id: int | str, file_path: str, caption: str = "") -> bool:
        if not self.token or not os.path.exists(file_path):
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendDocument"
        try:
            with open(file_path, "rb") as fh:
                resp = await self.client.post(
                    url,
                    data={"chat_id": str(chat_id), "caption": caption},
                    files={"document": (os.path.basename(file_path), fh)},
                    timeout=30.0,
                )
            data = resp.json()
            return bool(data.get("ok"))
        except Exception as exc:
            logger.error("sendDocument failed: %s", exc)
            return False

    async def _is_group_member(self, user_id: int) -> bool:
        """Check if user_id is a member of the configured OTP group/channel (cached 5m)."""
        if not self.force_join_enabled or not self.force_join_chat_id:
            return True
        now = time.monotonic()
        cached_ts = self._group_member_cache.get(user_id)
        if cached_ts is not None and (now - cached_ts) < 300.0:
            return True
        res = await self.tg_call(
            "getChatMember",
            {"chat_id": self.force_join_chat_id, "user_id": user_id},
        )
        if not res or not res.get("ok"):
            return False
        member = res.get("result") or {}
        status = member.get("status")
        is_member = status in ("member", "administrator", "creator") or (
            status == "restricted" and bool(member.get("is_member"))
        )
        if is_member:
            self._group_member_cache[user_id] = now
        return is_member

    async def _send_force_join_prompt(self, chat_id: int | str) -> None:
        buttons: list[list[dict[str, Any]]] = []
        if self.otp_group_url.startswith(("http://", "https://")):
            buttons.append([{"text": "📢 Join OTP Group", "url": self.otp_group_url, "style": "primary"}])
        buttons.append([{"text": "✅ I Joined / Verify", "callback_data": "verify_join", "style": "success"}])
        await self.send_message(
            chat_id,
            (
                "🔒 <b>Join Required!</b>\n\n"
                "Please join our <b>OTP Group</b> first to use this bot.\n"
                "After joining, tap <b>✅ I Joined / Verify</b> below."
            ),
            reply_markup={"inline_keyboard": buttons},
        )
    async def _get_hot_ranges(self, service_name: str) -> set[str]:
        now = time.monotonic()
        cached = self._hot_ranges_cache.get(service_name)
        if cached is not None and (now - cached[0]) < 45.0:
            return set(cached[1])

        hot: set[str] = set()
        # Include any ranges currently marked 'excellent' in live dynamic_ranges
        for row in self.db.get_dynamic_ranges():
            if row.get("is_active") and "excellent" in str(row.get("health") or "").lower():
                hot.add(str(row["range_code"]))
        if self._is_mk_enabled():
            q_val = service_name if service_name != "All Platforms" else None
            try:
                radar_data = await self.mk.radar(q=q_val, limit=100, charts=False)
                for it in self._extract_items(radar_data):
                    rng = str(it.get("range") or it.get("range_code") or "").strip()
                    cty = str(it.get("country") or "").strip().lower()
                    if rng:
                        hot.add(rng)
                    if cty:
                        hot.add(cty)
            except MKNetworkError:
                pass
        self._hot_ranges_cache[service_name] = (now, set(hot))
        return hot

    def _check_cooldown(self, user_id: int, seconds: float = 4.0) -> float:
        now = time.monotonic()
        last = self._last_num_action.get(user_id, 0.0)
        rem = seconds - (now - last)
        if rem > 0:
            return rem
        self._last_num_action[user_id] = now
        return 0.0

    def _is_flooding(self, user_id: int, limit: int = 20, window: float = 60.0) -> bool:
        """Hard anti-flood protection: max `limit` actions per `window` seconds per user."""
        now = time.monotonic()
        recent = [t for t in self._flood_tracker.get(user_id, []) if now - t < window]
        if len(recent) >= limit:
            self._flood_tracker[user_id] = recent
            return True
        recent.append(now)
        self._flood_tracker[user_id] = recent
        return False
        task = self._traffic_tasks.pop(user_id, None)
        if task and not task.done():
            task.cancel()

    def _stop_traffic_task(self, user_id: int) -> None:
        task = self._traffic_tasks.pop(user_id, None)
        if task and not task.done():
            task.cancel()

    def _stop_profile_task(self, user_id: int) -> None:
        task = self._profile_tasks.pop(user_id, None)
        if task and not task.done():
            task.cancel()

    async def run_polling(self, stop_event: asyncio.Event) -> None:
        if not self.token:
            logger.warning("TELEGRAM_BOT_TOKEN not set; bot polling disabled.")
            return

        if not self.bot_username:
            me = await self.tg_call("getMe", {})
            if me and me.get("ok"):
                self.bot_username = str((me.get("result") or {}).get("username") or "")
                logger.info("Detected bot username: @%s", self.bot_username)

        # Ensure no stale webhook blocks getUpdates polling (prevents 409 Conflict)
        await self.tg_call("deleteWebhook", {"drop_pending_updates": False})
        # Show only /start in Telegram's bot command menu
        await self.tg_call(
            "setMyCommands",
            {"commands": [{"command": "start", "description": "Start"}]},
        )

        logger.info("Starting Telegram bot polling loop...")
        offset = 0
        sem = asyncio.Semaphore(100)

        async def _dispatch(upd: dict[str, Any]) -> None:
            async with sem:
                try:
                    await self.handle_update(upd)
                except Exception as exc:
                    logger.exception("Error handling Telegram update: %s", exc)

        while not stop_event.is_set():
            data = await self.tg_call(
                "getUpdates",
                {
                    "offset": offset,
                    "timeout": 25,
                    "allowed_updates": ["message", "callback_query"],
                },
            )
            if not data or not data.get("ok"):
                if data and data.get("error_code") == 409:
                    logger.warning("409 Conflict on getUpdates (another instance running?); backing off 5s")
                    await asyncio.sleep(5)
                else:
                    await asyncio.sleep(2)
                continue

            for update in data.get("result", []):
                offset = max(offset, update["update_id"] + 1)
                asyncio.create_task(_dispatch(update))

    def _is_admin(self, user_id: int) -> bool:
        return bool(self.admin_ids) and user_id in self.admin_ids

    def _is_maintenance(self) -> bool:
        return self.db.get_setting("maintenance_mode", "off") == "on"

    def _is_otp_group_enabled(self) -> bool:
        return self.db.get_setting("otp_group_enabled", "on") != "off"

    def _is_radar_feed_enabled(self) -> bool:
        return self.db.get_setting("radar_group_enabled", "on") != "off"

    def _is_hot_post_enabled(self) -> bool:
        return self.db.get_setting("hot_post_enabled", "on") != "off"

    def _is_dead_guard_enabled(self) -> bool:
        return self.db.get_setting("dead_guard_enabled", "on") != "off"

    def _is_mk_enabled(self) -> bool:
        return self.mk.is_configured and self.db.get_setting("api_mk_number_enabled", "on") != "off"

    def _is_ivas_enabled(self) -> bool:
        return self.ivas.is_configured and self.db.get_setting("api_ivas_number_enabled", "on") != "off"

    def _is_miahsms_enabled(self) -> bool:
        return self.miahsms.is_configured and self.db.get_setting("api_miahsms_number_enabled", "on") != "off"

    def _is_stex_enabled(self) -> bool:
        return self.stex.is_configured and self.db.get_setting("api_stex_number_enabled", "on") != "off"

    def _is_voltx_enabled(self) -> bool:
        return self.voltx.is_configured and self.db.get_setting("api_voltx_number_enabled", "on") != "off"

    # API Providers = shudhu console + OTP group forward (API Number theke alada)
    def _is_mk_console_enabled(self) -> bool:
        return self.mk.is_configured and self.db.get_setting("api_mk_console_enabled", "on") != "off"

    def _is_ivas_console_enabled(self) -> bool:
        return self.ivas.is_configured and self.db.get_setting("api_ivas_console_enabled", "on") != "off"

    def _is_miahsms_console_enabled(self) -> bool:
        return self.miahsms.is_configured and self.db.get_setting("api_miahsms_console_enabled", "on") != "off"

    def _is_stex_console_enabled(self) -> bool:
        return self.stex.is_configured and self.db.get_setting("api_stex_console_enabled", "on") != "off"

    def _is_voltx_console_enabled(self) -> bool:
        return self.voltx.is_configured and self.db.get_setting("api_voltx_console_enabled", "on") != "off"

    def _is_failover_enabled(self) -> bool:
        return (
            self.mk.is_configured
            and self.miahsms.is_configured
            and self.db.get_setting("api_failover_enabled", "off") == "on"
        )

    async def trigger_mk_failover(self, reason: str = "502/Timeout") -> bool:
        """Auto-switch from MK Network to MiahSMS when MK is down and alert admins."""
        if not self._is_failover_enabled() or not self._is_mk_enabled():
            return False
        self.db.set_setting("api_mk_number_enabled", "off")
        self.db.set_setting("api_miahsms_number_enabled", "on")
        self.db.set_setting("api_failover_active", "1")
        self._hot_ranges_cache.clear()
        try:
            await self.sync_miahsms_ranges()
        except Exception:
            pass
        if self.admin_ids:
            await self._notify_admins(
                f"⚠️ <b>MK Down ({html.escape(reason)}) → Switched to MiahSMS</b>\n"
                "Users will automatically receive numbers from <b>MiahSMS</b> until MK recovers."
            )
        return True

    def _mk_domain_label(self) -> str:
        url = self.mk.base_url.replace("https://", "").replace("http://", "")
        return url.split("/", 1)[0] or "v1mknetwork.com"

    def _admin_mk_url_keyboard(self) -> dict[str, Any]:
        cur = self.mk.base_url
        presets = [
            ("v1mknetwork.com", "https://v1mknetwork.com/api/v3/public"),
            ("mknetworkbd.com", "https://mknetworkbd.com/api/v3/public"),
        ]
        rows: list[list[dict[str, Any]]] = []
        for label, url in presets:
            active = cur == url
            rows.append([{
                "text": f"{'✅ ' if active else ''}{label}",
                "callback_data": f"api_mk_preset:{label}",
                "style": "success" if active else "primary",
            }])
        rows.append([{"text": "✏️ Custom MK URL", "callback_data": "api_mk_custom", "style": "primary"}])
        rows.append([{"text": "⬅️ Back", "callback_data": "api_providers_back", "style": "danger"}])
        return {"inline_keyboard": rows}

    def _admin_api_providers_keyboard(self) -> dict[str, Any]:
        mk_on = self._is_mk_console_enabled()
        iv_on = self._is_ivas_console_enabled()
        ms_on = self._is_miahsms_console_enabled()
        sx_on = self._is_stex_console_enabled()
        vx_on = self._is_voltx_console_enabled()
        fo_on = self._is_failover_enabled()
        mk_cfg = "" if self.mk.is_configured else " (No Key)"
        iv_cfg = "" if self.ivas.is_configured else " (No Key)"
        ms_cfg = "" if self.miahsms.is_configured else " (No Key)"
        sx_cfg = "" if self.stex.is_configured else " (No Key)"
        vx_cfg = "" if self.voltx.is_configured else " (No Key)"
        return {
            "inline_keyboard": [
                [
                    {
                        "text": f"MK Network: {'ON' if mk_on else 'OFF'}{mk_cfg}",
                        "callback_data": "api_toggle:mk",
                        "style": "success" if mk_on else "danger",
                    },
                    {
                        "text": f"🌐 {self._mk_domain_label()}",
                        "callback_data": "api_mk_url",
                        "style": "primary",
                    },
                ],
                [
                    {
                        "text": f"MiahSMS: {'ON' if ms_on else 'OFF'}{ms_cfg}",
                        "callback_data": "api_toggle:miahsms",
                        "style": "success" if ms_on else "danger",
                    },
                    {
                        "text": f"StexSMS: {'ON' if sx_on else 'OFF'}{sx_cfg}",
                        "callback_data": "api_toggle:stex",
                        "style": "success" if sx_on else "danger",
                    },
                ],
                [
                    {
                        "text": f"VoltxSMS: {'ON' if vx_on else 'OFF'}{vx_cfg}",
                        "callback_data": "api_toggle:voltx",
                        "style": "success" if vx_on else "danger",
                    },
                    {
                        "text": f"IVAS SMS: {'ON' if iv_on else 'OFF'}{iv_cfg}",
                        "callback_data": "api_toggle:ivas",
                        "style": "success" if iv_on else "danger",
                    },
                ],
                [
                    {
                        "text": f"Auto-Failover (MK↔MiahSMS): {'ON' if fo_on else 'OFF'}",
                        "callback_data": "api_toggle:failover",
                        "style": "success" if fo_on else "danger",
                    }
                ],
                [
                    {
                        "text": "🔄 Sync MiahSMS",
                        "callback_data": "api_test:miahsms",
                        "style": "primary",
                    },
                    {
                        "text": "🔄 Sync StexSMS",
                        "callback_data": "api_test:stex",
                        "style": "primary",
                    },
                ],
                [
                    {
                        "text": "🔄 Sync Voltx",
                        "callback_data": "api_test:voltx",
                        "style": "primary",
                    },
                    {
                        "text": "🔄 Sync IVAS",
                        "callback_data": "api_test:ivas",
                        "style": "primary",
                    },
                ],
            ]
        }

    async def _sync_2oo9_ranges(self, api_client: StexSMSClient, prefix: str, badge: str) -> tuple[int, str]:
        """Pull live services & ranges from a 2oo9-based provider (StexSMS / VoltxSMS) into dynamic_ranges."""
        if not api_client.is_configured:
            return 0, f"{api_client.provider_label} API_KEY not set"
        try:
            acc = await api_client.live_access()
        except StexSMSError as exc:
            return 0, f"{exc.status_code}: {exc.message}"

        services = (acc.get("data") or {}).get("services") or acc.get("services") or []
        hot_ranges: set[str] = set()
        try:
            con = await api_client.console()
            for row in (con.get("data") or {}).get("hits") or []:
                rng_c = str(row.get("range") or "").strip().upper()
                if rng_c:
                    hot_ranges.add(rng_c)
        except StexSMSError:
            pass

        by_range: dict[str, set[str]] = {}
        rate_by_range: dict[str, float] = {}
        for svc_obj in services:
            sid = str(svc_obj.get("sid") or "").strip()
            if not sid:
                continue
            svc_rate = self._extract_provider_rate(svc_obj)
            for raw_rng in svc_obj.get("ranges") or []:
                if isinstance(raw_rng, dict):
                    rng = str(raw_rng.get("range") or raw_rng.get("range_code") or "").strip().upper()
                    rng_rate = self._extract_provider_rate(raw_rng) or svc_rate
                else:
                    rng = str(raw_rng or "").strip().upper()
                    rng_rate = svc_rate
                if rng:
                    by_range.setdefault(rng, set()).add(sid)
                    if rng_rate > rate_by_range.get(rng, 0):
                        rate_by_range[rng] = rng_rate

        if not by_range:
            return 0, "No live ranges returned"

        items: list[dict[str, Any]] = []
        for rng, svcs in by_range.items():
            clean_digits = "".join(ch for ch in rng if ch.isdigit())
            resolved = country_for_range(clean_digits or rng)
            country = resolved if resolved != "Unknown" else rng
            items.append({
                "range": f"{prefix}{rng}",
                "country": f"{country} {badge}",
                "services": sorted(svcs),
                "health": "excellent" if rng in hot_ranges else "good",
                "provider_rate": rate_by_range.get(rng, 0),
            })

        self.db.sync_mk_ranges(items, prefix=prefix)
        return len(items), f"synced {len(items)} ranges"

    async def sync_stex_ranges(self) -> tuple[int, str]:
        return await self._sync_2oo9_ranges(self.stex, "SX:", "💠")

    async def sync_voltx_ranges(self) -> tuple[int, str]:
        return await self._sync_2oo9_ranges(self.voltx, "VX:", "❇️")

    async def sync_miahsms_ranges(self) -> tuple[int, str]:
        """Pull live services & ranges from MiahSMS /api/liveaccess into dynamic_ranges."""
        if not self.miahsms.is_configured:
            return 0, "MIAHSMS_API_KEY not set"
        try:
            acc = await self.miahsms.live_access()
        except MiahSMSError as exc:
            return 0, f"{exc.status_code}: {exc.message}"

        services = acc.get("services") or []
        console_countries: dict[str, str] = {}
        hot_ranges: set[str] = set()
        try:
            con = await self.miahsms.live_console(since=0, limit=100)
            for row in (con.get("data") or {}).get("otps") or []:
                if row.get("hidden"):
                    continue
                rng_c = str(row.get("range") or "").strip().upper()
                cty_c = str(row.get("country") or "").strip()
                if rng_c:
                    hot_ranges.add(rng_c)
                    if cty_c:
                        console_countries[rng_c] = cty_c
        except MiahSMSError:
            pass

        by_range: dict[str, set[str]] = {}
        rate_by_range: dict[str, float] = {}
        for svc_obj in services:
            sid = str(svc_obj.get("sid") or "").strip()
            if not sid:
                continue
            svc_rate = self._extract_provider_rate(svc_obj)
            for raw_rng in svc_obj.get("ranges") or []:
                if isinstance(raw_rng, dict):
                    rng = str(raw_rng.get("range") or raw_rng.get("range_code") or "").strip().upper()
                    rng_rate = self._extract_provider_rate(raw_rng) or svc_rate
                else:
                    rng = str(raw_rng or "").strip().upper()
                    rng_rate = svc_rate
                if rng:
                    by_range.setdefault(rng, set()).add(sid)
                    if rng_rate > rate_by_range.get(rng, 0):
                        rate_by_range[rng] = rng_rate

        if not by_range:
            return 0, "No live ranges returned"

        items: list[dict[str, Any]] = []
        for rng, svcs in by_range.items():
            clean_digits = "".join(ch for ch in rng if ch.isdigit())
            country = console_countries.get(rng) or ""
            if not country or country.lower() == "unknown":
                resolved = country_for_range(clean_digits or rng)
                country = resolved if resolved != "Unknown" else rng
            items.append({
                "range": f"MS:{rng}",
                "country": country,
                "services": sorted(svcs),
                "health": "excellent" if rng in hot_ranges else "good",
                "provider_rate": rate_by_range.get(rng, 0),
            })

        self.db.sync_mk_ranges(items, prefix="MS:")
        return len(items), f"synced {len(items)} ranges"

    async def sync_ivas_numbers(self) -> tuple[int, str]:
        """Pull assigned numbers from IVAS GET /numbers into local numbers pool."""
        if not self.ivas.is_configured:
            return 0, "IVAS_API_KEY not set"
        items: list[tuple[str, str]] = []
        try:
            page = 1
            while page <= 5:
                res = await self.ivas.get_numbers(page=page, per_page=100)
                rows = res.get("data") or []
                for r in rows:
                    num = str(r.get("number") or "").strip().lstrip("+")
                    rng = str(r.get("range_name") or "Unknown").strip()
                    if num:
                        items.append((num, rng))
                pag = res.get("pagination") or {}
                if page >= int(pag.get("last_page") or 1):
                    break
                page += 1
        except IVASError as exc:
            return 0, f"{exc.status_code}: {exc.message}"
        if not items:
            return 0, "No numbers on IVAS account"
        added = self.db.bulk_upsert_numbers(items)
        return len(items), f"synced {len(items)} (new: {added})"

    def _is_withdraw_method_enabled(self, method: str) -> bool:
        default_val = "on" if method in ("bKash", "Nagad") else "off"
        return self.db.get_setting(f"wm_{method}", default_val) == "on"

    def _get_enabled_withdraw_methods(self) -> list[str]:
        return [m for m in _WITHDRAW_METHODS if self._is_withdraw_method_enabled(m)]

    def _admin_withdraw_methods_keyboard(self) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        for m in _WITHDRAW_METHODS:
            on = self._is_withdraw_method_enabled(m)
            rows.append([
                {
                    "text": f"{m}: {'ON' if on else 'OFF'}",
                    "callback_data": f"wm_toggle:{m}",
                    "style": "success" if on else "danger",
                }
            ])
        return {"inline_keyboard": rows}

    def _user_withdraw_keyboard(self) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        for m in self._get_enabled_withdraw_methods():
            rows.append([{"text": m, "callback_data": f"withdraw_method:{m}", "style": "primary"}])
        rows.append([{"text": "Cancel", "callback_data": "withdraw_cancel", "style": "danger"}])
        return {"inline_keyboard": rows}

    def _user_menu_keyboard(
        self, user_id: int, is_admin: bool = False
    ) -> dict[str, Any]:
        """User menu for this user, with WITHDRAW shown only at 205+ tk."""
        return user_menu_keyboard(
            is_admin=is_admin, balance=self.db.get_user_balance(user_id)
        )

    # -- Default-hide service/country visibility -------------------------
    def _service_visible(self, service_name: str) -> bool:
        return (
            service_name in self.db.get_enabled_services()
            and service_name not in self.db.get_hidden_services()
        )

    def _range_visible(self, range_code: str, service_name: str | None = None) -> bool:
        return (
            range_code in self.db.get_enabled_ranges(service_name)
            and range_code not in self.db.get_hidden_ranges()
        )

    def _user_service_keyboard(self, dynamic_rows=None) -> dict[str, Any]:
        rows = dynamic_rows if dynamic_rows is not None else self.db.get_dynamic_ranges()
        enabled = self.db.get_enabled_services()
        hidden_ranges = self.db.get_hidden_ranges()
        visible_svcs: set[str] = set()
        for svc in enabled:
            if svc == "Instagram":
                visible_svcs.add(svc)  # Nigeria always shows
                continue
            countries = get_countries_for_service(
                svc, dynamic_rows=rows,
                include_mk=self._is_mk_enabled(),
                include_miahsms=self._is_miahsms_enabled(),
                include_stex=self._is_stex_enabled(),
                include_voltx=self._is_voltx_enabled(),
            )
            svc_ranges = self.db.get_enabled_ranges(svc)
            if any(c.range_code in svc_ranges and c.range_code not in hidden_ranges for c in countries):
                visible_svcs.add(svc)
                continue
            if self._is_ivas_enabled() and any(
                self._range_visible(f"IV:{r['range_name']}", svc)
                for r in self.db.list_all_ranges_stock() if int(r.get("avail") or 0) > 0
            ):
                visible_svcs.add(svc)
        return service_select_keyboard(
            visible_svcs,
            rows,
            hidden_services=self.db.get_hidden_services(),
        )

    def _admin_visibility_keyboard(self, service_name: str) -> dict[str, Any]:
        ivas_ranges: list[str] = []
        if self._is_ivas_enabled():
            ivas_ranges = [
                str(r["range_name"])
                for r in self.db.list_all_ranges_stock()
                if int(r.get("avail") or 0) > 0
            ]
        return admin_hide_countries_keyboard(
            service_name,
            self.db.get_enabled_ranges(service_name),
            self._service_visible(service_name),
            self.db.get_dynamic_ranges(),
            hidden_ranges=self.db.get_hidden_ranges(),
            include_mk=True,
            include_miahsms=True,
            include_stex=True,
            include_voltx=True,
            ivas_ranges=ivas_ranges,
        )

    def _admin_country_codes(self, service_name: str) -> list[str]:
        """Every country/range code the admin can ON/OFF for a service."""
        codes = [
            c.range_code
            for c in get_countries_for_service(
                service_name,
                dynamic_rows=self.db.get_dynamic_ranges(),
                include_mk=True,
                include_voltx=True,
                include_miahsms=True,
                include_stex=True,
            )
        ]
        if self._is_ivas_enabled():
            codes += [
                f"IV:{r['range_name']}"
                for r in self.db.list_all_ranges_stock()
                if int(r.get("avail") or 0) > 0
            ]
        return codes

    def _nigeria_range_candidates(self) -> list[str]:
        """All live Nigeria ranges from every enabled API, newest update first.

        Instagram's Nigeria button always shows; the number comes from
        whichever API/range is currently updated/available, trying the
        next range if the first one cannot give a number.
        """
        scored: list[tuple[int, int, str]] = []
        for row in self.db.get_dynamic_ranges():
            if not row.get("is_active", 1):
                continue
            code = str(row.get("range_code") or "").strip()
            if not code:
                continue
            if code.startswith("MS:"):
                if not self._is_miahsms_enabled():
                    continue
                bare = code[3:]
            elif code.startswith("SX:"):
                if not self._is_stex_enabled():
                    continue
                bare = code[3:]
            elif code.startswith("VX:"):
                if not self._is_voltx_enabled():
                    continue
                bare = code[3:]
            else:
                if not self._is_mk_enabled():
                    continue
                bare = code
            country = str(row.get("country") or "").strip().lower()
            bare_digits = "".join(ch for ch in bare if ch.isdigit())
            if country != "nigeria" and not bare_digits.startswith("234"):
                continue
            excellent = 1 if "excellent" in str(row.get("health") or "").lower() else 0
            updated = int(row.get("updated_at") or 0)
            scored.append((excellent, updated, code))
        scored.sort(reverse=True)
        candidates = [code for _, _, code in scored]
        if self._is_ivas_enabled():
            for r in self.db.list_all_ranges_stock():
                rname = str(r["range_name"])
                if int(r.get("avail") or 0) > 0 and (
                    "nigeria" in rname.lower() or "234" in rname
                ):
                    candidates.append(f"IV:{rname}")
        # MK website e number thakleo access-list sync e Nigeria range na thakte pare;
        # Custom e 2347XXX dile number ashe, tai ON API gulor jonno ei pattern fallback.
        if self._is_mk_enabled():
            candidates.append("2347XXX")
        if self._is_miahsms_enabled():
            candidates.append("MS:2347XXX")
        if self._is_stex_enabled():
            candidates.append("SX:2347XXX")
        if self._is_voltx_enabled():
            candidates.append("VX:2347XXX")
        # De-duplicate, keep order.
        seen: set[str] = set()
        out: list[str] = []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                out.append(c)
        return out

    async def notify_withdraw_unlocked(
        self, user_id: int, added_tk: float
    ) -> None:
        """If this code just pushed the user's balance to 205+ tk, tell them
        and refresh their menu so the WITHDRAW button appears right away.
        Telegram only updates a reply keyboard when the bot sends a message
        carrying the new keyboard, so this message is what makes it appear."""
        if added_tk <= 0 or self._is_admin(user_id):
            return
        balance = await asyncio.to_thread(self.db.get_user_balance, user_id)
        if balance < WITHDRAW_UNLOCK_BALANCE:
            return
        if balance - added_tk >= WITHDRAW_UNLOCK_BALANCE:
            return  # already unlocked before this code
        bal_str = f"{balance:.2f}" if round(balance, 2) != round(balance, 1) else f"{balance:.1f}"
        await self.send_message(
            user_id,
            (
                "🎉 <b>Withdraw Unlocked!</b>\n\n"
                f"💰 Your balance is now <code>{bal_str} ৳</code>.\n"
                "The <b>𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪</b> button is now available in your menu below 👇"
            ),
            reply_markup=self._user_menu_keyboard(user_id),
        )

    def _get_min_withdraw(self) -> float:
        raw = self.db.get_setting("min_withdraw_bdt", "200")
        try:
            val = float(raw)
            return val if val > 0 else 200.0
        except ValueError:
            return 200.0

    def _get_bot_notice(self) -> str:
        return self.db.get_setting("bot_notice", "").strip()

    def _get_global_rate_pct(self) -> float | None:
        raw = self.db.get_setting("global_rate_pct", "off").strip().lower()
        if not raw or raw == "off":
            return None
        try:
            val = float(raw)
            return val if val >= 0 else None
        except ValueError:
            return None

    def _admin_kb(self) -> dict[str, Any]:
        return admin_panel_keyboard(
            self._is_maintenance(),
            self._is_otp_group_enabled(),
            self._is_radar_feed_enabled(),
            self._is_hot_post_enabled(),
            self._is_dead_guard_enabled(),
        )

    def build_hot_countries_card(self) -> tuple[str, dict[str, Any] | None] | None:
        """Build a single combined 'HOT COUNTRIES NOW' card grouped by service with flags & ranges."""
        svc_emojis = {
            "facebook": "📘",
            "instagram": "📸",
            "whatsapp": "💬",
            "telegram": "✈️",
            "tiktok": "🎵",
            "discord": "🎮",
            "google": "🔍",
            "gmail": "🔍",
            "imo": "📞",
            "paypal": "💳",
            "twitter": "🐦",
            "linkedin": "💼",
            "viber": "🟣",
        }
        dyn_rows = self.db.get_dynamic_ranges()
        country_to_range: dict[str, str] = {}
        for dr in dyn_rows:
            if dr.get("is_active"):
                cty_key = str(dr.get("country") or "").strip().lower()
                rng_val = str(dr.get("range_code") or "").strip()
                if cty_key and rng_val and cty_key not in country_to_range:
                    country_to_range[cty_key] = rng_val

        traffic = self.db.get_live_traffic(minutes=30)
        services = traffic.get("services") or []
        blocks: list[str] = []

        for svc_entry in services[:6]:
            src = str(svc_entry.get("source") or "Service").strip()
            top_ranges = svc_entry.get("top_ranges") or []
            if not top_ranges:
                continue
            emoji = svc_emojis.get(src.lower(), "✨")
            lines = [f"{emoji} <b>{html.escape(src)}</b>"]
            for r in top_ranges[:3]:
                rname = str(r.get("range_name") or "Unknown").strip()
                cnt = int(r.get("sms_count") or 0)
                rng_code = country_to_range.get(rname.lower(), "")
                if not rng_code:
                    cat = find_country_by_label(rname, dynamic_rows=dyn_rows)
                    rng_code = cat.range_code if cat else ""
                flag, c_disp = format_country_with_flag(rname, rng_code or rname)
                rng_part = f" (<code>{html.escape(rng_code)}</code>)" if rng_code else ""
                lines.append(f"• {flag} {html.escape(c_disp)}{rng_part} — <b>{cnt} OTP</b>")
            blocks.append("\n".join(lines))

        if not blocks:
            return None

        text = "\n".join([
            "╔══════════════════════╗",
            "  🔥 <b>HOT COUNTRIES NOW</b>",
            "╚══════════════════════╝",
            "<i>⚡ Live OTP traffic (Last 30 min)</i>",
            "",
            "\n\n".join(blocks),
            "",
            "──────────────────────",
            "👇 <i>Tap below to grab a fresh number!</i>",
        ])
        markup: dict[str, Any] | None = None
        if self.bot_username:
            markup = {
                "inline_keyboard": [[
                    {"text": "📞 Get Number", "url": f"https://t.me/{self.bot_username}", "style": "success"}
                ]]
            }
        return text, markup

    async def _notify_admins(
        self,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> list[tuple[int, int]]:
        sent_refs: list[tuple[int, int]] = []
        for aid in self.admin_ids:
            res = await self.send_message(aid, text, reply_markup=reply_markup)
            msg_id = (res or {}).get("result", {}).get("message_id")
            if msg_id:
                sent_refs.append((aid, int(msg_id)))
        return sent_refs

    async def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            await self._handle_callback(update["callback_query"])
            return

        message = update.get("message")
        if not message:
            return

        chat_id = message["chat"]["id"]

        # Auto-welcome new members joining the OTP Group
        new_members = message.get("new_chat_members")
        log_chat = os.getenv("TELEGRAM_LOG_CHAT_ID", "").strip()
        if new_members and (str(chat_id) == log_chat or str(chat_id) == self.force_join_chat_id):
            bot_uname = self.bot_username or "mkpronumberbot"
            for m in new_members:
                if m.get("is_bot"):
                    continue
                m_uname = m.get("username")
                m_name = m.get("first_name") or "User"
                disp = f"@{html.escape(m_uname)}" if m_uname else html.escape(m_name)
                welcome_msg = (
                    f"🎉 <b>Welcome {disp}!</b> You're now in <b>MR PRIME OTP Group</b>.\n\n"
                    f"🤖 <b>Bot:</b> @{html.escape(bot_uname)}\n"
                    "⚡ Instant Numbers • Real-Time OTP • 24/7 Live\n\n"
                    f"Tap @{html.escape(bot_uname)} &amp; hit /start to get your number! 🚀"
                )
                await self.send_message(
                    chat_id,
                    welcome_msg,
                    reply_markup={
                        "inline_keyboard": [[
                            {"text": "🚀 Start Bot", "url": f"https://t.me/{bot_uname}?start=menu", "style": "primary"}
                        ]]
                    },
                )
            return

        user = message.get("from") or {}
        user_id = int(user.get("id", chat_id))
        full_name = " ".join(
            p for p in [user.get("first_name", ""), user.get("last_name", "")] if p
        ).strip() or "User"
        username = user.get("username")
        text = (message.get("text") or "").strip()
        if not text:
            return

        is_new_user = self.db.upsert_user(user_id, full_name, username)
        is_admin = self._is_admin(user_id)
        asyncio.create_task(asyncio.to_thread(self.db.log_action, user_id, full_name, username, text[:80]))

        if is_new_user and not is_admin and self.admin_ids:
            uname_str = f"@{html.escape(username)}" if username else "no username"
            started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            await self._notify_admins(
                f"🆕 <b>New User Started Bot</b>\n"
                f"• <b>Name:</b> {html.escape(full_name)} ({uname_str})\n"
                f"• <b>ID:</b> <code>{user_id}</code>\n"
                f"• <b>Time:</b> <code>{started_at}</code>"
            )

        if not is_admin:
            if self.db.is_user_banned(user_id):
                await self.send_message(chat_id, "⛔ You have been banned from using this bot.")
                return
            if self._is_flooding(user_id):
                return
            if self._is_maintenance():
                await self.send_message(
                    chat_id,
                    "🚧 <b>Bot is under maintenance.</b>\nPlease try again later.",
                )
                return
            if not text.startswith("/myid") and not await self._is_group_member(user_id):
                await self._send_force_join_prompt(chat_id)
                return

        # Admin replying directly to a forwarded user message
        reply_to = message.get("reply_to_message")
        if is_admin and reply_to:
            target_uid = self._relay_map.get((int(chat_id), int(reply_to.get("message_id", 0))))
            if target_uid:
                ok = await self.send_message(
                    target_uid,
                    f"💬 <b>Admin Reply:</b>\n\n{html.escape(text)}",
                )
                status_msg = (
                    f"✅ Reply sent to <code>{target_uid}</code>."
                    if ok
                    else f"❌ Failed to send reply to <code>{target_uid}</code>."
                )
                await self.send_message(chat_id, status_msg)
                return

        # Stop any active live-traffic auto-updater when user navigates elsewhere
        if text not in _TRAFFIC_SERVICES and text not in ("Live Traffic", "𝗟𝗜𝗩𝗘 𝗥𝗔𝗗𝗔𝗥", "/traffic", "All Services"):
            self._stop_traffic_task(user_id)

        # Global navigation / cancel
        if text == "Cancel":
            prev_state = self._user_state.pop(user_id, None)
            self._stop_traffic_task(user_id)
            if is_admin and prev_state in (
                "awaiting_numbers",
                "awaiting_broadcast",
                "awaiting_ban_id",
                "awaiting_set_limit",
                "awaiting_set_rate",
                "awaiting_min_withdraw",
                "awaiting_lucky_code",
                "awaiting_number_timer",
                "awaiting_pin_reset",
                "awaiting_global_rate",
                "awaiting_user_rate",
                "awaiting_bot_notice",
                "awaiting_user_balance",
                "awaiting_user_lookup",
                "awaiting_dm_target",
                "awaiting_dm_text",
                "awaiting_delete_range",
                "awaiting_mk_url",
                "admin_hide_pick_service",
                "admin_hide_toggle_country",
            ):
                await self.send_message(
                    chat_id,
                    "⚙️ <b>Admin Panel</b>\nCancelled.",
                    reply_markup=self._admin_kb(),
                )
                return
            if prev_state == "choosing_service_country":
                self._user_state[user_id] = "choosing_service"
                await self.send_message(
                    chat_id,
                    "📱 <b>Select a Service:</b>",
                    reply_markup=self._user_service_keyboard(),
                )
                return
            await self.send_message(
                chat_id,
                "🏠 <b>Main Menu</b>",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        if text.startswith("/start") or text == "Back to Menu":
            self._user_state.pop(user_id, None)
            display_user = f"@{username}" if username else full_name
            welcome_line = f"👋 Welcome, {display_user}!"
            pad = max(1, (24 - len(welcome_line)) // 2)
            centered_line = (" " * pad) + f"👋 <b>Welcome, {html.escape(display_user)}!</b>"
            welcome_body = (
                "╔══════════════════════╗\n"
                f"{centered_line}\n"
                "╚══════════════════════╝\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "🚀 <b>Welcome to MR Prime Number Bot</b>\n"
                "⚡ Super Fast OTP Delivery\n"
                "🔒 100% Secure & Trusted Service\n"
                "🌍 24/7 Support Available\n"
                "━━━━━━━━━━━━━━━━━━━━"
            )
            notice = self._get_bot_notice()
            if notice:
                welcome_body += f"\n\n📢 <b>Notice:</b>\n{html.escape(notice)}"
            await self.send_message(
                chat_id,
                welcome_body,
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        if text.startswith("/myid"):
            await self.send_message(
                chat_id,
                f"Your Telegram User ID: <code>{user_id}</code>",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        # Multi-step state handling
        state = self._user_state.get(user_id)
        if state == "awaiting_numbers" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_bulk_add(chat_id, text, reply_markup=admin_panel_keyboard(self._is_maintenance()))
            return

        if state == "awaiting_user_numbers":
            self._user_state.pop(user_id, None)
            await self._process_bulk_add(chat_id, text, reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin))
            return

        if state == "awaiting_broadcast" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_broadcast(chat_id, text)
            return

        if state == "awaiting_ban_id" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_ban_toggle(chat_id, text)
            return

        if state == "awaiting_set_limit" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_set_limit(chat_id, text)
            return

        if state == "awaiting_set_rate" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_set_rate(chat_id, text)
            return

        if state == "awaiting_min_withdraw" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_min_withdraw(chat_id, text)
            return

        if state == "awaiting_lucky_code" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_lucky_code(chat_id, text)
            return

        if state == "awaiting_number_timer" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_number_timer(chat_id, text)
            return

        if state == "awaiting_global_rate" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_global_rate(chat_id, text)
            return

        if state == "awaiting_user_rate" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_user_rate(chat_id, text)
            return

        if state == "awaiting_mk_url" and is_admin:
            self._user_state.pop(user_id, None)
            new_url = self.mk.set_base_url(text)
            self.mk_api_base = new_url
            self.db.set_setting("mk_api_base_url", new_url)
            self._mk_consecutive_failures = 0
            await self.send_message(
                chat_id,
                f"✅ <b>MK Base URL updated:</b>\n<code>{html.escape(new_url)}</code>",
                reply_markup=self._admin_kb(),
            )
            return

        if state == "awaiting_bot_notice" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_bot_notice(chat_id, text)
            return

        if state == "awaiting_user_balance" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_user_balance(chat_id, text)
            return

        if state == "awaiting_user_lookup" and is_admin:
            self._user_state.pop(user_id, None)
            await self._process_user_lookup(chat_id, text)
            return

        if state == "awaiting_dm_target" and is_admin:
            if not text.lstrip("-").isdigit():
                await self.send_message(
                    chat_id,
                    "⚠️ Invalid User ID. Send a numeric User ID (e.g. <code>123456789</code>) or tap <b>Cancel</b>:",
                    reply_markup=cancel_keyboard(),
                )
                return
            self._dm_target[user_id] = int(text)
            self._user_state[user_id] = "awaiting_dm_text"
            await self.send_message(
                chat_id,
                f"✉️ Now send the message for user <code>{text}</code>:",
                reply_markup=cancel_keyboard(),
            )
            return

        if state == "awaiting_dm_text" and is_admin:
            self._user_state.pop(user_id, None)
            target_uid = self._dm_target.pop(user_id, 0)
            if target_uid:
                ok = await self.send_message(
                    target_uid,
                    f"💬 <b>Message from Admin:</b>\n\n{html.escape(text)}",
                )
                await self.send_message(
                    chat_id,
                    f"✅ Message sent to <code>{target_uid}</code>." if ok else f"❌ Failed to send to <code>{target_uid}</code>.",
                    reply_markup=self._admin_kb(),
                )
            return

        if state == "awaiting_delete_range" and is_admin:
            self._user_state.pop(user_id, None)
            deleted = self.db.delete_range(text)
            await self.send_message(
                chat_id,
                f"🗑 Deleted <b>{deleted}</b> numbers from range <b>{html.escape(text)}</b>.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        if state == "awaiting_support_msg":
            self._user_state.pop(user_id, None)
            if self.admin_ids:
                uname_str = f"@{html.escape(username)}" if username else "no username"
                refs = await self._notify_admins(
                    f"💬 <b>Support Message</b>\n"
                    f"👤 {html.escape(full_name)} ({uname_str})\n"
                    f"🆔 <code>{user_id}</code>\n\n"
                    f"{html.escape(text)}\n\n"
                    f"<i>↩️ Reply to this message to answer the user.</i>"
                )
                for aid, mid in refs:
                    self._relay_map[(aid, mid)] = user_id
                await self.send_message(
                    chat_id,
                    "✅ Your message has been sent to Admin. You will receive a reply here soon.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ Support is currently unavailable.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        if state == "awaiting_pin_new":
            pin = text.strip()
            if not (pin.isdigit() and len(pin) == 4):
                await self.send_message(
                    chat_id,
                    "⚠️ PIN hobe <b>4 digit</b> er, jemon <code>1234</code>. Abar dao:",
                    reply_markup=cancel_keyboard(),
                )
                return
            self._pin_new[user_id] = pin
            self._user_state[user_id] = "awaiting_pin_confirm"
            await self.send_message(
                chat_id,
                "🔐 Abar eki PIN ta dao confirm korte:",
                reply_markup=cancel_keyboard(),
            )
            return

        if state == "awaiting_pin_confirm":
            pin = text.strip()
            if pin != self._pin_new.pop(user_id, ""):
                self._user_state.pop(user_id, None)
                await self.send_message(
                    chat_id,
                    "❌ PIN mile nai. My Profile theke abar try koro.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
                return
            self._user_state.pop(user_id, None)
            self.db.set_withdraw_pin(user_id, pin)
            await self.send_message(
                chat_id,
                "✅ <b>Withdraw PIN set hoyeche!</b>\nEkhon theke withdraw request e PIN lagbe.",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        if state == "awaiting_pin_reset" and is_admin:
            self._user_state.pop(user_id, None)
            target = text.strip().lstrip("@")
            if not target.isdigit():
                await self.send_message(
                    chat_id,
                    "⚠️ User ID number pathao, jemon <code>123456789</code>",
                    reply_markup=self._admin_kb(),
                )
                return
            target_id = int(target)
            if not self.db.reset_withdraw_pin(target_id):
                await self.send_message(
                    chat_id,
                    f"⚠️ User <code>{target_id}</code> pawa gelo na.",
                    reply_markup=self._admin_kb(),
                )
                return
            await self.send_message(
                chat_id,
                f"✅ User <code>{target_id}</code> er Withdraw PIN reset kore dilam.",
                reply_markup=self._admin_kb(),
            )
            try:
                await self.send_message(
                    target_id,
                    "🔐 <b>Admin tomar Withdraw PIN reset koreche.</b>\n"
                    "My Profile → Set / Change Withdraw PIN theke notun PIN set koro.",
                )
            except Exception:
                pass
            return

        if state == "awaiting_withdraw_amount":
            method = self._withdraw_method.get(user_id, "bKash")
            bal = round(self.db.get_user_balance(user_id), 2)
            min_wd = self._get_min_withdraw()
            cancel_inline = {"inline_keyboard": [[{"text": "Cancel", "callback_data": "withdraw_cancel", "style": "danger"}]]}
            try:
                amt = round(float(text.strip()), 2)
            except ValueError:
                await self.send_message(
                    chat_id,
                    "⚠️ Invalid amount. Please enter a numeric amount (e.g. <code>200</code>):",
                    reply_markup=cancel_inline,
                )
                return
            if amt < min_wd:
                await self.send_message(
                    chat_id,
                    f"⚠️ Minimum withdraw is <code>{min_wd:.1f} ৳</code>. Enter an amount >= {min_wd:g}:",
                    reply_markup=cancel_inline,
                )
                return
            if amt > bal:
                await self.send_message(
                    chat_id,
                    f"⚠️ Insufficient balance. Your balance is <code>{bal:.2f} ৳</code>. Enter a valid amount:",
                    reply_markup=cancel_inline,
                )
                return
            self._withdraw_amount[user_id] = amt
            self._user_state[user_id] = "awaiting_withdraw_number"
            amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
            await self.send_message(
                chat_id,
                (
                    f"💳 <b>{html.escape(method)} Withdrawal</b>\n"
                    f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n\n"
                    f"📱 Enter your <b>{html.escape(method)} Number / Account ID</b>:"
                ),
                reply_markup=cancel_inline,
            )
            return

        if state == "awaiting_withdraw_number":
            account = text.strip()
            if self.db.has_withdraw_pin(user_id):
                self._withdraw_account[user_id] = account
                self._user_state[user_id] = "awaiting_withdraw_pin"
                method = self._withdraw_method.get(user_id, "bKash")
                amt = self._withdraw_amount.get(user_id, 0.0)
                amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
                await self.send_message(
                    chat_id,
                    (
                        f"💳 <b>{html.escape(method)} Withdrawal</b>\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        f"📱 <b>Account:</b> <code>{html.escape(account)}</code>\n\n"
                        "🔐 Tomar <b>Withdraw PIN</b> dao:"
                    ),
                    reply_markup={"inline_keyboard": [[{"text": "Cancel", "callback_data": "withdraw_cancel", "style": "danger"}]]},
                )
                return
            self._user_state.pop(user_id, None)
            method = self._withdraw_method.pop(user_id, "bKash")
            amt = self._withdraw_amount.pop(user_id, 0.0)
            min_wd = self._get_min_withdraw()
            amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
            if self.admin_ids and amt >= min_wd:
                wd_id = self.db.create_withdraw_request(user_id, full_name, username, method, amt, account)
                uname_str = f"@{html.escape(username)}" if username else "no username"
                bal = round(self.db.get_user_balance(user_id), 2)
                bal_str = f"{bal:.2f}" if round(bal, 2) != round(bal, 1) else f"{bal:.1f}"
                admin_kb = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "✅ Approve",
                                "callback_data": f"wd_approve:{wd_id}",
                                "style": "success",
                            },
                            {
                                "text": "❌ Reject",
                                "callback_data": f"wd_reject:{wd_id}",
                                "style": "danger",
                            },
                        ]
                    ]
                }
                await self._notify_admins(
                    f"💸 <b>NEW WITHDRAWAL REQUEST #{wd_id}</b>\n\n"
                    f"👤 <b>Name:</b> {html.escape(full_name)} ({uname_str})\n"
                    f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
                    f"💳 <b>Method:</b> {html.escape(method)}\n"
                    f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                    f"📱 <b>Account:</b> <code>{html.escape(account)}</code>\n"
                    f"💰 <b>Current Balance:</b> <code>{bal_str} ৳</code>",
                    reply_markup=admin_kb,
                )
                await self.send_message(
                    chat_id,
                    (
                        "✅ <b>Withdrawal Request Submitted!</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        f"📱 <b>Account:</b> <code>{html.escape(account)}</code>\n"
                        "⏳ <b>Status:</b> Pending Admin Approval"
                    ),
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ Withdraw is currently unavailable.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        if state == "awaiting_withdraw_pin":
            ok, reason = self.db.check_withdraw_pin(user_id, text.strip())
            if not ok:
                if reason.startswith("locked:"):
                    mins = reason.split(":", 1)[1]
                    self._user_state.pop(user_id, None)
                    self._withdraw_method.pop(user_id, None)
                    self._withdraw_amount.pop(user_id, None)
                    self._withdraw_account.pop(user_id, None)
                    await self.send_message(
                        chat_id,
                        f"🔒 Vul PIN er jonno withdraw <b>{mins} min</b> lock. "
                        "PIN vule gele Admin ke bolo reset korte.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                else:
                    left = reason.split(":", 1)[1] if ":" in reason else "?"
                    await self.send_message(
                        chat_id,
                        f"❌ Vul PIN. Aro <b>{left}</b> bar try korte parba:",
                        reply_markup={"inline_keyboard": [[{"text": "Cancel", "callback_data": "withdraw_cancel", "style": "danger"}]]},
                    )
                return
            # PIN ok: fall through to submit with stored details.
            self._user_state[user_id] = "awaiting_withdraw_number"
            text = self._withdraw_account.pop(user_id, "")
            # Temporarily clear PIN requirement by submitting directly below.
            method = self._withdraw_method.pop(user_id, "bKash")
            amt = self._withdraw_amount.pop(user_id, 0.0)
            account = text
            self._user_state.pop(user_id, None)
            min_wd = self._get_min_withdraw()
            amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
            if self.admin_ids and amt >= min_wd:
                wd_id = self.db.create_withdraw_request(user_id, full_name, username, method, amt, account)
                uname_str = f"@{html.escape(username)}" if username else "no username"
                bal = round(self.db.get_user_balance(user_id), 2)
                bal_str = f"{bal:.2f}" if round(bal, 2) != round(bal, 1) else f"{bal:.1f}"
                admin_kb = {"inline_keyboard": [[
                    {"text": "✅ Approve", "callback_data": f"wd_approve:{wd_id}", "style": "success"},
                    {"text": "❌ Reject", "callback_data": f"wd_reject:{wd_id}", "style": "danger"},
                ]]}
                await self._notify_admins(
                    f"💸 <b>NEW WITHDRAWAL REQUEST #{wd_id}</b>\n\n"
                    f"👤 <b>Name:</b> {html.escape(full_name)} ({uname_str})\n"
                    f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
                    f"💳 <b>Method:</b> {html.escape(method)}\n"
                    f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                    f"📱 <b>Account:</b> <code>{html.escape(account)}</code>\n"
                    f"💰 <b>Current Balance:</b> <code>{bal_str} ৳</code>",
                    reply_markup=admin_kb,
                )
                await self.send_message(
                    chat_id,
                    (
                        "✅ <b>Withdrawal Request Submitted!</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        f"📱 <b>Account:</b> <code>{html.escape(account)}</code>\n"
                        "⏳ <b>Status:</b> Pending Admin Approval"
                    ),
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ Withdraw is currently unavailable.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        if state == "choosing_range":
            match = _RANGE_BTN_PATTERN.match(text)
            raw_hint = match.group(1).strip() if match else text
            catalog_match = find_country_by_label(raw_hint)
            range_name = catalog_match.range_code if catalog_match else raw_hint
            self._user_state.pop(user_id, None)
            if not is_admin and not self._range_visible(range_name):
                await self.send_message(
                    chat_id,
                    "⚠️ That country/range is not available right now.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
                return
            await self._assign_and_reply(chat_id, user_id, range_name=range_name)
            return

        if state == "awaiting_custom_range":
            if text in (
                "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥", "Get Number", "/number",
                "𝗟𝗜𝗩𝗘 𝗥𝗔𝗗𝗔𝗥", "Live Traffic", "/traffic",
                "𝗠𝗬 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", "My Profile", "/profile",
                "𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪", "Withdraw", "/withdraw",
                "𝗙𝗔𝗞𝗘 𝗡𝗔𝗠𝗘", "Fake Name", "/fakename",
                "𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗨𝗠𝗕𝗘𝗥", "Custom Number", "/custom_number", "/search",
                "𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "Support", "/support",
                "Admin Panel",
            ) or _GET_NUMBER_PATTERN.match(text):
                self._user_state.pop(user_id, None)
            else:
                raw_clean = text.strip().lstrip("+").upper()
                parts = [p for p in re.split(r"[\s/]+", raw_clean) if p]
                raw_q = parts[0] if parts else ""
                req_count: int | None = None
                if len(parts) >= 2 and parts[1].isdigit():
                    req_count = max(1, min(15, int(parts[1])))
                digits = "".join(ch for ch in raw_q if ch.isdigit())
                if not digits or len(digits) > 15:
                    await self.send_message(
                        chat_id,
                        (
                            "⚠️ Invalid input. Enter <b>1 to 15 digits</b> or a range like "
                            "<code>26136XXX</code> or <code>26136XXX 5</code> (max 15):"
                        ),
                        reply_markup={
                            "inline_keyboard": [[
                                {"text": "⬅️ Back", "callback_data": "back_to_menu", "style": "danger"}
                            ]]
                        },
                    )
                    return
                candidates = self._find_custom_range_candidates(raw_q, allow_all=is_admin)
                if not candidates:
                    await self.send_message(
                        chat_id,
                        "⚠️ That range is not available right now.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                    self._user_state.pop(user_id, None)
                    return
                self._user_state.pop(user_id, None)
                await self._assign_and_reply(
                    chat_id,
                    user_id,
                    range_name=candidates[0],
                    service_name="All Platforms",
                    changed=True,
                    requested_count=req_count,
                    fallback_ranges=candidates[1:4],
                )
                return

        if text == "Back to Admin" and is_admin:
            self._user_state.pop(user_id, None)
            await self.send_message(
                chat_id,
                "⚙️ <b>Admin Panel</b>\nChoose an action:",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        if state == "admin_hide_pick_service" and is_admin:
            dyn_rows = self.db.get_dynamic_ranges()
            picked = text[2:].strip() if text[:1] in ("✅", "🚫") else text
            if picked in get_all_services(dyn_rows):
                self._admin_hide_service[user_id] = picked
                self._user_state[user_id] = "admin_hide_toggle_country"
                svc_on = self._service_visible(picked)
                await self.send_message(
                    chat_id,
                    (
                        f"👁 <b>Service & Country ON/OFF — {html.escape(picked)}</b>\n\n"
                        f"Service is now <b>{'ON ✅' if svc_on else 'OFF 🚫 (hidden)'}</b>\n"
                        "✅ = ON, users can see it | 🚫 = OFF, hidden\n"
                        "First turn the service ON, then turn ON the countries:"
                    ),
                    reply_markup=self._admin_visibility_keyboard(picked),
                )
                return

        if state == "admin_hide_toggle_country" and is_admin:
            svc = self._admin_hide_service.get(user_id) or "Facebook"
            if text in (f"OFF All ({svc})", f"Hide All ({svc})"):
                codes = self._admin_country_codes(svc)
                self.db.set_ranges_enabled(codes, False, svc)
                await self.send_message(
                    chat_id,
                    f"🚫 All <b>{len(codes)}</b> countries for <b>{html.escape(svc)}</b> are now OFF (hidden).",
                    reply_markup=self._admin_visibility_keyboard(svc),
                )
                return
            if text in (f"ON All ({svc})", f"Show All ({svc})"):
                codes = self._admin_country_codes(svc)
                self.db.set_ranges_enabled(codes, True, svc)
                await self.send_message(
                    chat_id,
                    f"✅ All <b>{len(codes)}</b> countries for <b>{html.escape(svc)}</b> are now ON.",
                    reply_markup=self._admin_visibility_keyboard(svc),
                )
                return
            if text in (
                f"ON Service ({svc})", f"OFF Service ({svc})",
                f"Hide Service ({svc})", f"Show Service ({svc})",
            ):
                now_on = self.db.toggle_enabled_service(svc)
                status = "ON ✅" if now_on else "OFF 🚫 (hidden)"
                await self.send_message(
                    chat_id,
                    f"Service <b>{html.escape(svc)}</b> is now <b>{status}</b>.",
                    reply_markup=self._admin_visibility_keyboard(svc),
                )
                return
            m = _HIDE_BTN_PATTERN.match(text)
            if m:
                code = m.group(1).strip()
                now_on = self.db.toggle_enabled_range(code, svc)
                status = "ON ✅" if now_on else "OFF 🚫 (hidden)"
                await self.send_message(
                    chat_id,
                    f"Country/range <code>{html.escape(code)}</code> is now <b>{status}</b>.",
                    reply_markup=self._admin_visibility_keyboard(svc),
                )
                return

        if state == "choosing_service":
            dyn_rows = self.db.get_dynamic_ranges()
            sync_tasks: list[Any] = []
            if self._is_miahsms_enabled() and not any(str(r["range_code"]).startswith("MS:") for r in dyn_rows):
                sync_tasks.append(self.sync_miahsms_ranges())
            if self._is_stex_enabled() and not any(str(r["range_code"]).startswith("SX:") for r in dyn_rows):
                sync_tasks.append(self.sync_stex_ranges())
            if self._is_voltx_enabled() and not any(str(r["range_code"]).startswith("VX:") for r in dyn_rows):
                sync_tasks.append(self.sync_voltx_ranges())
            if sync_tasks:
                await asyncio.gather(*sync_tasks, return_exceptions=True)
                dyn_rows = self.db.get_dynamic_ranges()
            inc_mk = self._is_mk_enabled()
            inc_ms = self._is_miahsms_enabled()
            inc_sx = self._is_stex_enabled()
            inc_vx = self._is_voltx_enabled()
            if text in get_all_services(dyn_rows) and self._service_visible(text):
                enabled_ranges = self.db.get_enabled_ranges(text)
                hidden_ranges = self.db.get_hidden_ranges()
                visible = [
                    c for c in get_countries_for_service(
                        text,
                        dynamic_rows=dyn_rows,
                        include_mk=inc_mk,
                        include_voltx=inc_vx,
                        include_miahsms=inc_ms,
                        include_stex=inc_sx,
                    )
                    if c.range_code in enabled_ranges and c.range_code not in hidden_ranges
                ]
                ivas_stock: list[dict[str, Any]] = []
                if self._is_ivas_enabled():
                    ivas_stock = [
                        r for r in self.db.list_all_ranges_stock()
                        if int(r.get("avail") or 0) > 0
                        and self._range_visible(f"IV:{r['range_name']}", text)
                    ]
                    if not visible and not ivas_stock:
                        await self.sync_ivas_numbers()
                        ivas_stock = [
                            r for r in self.db.list_all_ranges_stock()
                            if int(r.get("avail") or 0) > 0
                            and self._range_visible(f"IV:{r['range_name']}", text)
                        ]
                if not visible and not ivas_stock and text != "Instagram":
                    await self.send_message(
                        chat_id,
                        f"⚠️ No countries are currently available for <b>{html.escape(text)}</b>.",
                        reply_markup=self._user_service_keyboard(dyn_rows),
                    )
                    return
                self._user_service[user_id] = text
                self._user_state[user_id] = "choosing_service_country"
                hot_ranges = await self._get_hot_ranges(text)
                kb = service_countries_keyboard(
                    text, enabled_ranges, hot_ranges, dyn_rows,
                    include_mk=inc_mk,
                    include_miahsms=inc_ms,
                    include_stex=inc_sx,
                    include_voltx=inc_vx,
                    hidden_ranges=hidden_ranges,
                )
                if text == "Instagram":
                    # Nigeria always shows in Instagram, whatever API/range
                    # is currently updated gives the number.
                    kb_rows = [
                        [b for b in row if "Nigeria" not in b["text"]]
                        for row in kb["keyboard"][:-1]
                    ]
                    kb_rows = [row for row in kb_rows if row]
                    kb_rows.insert(0, [{"text": "🇳🇬 Nigeria", "style": "success"}])
                    kb_rows.append([{"text": "Back to Menu", "style": "danger"}])
                    kb["keyboard"] = kb_rows
                if ivas_stock:
                    kb_rows = kb["keyboard"][:-1]
                    iv_row: list[dict[str, str]] = []
                    for s in ivas_stock:
                        rname = str(s["range_name"])
                        avail = int(s["avail"])
                        iv_row.append({"text": f"{rname} ({avail})", "style": "primary"})
                        if len(iv_row) == 2:
                            kb_rows.append(iv_row)
                            iv_row = []
                    if iv_row:
                        kb_rows.append(iv_row)
                    kb_rows.append([{"text": "Back to Menu", "style": "danger"}])
                    kb["keyboard"] = kb_rows
                await self.send_message(
                    chat_id,
                    (
                        f"🌍 <b>{html.escape(text)} — Select a Country:</b>\n"
                        "<i>🔥 = Active live OTPs / Excellent right now</i>"
                    ),
                    reply_markup=kb,
                )
                return
            if text not in (
                "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥", "Get Number", "/number",
                "𝗟𝗜𝗩𝗘 𝗥𝗔𝗗𝗔𝗥", "Live Traffic", "/traffic",
                "𝗠𝗬 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", "My Profile", "/profile",
                "𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪", "Withdraw", "/withdraw",
                "𝗙𝗔𝗞𝗘 𝗡𝗔𝗠𝗘", "Fake Name", "/fakename",
                "𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗨𝗠𝗕𝗘𝗥", "Custom Number", "/custom_number", "/search",
                "𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "Support", "/support",
                "Admin Panel", "Back to Menu",
            ) and not text.startswith("/start") and not _GET_NUMBER_PATTERN.match(text):
                await self.send_message(
                    chat_id,
                    "⚠️ That service is not available right now. Please choose from the buttons below:",
                    reply_markup=self._user_service_keyboard(dyn_rows),
                )
                return

        if state == "choosing_service_country":
            svc = self._user_service.get(user_id) or "All Platforms"
            dyn_rows = self.db.get_dynamic_ranges()
            req_count = self._user_number_count.get(user_id)
            if svc == "Instagram" and "Nigeria" in text and self._service_visible(svc):
                candidates = self._nigeria_range_candidates()
                if not candidates:
                    # Refresh provider ranges once, then check again.
                    syncs = []
                    if self._is_miahsms_enabled():
                        syncs.append(self.sync_miahsms_ranges())
                    if self._is_stex_enabled():
                        syncs.append(self.sync_stex_ranges())
                    if self._is_voltx_enabled():
                        syncs.append(self.sync_voltx_ranges())
                    if self._is_ivas_enabled():
                        syncs.append(self.sync_ivas_numbers())
                    if syncs:
                        await asyncio.gather(*syncs, return_exceptions=True)
                        candidates = self._nigeria_range_candidates()
                if not candidates:
                    await self.send_message(
                        chat_id,
                        "⚠️ No Nigeria range is available right now. Please try again later.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                    self._user_state.pop(user_id, None)
                    return
                self._user_state.pop(user_id, None)
                self._user_number_count.pop(user_id, None)
                await self._assign_and_reply(
                    chat_id,
                    user_id,
                    range_name=candidates[0],
                    service_name=svc,
                    changed=True,
                    requested_count=req_count,
                    fallback_ranges=candidates[1:],
                )
                return
            country_item = find_country_by_label(text, dynamic_rows=dyn_rows, service_name=svc)
            if (
                country_item
                and self._service_visible(svc)
                and self._range_visible(country_item.range_code, svc)
            ):
                self._user_state.pop(user_id, None)
                self._user_number_count.pop(user_id, None)
                await self._assign_and_reply(
                    chat_id,
                    user_id,
                    range_name=country_item.range_code,
                    service_name=svc,
                    changed=True,
                    requested_count=req_count,
                )
                return
            m_pool = _RANGE_BTN_PATTERN.match(text)
            if m_pool and self._is_ivas_enabled():
                iv_range = m_pool.group(1).replace("🔸", "").strip()
                if self._service_visible(svc) and self._range_visible(f"IV:{iv_range}", svc):
                    self._user_state.pop(user_id, None)
                    self._user_number_count.pop(user_id, None)
                    await self._assign_and_reply(
                        chat_id,
                        user_id,
                        range_name=f"IV:{iv_range}",
                        service_name=svc,
                        changed=True,
                        requested_count=req_count,
                    )
                    return
            await self.send_message(
                chat_id,
                "⚠️ That country is unavailable or hidden. Please choose from the buttons below:",
                reply_markup=service_countries_keyboard(
                    svc, self.db.get_enabled_ranges(svc), dynamic_rows=dyn_rows,
                    include_mk=self._is_mk_enabled(),
                    include_miahsms=self._is_miahsms_enabled(),
                    include_stex=self._is_stex_enabled(),
                    include_voltx=self._is_voltx_enabled(),
                    hidden_ranges=self.db.get_hidden_ranges(),
                ),
            )
            return

        if state == "viewing_traffic":
            if text == "All Services":
                await self._send_live_traffic(chat_id, user_id)
                return
            if text in _TRAFFIC_SERVICES:
                await self._send_live_traffic(chat_id, user_id, service_filter=text)
                return

        # User Menu actions
        _gn_match = _GET_NUMBER_PATTERN.match(text)
        if _gn_match:
            dyn_rows = self.db.get_dynamic_ranges()
            sync_tasks_gn: list[Any] = []
            if self._is_miahsms_enabled() and not any(str(r["range_code"]).startswith("MS:") for r in dyn_rows):
                sync_tasks_gn.append(self.sync_miahsms_ranges())
            if self._is_stex_enabled() and not any(str(r["range_code"]).startswith("SX:") for r in dyn_rows):
                sync_tasks_gn.append(self.sync_stex_ranges())
            if self._is_voltx_enabled() and not any(str(r["range_code"]).startswith("VX:") for r in dyn_rows):
                sync_tasks_gn.append(self.sync_voltx_ranges())
            if sync_tasks_gn:
                await asyncio.gather(*sync_tasks_gn, return_exceptions=True)
                dyn_rows = self.db.get_dynamic_ranges()
            # Normal GET NUMBER button = as before. Typing "Get Number 5"
            # or "Get Number 15" gives that many numbers (max 15) after
            # the usual service -> country selection.
            if _gn_match.group(1):
                self._user_number_count[user_id] = max(1, min(15, int(_gn_match.group(1))))
            else:
                self._user_number_count.pop(user_id, None)
            self._user_state[user_id] = "choosing_service"
            notice = self._get_bot_notice()
            visible_services = [
                svc for svc in get_all_services(dyn_rows) if self._service_visible(svc)
            ]
            if visible_services:
                svc_prompt = "📱 <b>Select a Service:</b>\nChoose which service you want to receive OTP for:"
                req = self._user_number_count.get(user_id)
                if req:
                    svc_prompt = f"🔢 You will get <b>{req}</b> number(s).\n\n" + svc_prompt
            else:
                svc_prompt = "⚠️ <b>No service is available right now.</b>\nPlease try again later."
            if notice:
                svc_prompt = f"📢 <b>Notice:</b> {html.escape(notice)}\n\n" + svc_prompt
            await self.send_message(
                chat_id,
                svc_prompt,
                reply_markup=self._user_service_keyboard(dyn_rows),
            )
            return

        if text in ("Custom Country", "/custom"):
            self._user_state.pop(user_id, None)
            await self._send_ranges_keyboard(chat_id, user_id, is_admin=is_admin)
            return

        if text in ("𝗟𝗜𝗩𝗘 𝗥𝗔𝗗𝗔𝗥", "Live Radar", "Live Traffic", "/traffic"):
            if not is_admin:
                await self.send_message(
                    chat_id,
                    "⚠️ Live Radar is available for Admin only.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
                return
            await self._send_live_traffic(chat_id, user_id)
            return

        if text in ("𝗙𝗔𝗞𝗘 𝗡𝗔𝗠𝗘", "Fake Name", "/fakename"):
            fn_text, fn_markup = _build_fake_name_card()
            await self.send_message(chat_id, fn_text, reply_markup=fn_markup)
            return

        if text == "Add Number":
            self._user_state[user_id] = "awaiting_user_numbers"
            await self.send_message(
                chat_id,
                (
                    "📥 <b>Send numbers to add</b>\n\n"
                    "Format (one per line or space-separated):\n"
                    "<code>258840000001|MOZAMBIQUE 2950</code>\n"
                    "or simply:\n"
                    "<code>258840000001 258840000002</code>"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text in ("𝗠𝗬 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", "My Profile", "/profile"):
            self._user_state.pop(user_id, None)
            await self._send_profile(chat_id, user_id, full_name, username, is_admin=is_admin)
            return

        if text in ("𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗨𝗠𝗕𝗘𝗥", "Custom Number", "/custom_number", "/search"):
            self._user_state[user_id] = "awaiting_custom_range"
            search_text = "\n".join([
                "╔══════════════════════╗",
                "  🔍 <b>PRIME SEARCH SYSTEM</b>",
                "╚══════════════════════╝",
                "",
                "✅ <b>Instruction:</b>",
                "Enter <b>1 to 15 digits</b> or a range (e.g. <code>26136XXX</code>).",
                "Add space + quantity (<b>1–15 max</b>) to grab multiple numbers at once!",
                "",
                "✏️ <b>Live Examples:</b>",
                "➥ <code>880</code>",
                "➥ <code>225070</code>",
                "➥ <code>26136XXX 5</code>",
                "➥ <code>26136XXX 15</code>",
                "",
                "──────────────────────",
                "💎 <i>Fastest Number Lookup Engine</i>",
            ])
            await self.send_message(
                chat_id,
                search_text,
                reply_markup={
                    "inline_keyboard": [[
                        {"text": "⬅️ Back", "callback_data": "back_to_menu", "style": "danger"}
                    ]]
                },
            )
            return

        if text in ("𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪", "Withdraw", "/withdraw"):
            bal = round(self.db.get_user_balance(user_id), 2)
            bal_str = f"{bal:.2f}" if round(bal, 2) != round(bal, 1) else f"{bal:.1f}"
            if not is_admin and bal < WITHDRAW_UNLOCK_BALANCE:
                await self.send_message(
                    chat_id,
                    (
                        "🔒 <b>Withdraw Locked</b>\n\n"
                        f"💰 Your balance: <code>{bal_str} ৳</code>\n"
                        f"Withdraw will unlock automatically at <code>{WITHDRAW_UNLOCK_BALANCE:g} ৳</code>. "
                        "Keep bringing codes!"
                    ),
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
                return
            min_wd = self._get_min_withdraw()
            total_otp = self.db.get_user_total_otp_count(user_id)
            enabled = self._get_enabled_withdraw_methods()
            msg_text = (
                "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
                "《 😞 <b>WITHDRAWAL</b> 》\n"
                "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
                f"👋 Total Otp: <code>{total_otp}</code>\n"
                "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
                f"📅 BALANCE: <code>{bal_str}৳</code>\n"
                "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
                f"🔐 MINIMUM: <code>{min_wd:.1f} ৳</code>\n"
                "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
                + ("SELECT METHOD:" if enabled else "⚠️ <i>All withdraw methods are currently turned OFF by Admin.</i>")
            )
            await self.send_message(
                chat_id,
                msg_text,
                reply_markup=self._user_withdraw_keyboard(),
            )
            return

        if text in ("𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "Support", "/support"):
            self._user_state[user_id] = "awaiting_support_msg"
            await self.send_message(
                chat_id,
                (
                    "💬 <b>Support</b>\n\n"
                    "Write your message below — it will be sent directly to the Admin:"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        # Number sub-menu actions (fallback text commands)
        if text in ("Check SMS", "/sms"):
            await self._send_latest_sms(chat_id, user_id, is_admin=is_admin)
            return

        if text in ("Change Number", "/change"):
            current = self.db.get_user_number(user_id)
            svc = self._user_service.get(user_id)
            rng = current["range_name"] if current else None
            await self._assign_and_reply(chat_id, user_id, range_name=rng, service_name=svc, changed=True)
            return

        if text in ("Release Number", "/release"):
            released = self.db.release_user_number(user_id)
            msg = (
                f"✅ Number <code>{html.escape(released)}</code> released."
                if released
                else "ℹ️ You don't have an active number right now."
            )
            await self.send_message(chat_id, msg, reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin))
            return

        # Admin Panel actions
        if text in ("Admin Panel", "/admin"):
            self._user_state.pop(user_id, None)
            if not is_admin:
                await self.send_message(
                    chat_id,
                    "⛔ Admin only.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=False),
                )
                return
            await self.send_message(
                chat_id,
                "⚙️ <b>Admin Panel</b>\nChoose an action:",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        if text.startswith("/reply ") and is_admin:
            parts = text.split(maxsplit=2)
            if len(parts) < 3 or not parts[1].lstrip("-").isdigit():
                await self.send_message(chat_id, "Usage: <code>/reply &lt;user_id&gt; &lt;message&gt;</code>")
                return
            target_uid = int(parts[1])
            ok = await self.send_message(target_uid, f"💬 <b>Admin Reply:</b>\n\n{html.escape(parts[2])}")
            await self.send_message(
                chat_id,
                f"✅ Reply sent to <code>{target_uid}</code>." if ok else f"❌ Failed to send to <code>{target_uid}</code>.",
            )
            return

        if text == "Add Numbers" and is_admin:
            self._user_state[user_id] = "awaiting_numbers"
            await self.send_message(
                chat_id,
                (
                    "📥 <b>Send numbers to add</b>\n\n"
                    "Format (one per line or space-separated):\n"
                    "<code>258840000001|MOZAMBIQUE 2950</code>\n"
                    "or simply:\n"
                    "<code>258840000001 258840000002</code>"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text.startswith("/addnumbers") and is_admin:
            body = text.partition(" ")[2].strip()
            if not body:
                self._user_state[user_id] = "awaiting_numbers"
                await self.send_message(
                    chat_id,
                    "📥 Send numbers (e.g. <code>258840000001|MOZAMBIQUE 2950</code>):",
                    reply_markup=cancel_keyboard(),
                )
            else:
                await self._process_bulk_add(chat_id, body, reply_markup=admin_panel_keyboard(self._is_maintenance()))
            return

        if text in ("Sync API", "/sync") and is_admin:
            await self._handle_sync(chat_id)
            return

        if text in ("Stats", "/stats") and is_admin:
            await self._handle_stats(chat_id)
            return

        if text == "Daily OTPs" and is_admin:
            await self._handle_daily_otps(chat_id)
            return

        if text == "Today Profit" and is_admin:
            await self._handle_today_profit(chat_id)
            return

        if text == "Withdraw History" and is_admin:
            await self._handle_withdraw_history(chat_id)
            return

        if text == "User Balance" and is_admin:
            self._user_state[user_id] = "awaiting_user_balance"
            await self.send_message(
                chat_id,
                (
                    "💰 <b>Adjust User Balance / Bonus</b>\n\n"
                    "Send <code>User_ID +Amount</code> to add bonus\n"
                    "Send <code>User_ID -Amount</code> to deduct\n"
                    "Send <code>User_ID =Amount</code> to set exact balance\n\n"
                    "Examples:\n"
                    "<code>123456789 +10</code>\n"
                    "<code>123456789 -2.5</code>\n"
                    "<code>123456789 =50</code>"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Users List" and is_admin:
            await self._handle_users_list(chat_id)
            return

        if text == "Country Stock" and is_admin:
            await self._handle_country_stock(chat_id)
            return

        if text == "Access List" and is_admin:
            await self._send_mk_access_list(chat_id, user_id)
            return

        if text == "Logs" and is_admin:
            await self._send_logs(chat_id, user_id)
            return

        if text == "Delete Range" and is_admin:
            await self._handle_delete_range_prompt(chat_id, user_id)
            return

        if text == "Recent SMS" and is_admin:
            await self._handle_recent_sms(chat_id)
            return

        if text == "Broadcast" and is_admin:
            self._user_state[user_id] = "awaiting_broadcast"
            await self.send_message(
                chat_id,
                "📢 <b>Send the message you want to broadcast to all users:</b>",
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Ban / Unban" and is_admin:
            self._user_state[user_id] = "awaiting_ban_id"
            await self.send_message(
                chat_id,
                "🚫 <b>Send User ID to Ban/Unban:</b>\n(Example: <code>123456789</code>)",
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Set Limit" and is_admin:
            self._user_state[user_id] = "awaiting_set_limit"
            await self.send_message(
                chat_id,
                (
                    "🔢 <b>Set User Number Limit (1–15)</b>\n\n"
                    "Send <code>User_ID Limit</code>:\n"
                    "Example: <code>123456789 5</code>"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Set Rate" and is_admin:
            self._user_state[user_id] = "awaiting_set_rate"
            await self._send_set_rate_prompt(chat_id)
            return

        if text == "Global Rate %" and is_admin:
            self._user_state[user_id] = "awaiting_global_rate"
            cur_pct = self._get_global_rate_pct()
            cur_str = f"{cur_pct:g}%" if cur_pct is not None else "OFF (Using Default List)"
            await self.send_message(
                chat_id,
                (
                    f"📈 <b>Global User Rate Percentage</b>\n"
                    f"Current: <b>{cur_str}</b>\n\n"
                    "Send a percentage of MK rate (e.g. <code>50</code> or <code>60</code>)\n"
                    "Or send <code>reset</code> to restore default country rates:"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "User Rate %" and is_admin:
            self._user_state[user_id] = "awaiting_user_rate"
            await self.send_message(
                chat_id,
                (
                    "👤 <b>Per-User Rate % (Increase / Decrease)</b>\n\n"
                    "Send <code>User_ID Percent</code> (default is <code>100</code>%):\n"
                    "• <code>123456789 120</code> → 20% more per OTP\n"
                    "• <code>123456789 80</code> → 20% less per OTP\n"
                    "• <code>123456789 reset</code> → back to normal (100%)"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Min Withdraw" and is_admin:
            self._user_state[user_id] = "awaiting_min_withdraw"
            cur_min = self._get_min_withdraw()
            await self.send_message(
                chat_id,
                (
                    f"🔐 <b>Minimum Withdraw Limit</b>\n"
                    f"Current: <b>{cur_min:.1f} ৳</b>\n\n"
                    "Send new minimum amount (e.g. <code>100</code> or <code>200</code>):"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Set Notice" and is_admin:
            self._user_state[user_id] = "awaiting_bot_notice"
            cur_notice = self._get_bot_notice() or "None"
            await self.send_message(
                chat_id,
                (
                    f"📢 <b>Bot Notice Banner</b>\n"
                    f"Current: <i>{html.escape(cur_notice)}</i>\n\n"
                    "Send new notice text (shown on /start &amp; Get Number),\n"
                    "Or send <code>clear</code> to remove it:"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Lucky Code" and is_admin:
            self._user_state[user_id] = "awaiting_lucky_code"
            on = self.db.get_setting("lucky_enabled", "off") == "on"
            chance = self.db.get_setting("lucky_chance_pct", "5")
            bonus = self.db.get_setting("lucky_bonus_tk", "2")
            await self.send_message(
                chat_id,
                (
                    "🍀 <b>Lucky Code (Admin Control)</b>\n"
                    f"Status: <b>{'ON' if on else 'OFF'}</b> | Chance: <b>{chance}%</b> | Bonus: <b>{bonus} tk</b>\n\n"
                    "Set korte pathao: <code>CHANCE BONUS</code>\n"
                    "Example: <code>5 2</code> = 5% code e extra 2 tk\n"
                    "Bondho korte: <code>off</code>"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Number Timer" and is_admin:
            self._user_state[user_id] = "awaiting_number_timer"
            cur = self.db.get_setting("number_timer_minutes", "60")
            await self.send_message(
                chat_id,
                (
                    "⏳ <b>Number Timer (Admin Control)</b>\n"
                    f"Current: <b>{cur} min</b>\n\n"
                    "Number neyar por code na ashle kotokkhon active thakbe?\n"
                    "Niche button theke choose koro, ba <b>1–60</b> er moddhe "
                    "icche moto minute type kore pathao, jemon <code>15</code>, <code>25</code>, <code>40</code>.\n"
                    "Timer bondho korte <code>0</code>."
                ),
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "1 min", "callback_data": "timer_set:1", "style": "primary"},
                            {"text": "5 min", "callback_data": "timer_set:5", "style": "primary"},
                            {"text": "10 min", "callback_data": "timer_set:10", "style": "primary"},
                            {"text": "15 min", "callback_data": "timer_set:15", "style": "success"},
                        ],
                        [
                            {"text": "20 min", "callback_data": "timer_set:20", "style": "primary"},
                            {"text": "30 min", "callback_data": "timer_set:30", "style": "primary"},
                            {"text": "45 min", "callback_data": "timer_set:45", "style": "primary"},
                            {"text": "60 min", "callback_data": "timer_set:60", "style": "primary"},
                        ],
                        [
                            {"text": "❌ Timer OFF", "callback_data": "timer_set:0", "style": "danger"},
                        ],
                    ]
                },
            )
            return

        if text == "Reset User PIN" and is_admin:
            self._user_state[user_id] = "awaiting_pin_reset"
            await self.send_message(
                chat_id,
                (
                    "🔐 <b>Reset User Withdraw PIN</b>\n\n"
                    "Je user PIN vule geche, tar <b>User ID</b> pathao, jemon <code>123456789</code>\n"
                    "Reset hole user ke message jabe notun PIN set korte."
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "Withdraw Methods" and is_admin:
            await self.send_message(
                chat_id,
                "💳 <b>Withdraw Payment Methods</b>\nTap any method below to turn it <b>ON</b> or <b>OFF</b>:",
                reply_markup=self._admin_withdraw_methods_keyboard(),
            )
            return

        if text == "API Number" and is_admin:
            await self._send_apinum_apis(chat_id, user_id)
            return

        if text == "API Providers" and is_admin:
            await self.send_message(
                chat_id,
                (
                    "🔌 <b>API Providers Control</b>\n"
                    "Ekhane shudhu <b>console + OTP group forward</b> ON/OFF hobe. "
                    "User er number er jonno alada <b>API Number</b> button ache.\n"
                    "Tap any provider to turn it <b>ON</b> or <b>OFF</b>."
                ),
                reply_markup=self._admin_api_providers_keyboard(),
            )
            return

        if text == "Hide / Show" and is_admin:
            self._user_state[user_id] = "admin_hide_pick_service"
            await self.send_message(
                chat_id,
                (
                    "👁 <b>Service & Country ON/OFF</b>\n"
                    "Everything is hidden by default. Users see only what you turn ON.\n"
                    "✅ = ON | 🚫 = OFF (hidden)\nSelect a service to manage:"
                ),
                reply_markup=admin_service_select_keyboard(
                    self.db.get_enabled_services(),
                    self.db.get_dynamic_ranges(),
                    hidden_services=self.db.get_hidden_services(),
                ),
            )
            return

        if text in ("Maintenance: ON", "Maintenance: OFF") and is_admin:
            new_mode = "off" if self._is_maintenance() else "on"
            self.db.set_setting("maintenance_mode", new_mode)
            await self.send_message(
                chat_id,
                f"🛠 Maintenance Mode is now <b>{new_mode.upper()}</b>.",
                reply_markup=admin_panel_keyboard(new_mode == "on"),
            )
            return

        if text == "Backup DB" and is_admin:
            stats = self.db.get_stats()
            caption = (
                f"💾 Prime Bot DB Backup | Users: {stats['total_users']} | SMS: {stats['total_messages']}"
            )
            ok = await self.send_document(chat_id, self.db.db_path, caption=caption)
            txt_ok = await self._send_txt_backup(chat_id)
            if not ok and not txt_ok:
                await self.send_message(
                    chat_id,
                    "❌ Failed to export database backup files.",
                    reply_markup=self._admin_kb(),
                )
            return

        if text == "Full Report" and is_admin:
            await self.send_full_report(reason="Manual Report", target_chat_ids=[int(chat_id)])
            return

        if text in ("Prime Whoami", "MK Whoami") and is_admin:
            await self._handle_mk_whoami(chat_id)
            return

        if text == "Active Orders" and is_admin:
            await self._handle_active_orders(chat_id)
            return

        if text == "Top Users" and is_admin:
            await self._handle_top_users(chat_id)
            return

        if text in ("UserID Lookup", "User Lookup") and is_admin:
            self._user_state[user_id] = "awaiting_user_lookup"
            await self.send_message(
                chat_id,
                (
                    "🔍 <b>UserID Lookup</b>\n\n"
                    "User er <code>User_ID</code> ba <code>@username</code> pathao:\n"
                    "Dekhte parba kiser code eneche, 1 number e koyta, "
                    "last 10 SMS + full SMS."
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if text == "All User IDs" and is_admin:
            await self._handle_all_user_ids(chat_id)
            return

        if text == "Send Message" and is_admin:
            self._user_state[user_id] = "awaiting_dm_target"
            await self.send_message(
                chat_id,
                "✉️ <b>Send Message to User</b>\n\nSend the <code>User_ID</code> you want to message:",
                reply_markup=cancel_keyboard(),
            )
            return

        if text in ("OTP Group: ON", "OTP Group: OFF") and is_admin:
            new_val = "off" if self._is_otp_group_enabled() else "on"
            self.db.set_setting("otp_group_enabled", new_val)
            await self.send_message(
                chat_id,
                f"📢 OTP Group forwarding is now <b>{new_val.upper()}</b>.",
                reply_markup=self._admin_kb(),
            )
            return

        if text in ("Radar Feed: ON", "Radar Feed: OFF") and is_admin:
            new_val = "off" if self._is_radar_feed_enabled() else "on"
            self.db.set_setting("radar_group_enabled", new_val)
            await self.send_message(
                chat_id,
                f"📡 Live Radar Feed to OTP Group is now <b>{new_val.upper()}</b>.",
                reply_markup=self._admin_kb(),
            )
            return

        if text in ("Hot Post: ON", "Hot Post: OFF") and is_admin:
            new_val = "off" if self._is_hot_post_enabled() else "on"
            self.db.set_setting("hot_post_enabled", new_val)
            await self.send_message(
                chat_id,
                f"🔥 Auto 30-min Hot Countries Post is now <b>{new_val.upper()}</b>.",
                reply_markup=self._admin_kb(),
            )
            return

        if text in ("Dead Guard: ON", "Dead Guard: OFF") and is_admin:
            new_val = "off" if self._is_dead_guard_enabled() else "on"
            self.db.set_setting("dead_guard_enabled", new_val)
            await self.send_message(
                chat_id,
                f"🧹 Dead Range Auto-Hide is now <b>{new_val.upper()}</b> (auto-hides ranges with 35+ numbers &amp; 0 OTPs).",
                reply_markup=self._admin_kb(),
            )
            return

        if text == "Success Rate %" and is_admin:
            await self._handle_success_rates(chat_id)
            return

        if text == "Restart Bot" and is_admin:
            await self.send_message(
                chat_id,
                "🔄 <b>Restarting bot...</b> Back online in ~5 seconds.",
                reply_markup=self._admin_kb(),
            )
            signal.raise_signal(signal.SIGINT)
            return

        if text == "Reset Used" and is_admin:
            count = self.db.reset_used_numbers()
            await self.send_message(
                chat_id,
                f"♻️ Reset <b>{count}</b> used numbers back to available.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        if text == "Clear Available" and is_admin:
            count = self.db.clear_available_numbers()
            await self.send_message(
                chat_id,
                f"🗑 Removed <b>{count}</b> unused available numbers from pool.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        # Any other free-text message from a non-admin user -> relay to admins for reply
        if not is_admin and self.admin_ids:
            uname_str = f"@{html.escape(username)}" if username else "no username"
            refs = await self._notify_admins(
                f"💬 <b>Message from User</b>\n"
                f"👤 {html.escape(full_name)} ({uname_str})\n"
                f"🆔 <code>{user_id}</code>\n\n"
                f"{html.escape(text)}\n\n"
                f"<i>↩️ Reply to this message to answer the user.</i>"
            )
            for aid, mid in refs:
                self._relay_map[(aid, mid)] = user_id
            await self.send_message(
                chat_id,
                "✅ Your message has been sent to Support. You will receive a reply here soon.",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=False),
            )

    async def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = cb["id"]
        user = cb.get("from") or {}
        user_id = int(user["id"])
        full_name = " ".join(p for p in [user.get("first_name", ""), user.get("last_name", "")] if p).strip() or "User"
        username = user.get("username")
        msg = cb.get("message") or {}
        chat_id = msg.get("chat", {}).get("id", user_id)
        message_id = msg.get("message_id")
        data = cb.get("data") or ""
        if data and data != "noop":
            asyncio.create_task(asyncio.to_thread(self.db.log_action, user_id, full_name, username, f"[btn] {data}"))

        if data == "verify_join":
            if await self._is_group_member(user_id):
                await self.answer_callback(cb_id, "✅ Verified!")
                is_admin = self._is_admin(user_id)
                await self.send_message(
                    chat_id,
                    "✅ <b>Verified!</b> Welcome — choose an option below:",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            else:
                await self.answer_callback(cb_id, "❌ Please join the OTP Group first!", show_alert=True)
            return

        if not self._is_admin(user_id):
            if self.db.is_user_banned(user_id):
                await self.answer_callback(cb_id, "⛔ You are banned.", show_alert=True)
                return
            if self._is_flooding(user_id):
                await self.answer_callback(cb_id, "⏳ Slow down!", show_alert=False)
                return
            if self._is_maintenance():
                await self.answer_callback(cb_id, "🚧 Under maintenance.", show_alert=True)
                return
            if not await self._is_group_member(user_id):
                await self.answer_callback(cb_id, "🔒 Join OTP Group first!", show_alert=True)
                await self._send_force_join_prompt(chat_id)
                return

        if data == "noop":
            await self.answer_callback(cb_id)
            return


        if data.startswith("apinum_") and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            if data == "apinum_back_api":
                await self._send_apinum_apis(chat_id, user_id)
            elif data == "apinum_back_svc":
                prov = (self._apinum.get(user_id) or {}).get("prov") or "mk"
                await self._send_apinum_services(chat_id, user_id, prov)
            elif data.startswith("apinum_toggle:"):
                prov = data.split(":", 1)[1]
                if prov in dict(self._APINUM_PROVIDERS):
                    key = f"api_{prov}_number_enabled"
                    new_val = "off" if self._provider_on(prov) else "on"
                    self.db.set_setting(key, new_val)
                    self._hot_ranges_cache.clear()
                    name = dict(self._APINUM_PROVIDERS)[prov]
                    await self.send_message(
                        chat_id,
                        f"{'✅' if new_val == 'on' else '❌'} <b>{name} {new_val.upper()}</b>"
                        + (" — user ei API er number pabe." if new_val == "on"
                           else " — user ei API er number pabe na, range auto hide."),
                    )
                    await self._send_apinum_apis(chat_id, user_id)
            elif data.startswith("apinum_api:"):
                prov = data.split(":", 1)[1]
                if prov not in dict(self._APINUM_PROVIDERS) or not self._provider_on(prov):
                    await self.send_message(chat_id, "⚠️ Ei API ekhon OFF. API Providers theke ON koro.")
                else:
                    await self._send_apinum_services(chat_id, user_id, prov)
            elif data.startswith("apinum_svc:"):
                sess = self._apinum.get(user_id) or {}
                services = sess.get("services") or []
                idx = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else -1
                if 0 <= idx < len(services):
                    await self._send_apinum_ranges(chat_id, user_id, services[idx])
            elif data.startswith("apinum_range:"):
                sess = self._apinum.get(user_id) or {}
                ranges = sess.get("ranges") or []
                idx = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else -1
                prov = sess.get("prov") or "mk"
                if 0 <= idx < len(ranges):
                    if not self._provider_on(prov):
                        await self.send_message(chat_id, "⚠️ Ei API ekhon OFF. API Providers theke ON koro.")
                    else:
                        self._user_service[user_id] = sess.get("svc") or "Any Service"
                        await self._assign_and_reply(
                            chat_id, user_id,
                            range_name=ranges[idx][1],
                            service_name=sess.get("svc"),
                        )
            return

        if data.startswith("timer_set:") and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            self._user_state.pop(user_id, None)
            await self._process_number_timer(chat_id, data.split(":", 1)[1])
            return

        if data.startswith("lookup_sms:") and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            try:
                msg_id = int(data.split(":", 1)[1])
            except ValueError:
                return
            m = self.db.get_message_by_id(msg_id)
            if not m:
                await self.send_message(chat_id, "⚠️ SMS pawa gelo na.")
                return
            bdt = datetime.timezone(datetime.timedelta(hours=6))
            when = datetime.datetime.fromtimestamp(
                int(m.get("created_at") or 0), tz=bdt
            ).strftime("%d %b %Y %I:%M %p")
            await self.send_message(
                chat_id,
                (
                    "📩 <b>Full SMS</b>\n\n"
                    f"🧩 <b>Service:</b> {html.escape(str(m.get('source') or 'Unknown'))}\n"
                    f"📱 <b>Number:</b> <code>+{html.escape(str(m.get('number') or ''))}</code>\n"
                    f"🔑 <b>Code:</b> <code>{html.escape(str(m.get('otp') or '-'))}</code>\n"
                    f"🆔 <b>User ID:</b> <code>{m.get('user_id') or '-'}</code> | "
                    f"💰 +{float(m.get('user_earned_bdt') or 0):g} ৳\n"
                    f"🕒 {when}\n\n"
                    f"<blockquote>{html.escape(str(m.get('message') or ''))}</blockquote>"
                ),
            )
            return

        if data.startswith("lookup_more:") and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            parts = data.split(":")
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                return
            target_uid, offset = int(parts[1]), int(parts[2])
            details = self.db.get_user_code_details(target_uid, limit=10, offset=offset)
            sms_list = details["sms"]
            if not sms_list:
                await self.send_message(chat_id, "📩 Aro SMS nai.")
                return
            lines = [f"📩 <b>SMS {offset + 1}–{offset + len(sms_list)}</b> (mot {details['total']}):"]
            lines.extend(self._lookup_sms_lines(sms_list, start=offset + 1))
            lines.append("\nFull SMS dekhte niche button chap dao 👇")
            await self.send_message(
                chat_id, "\n".join(lines),
                reply_markup=self._lookup_sms_markup(target_uid, sms_list, offset, details["total"]),
            )
            return

        if data == "set_withdraw_pin":
            await self.answer_callback(cb_id)
            self._stop_profile_task(user_id)
            self._user_state[user_id] = "awaiting_pin_new"
            await self.send_message(
                chat_id,
                (
                    "🔐 <b>Set Withdraw PIN</b>\n\n"
                    "4 digit er PIN dao, jemon <code>1234</code>\n"
                    "PIN ta mone rekho — withdraw er somoy lagbe. "
                    "Vule gele Admin reset kore dite parbe."
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if data == "work_history":
            await self.answer_callback(cb_id, "📊 Generating Work History...")
            await self._send_work_history_xlsx(chat_id, user_id, full_name)
            return

        if data.startswith("api_toggle:") and self._is_admin(user_id):
            prov = data.split(":", 1)[1]
            if prov == "mk":
                if not self.mk.is_configured:
                    await self.answer_callback(cb_id, "⚠️ Set MK_API_KEY in Render Environment first!", show_alert=True)
                    return
                new_val = "off" if self._is_mk_console_enabled() else "on"
                self.db.set_setting("api_mk_console_enabled", new_val)
                self.db.set_setting("api_failover_active", "0")
                self._mk_consecutive_failures = 0
                await self.answer_callback(cb_id, f"MK Network: {new_val.upper()}")
            elif prov == "failover":
                if not (self.mk.is_configured and self.miahsms.is_configured):
                    await self.answer_callback(cb_id, "⚠️ Both MK_API_KEY and MIAHSMS_API_KEY are required!", show_alert=True)
                    return
                new_val = "off" if self._is_failover_enabled() else "on"
                self.db.set_setting("api_failover_enabled", new_val)
                if new_val == "off":
                    self.db.set_setting("api_failover_active", "0")
                await self.answer_callback(cb_id, f"Auto-Failover: {new_val.upper()}")
            elif prov == "miahsms":
                if not self.miahsms.is_configured:
                    await self.answer_callback(cb_id, "⚠️ Set MIAHSMS_API_KEY in Render Environment first!", show_alert=True)
                    return
                new_val = "off" if self._is_miahsms_console_enabled() else "on"
                self.db.set_setting("api_miahsms_console_enabled", new_val)
                await self.answer_callback(cb_id, f"MiahSMS: {new_val.upper()}")
                if new_val == "on":
                    asyncio.create_task(self.sync_miahsms_ranges())
            elif prov == "stex":
                if not self.stex.is_configured:
                    await self.answer_callback(cb_id, "⚠️ Set STEX_API_KEY in Render Environment first!", show_alert=True)
                    return
                new_val = "off" if self._is_stex_console_enabled() else "on"
                self.db.set_setting("api_stex_console_enabled", new_val)
                await self.answer_callback(cb_id, f"StexSMS: {new_val.upper()}")
                if new_val == "on":
                    asyncio.create_task(self.sync_stex_ranges())
            elif prov == "voltx":
                if not self.voltx.is_configured:
                    await self.answer_callback(cb_id, "⚠️ Set VOLTX_API_KEY in Render Environment first!", show_alert=True)
                    return
                new_val = "off" if self._is_voltx_console_enabled() else "on"
                self.db.set_setting("api_voltx_console_enabled", new_val)
                await self.answer_callback(cb_id, f"VoltxSMS: {new_val.upper()}")
                if new_val == "on":
                    asyncio.create_task(self.sync_voltx_ranges())
            elif prov == "ivas":
                if not self.ivas.is_configured:
                    await self.answer_callback(cb_id, "⚠️ Set IVAS_API_KEY in Render Environment first!", show_alert=True)
                    return
                new_val = "off" if self._is_ivas_console_enabled() else "on"
                self.db.set_setting("api_ivas_console_enabled", new_val)
                await self.answer_callback(cb_id, f"IVAS SMS: {new_val.upper()}")
                if new_val == "on":
                    asyncio.create_task(self.sync_ivas_numbers())
            else:
                await self.answer_callback(cb_id)
                return
            self._hot_ranges_cache.clear()
            if message_id:
                await self.edit_message_text(
                    chat_id,
                    message_id,
                    (
                        "🔌 <b>API Providers Control</b>\n"
                        "Tap any provider to turn it <b>ON</b> or <b>OFF</b>."
                    ),
                    reply_markup=self._admin_api_providers_keyboard(),
                )
            return

        if data == "api_test:ivas" and self._is_admin(user_id):
            await self.answer_callback(cb_id, "🔄 Syncing IVAS...")
            cnt, info_msg = await self.sync_ivas_numbers()
            msg_out = f"✅ <b>IVAS OK!</b> {html.escape(info_msg)}" if cnt > 0 else f"❌ <b>IVAS Error:</b> {html.escape(info_msg)}"
            await self.send_message(chat_id, msg_out)
            return

        if data == "api_test:miahsms" and self._is_admin(user_id):
            await self.answer_callback(cb_id, "🔄 Syncing MiahSMS...")
            cnt, info_msg = await self.sync_miahsms_ranges()
            msg_out = f"✅ <b>MiahSMS OK!</b> {html.escape(info_msg)}" if cnt > 0 else f"❌ <b>MiahSMS Error:</b> {html.escape(info_msg)}"
            await self.send_message(chat_id, msg_out)
            return

        if data == "api_test:stex" and self._is_admin(user_id):
            await self.answer_callback(cb_id, "🔄 Syncing StexSMS...")
            cnt, info_msg = await self.sync_stex_ranges()
            msg_out = f"✅ <b>StexSMS OK!</b> {html.escape(info_msg)}" if cnt > 0 else f"❌ <b>StexSMS Error:</b> {html.escape(info_msg)}"
            await self.send_message(chat_id, msg_out)
            return

        if data == "api_test:voltx" and self._is_admin(user_id):
            await self.answer_callback(cb_id, "🔄 Syncing VoltxSMS...")
            cnt, info_msg = await self.sync_voltx_ranges()
            msg_out = f"✅ <b>VoltxSMS OK!</b> {html.escape(info_msg)}" if cnt > 0 else f"❌ <b>VoltxSMS Error:</b> {html.escape(info_msg)}"
            await self.send_message(chat_id, msg_out)
            return

        if data == "api_mk_url" and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            if message_id:
                await self.edit_message_text(
                    chat_id,
                    message_id,
                    f"🌐 <b>Switch MK Network URL</b>\nCurrent: <code>{html.escape(self.mk.base_url)}</code>",
                    reply_markup=self._admin_mk_url_keyboard(),
                )
            return

        if data.startswith("api_mk_preset:") and self._is_admin(user_id):
            dom = data.split(":", 1)[1]
            new_url = self.mk.set_base_url(f"https://{dom}/api/v3/public")
            self.mk_api_base = new_url
            self.db.set_setting("mk_api_base_url", new_url)
            self._mk_consecutive_failures = 0
            await self.answer_callback(cb_id, f"✅ Switched to {dom}")
            if message_id:
                await self.edit_message_text(
                    chat_id,
                    message_id,
                    f"🌐 <b>Switch MK Network URL</b>\nCurrent: <code>{html.escape(new_url)}</code>",
                    reply_markup=self._admin_mk_url_keyboard(),
                )
            return

        if data == "api_mk_custom" and self._is_admin(user_id):
            self._user_state[user_id] = "awaiting_mk_url"
            await self.answer_callback(cb_id)
            await self.send_message(
                chat_id,
                (
                    "✏️ <b>Enter Custom MK Network URL</b>\n\n"
                    f"Current: <code>{html.escape(self.mk.base_url)}</code>\n"
                    "Send new domain or URL (e.g. <code>https://v1mknetwork.com</code>):"
                ),
                reply_markup=cancel_keyboard(),
            )
            return

        if data == "api_providers_back" and self._is_admin(user_id):
            await self.answer_callback(cb_id)
            if message_id:
                await self.edit_message_text(
                    chat_id,
                    message_id,
                    "🔌 <b>API Providers Control</b>\nTap any provider to turn it <b>ON</b> or <b>OFF</b>.",
                    reply_markup=self._admin_api_providers_keyboard(),
                )
            return

        if data.startswith("radar_") and not self._is_admin(user_id):
            await self.answer_callback(cb_id, "⚠️ Live Radar is for Admin only.", show_alert=True)
            return

        if data in ("radar_main", "radar_refresh"):
            text, markup = self._render_radar_main()
            await self.answer_callback(cb_id, "🔄 Refreshed!" if data == "radar_refresh" else "")
            if message_id:
                await self.edit_message_text(chat_id, message_id, text, reply_markup=markup)
            return

        if data == "radar_close":
            await self.answer_callback(cb_id)
            if message_id:
                res = await self.tg_call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
                if not res or not res.get("ok"):
                    await self.edit_message_text(chat_id, message_id, "❌ <b>Network Traffic closed.</b>")
            return

        if data.startswith("radar_svc:"):
            svc_q = data.split(":", 1)[1]
            text, markup = self._render_radar_service(svc_q)
            await self.answer_callback(cb_id)
            if message_id:
                await self.edit_message_text(chat_id, message_id, text, reply_markup=markup)
            return

        if data.startswith("radar_cty:"):
            payload = data.split(":", 1)[1]
            if "|" in payload:
                svc_q, cty_k = payload.split("|", 1)
                text, markup = self._render_radar_country(svc_q, cty_k)
                await self.answer_callback(cb_id)
                if message_id:
                    await self.edit_message_text(chat_id, message_id, text, reply_markup=markup)
            else:
                await self.answer_callback(cb_id)
            return

        if data.startswith("radar_get:"):
            payload = data.split(":", 1)[1]
            parts = payload.split("|", 2)
            prov = parts[0].strip().lower() if len(parts) >= 1 else ""
            rng_code = parts[1].strip() if len(parts) >= 2 else ""
            svc_q = parts[2].strip() if len(parts) >= 3 else "All Platforms"
            await self.answer_callback(cb_id, "⏳ Getting 2 numbers...")
            if not rng_code:
                return
            pref_map = {"voltx": "VX:", "stex": "SX:", "miahsms": "MS:"}
            panel_on = {
                "voltx": self._is_voltx_enabled,
                "stex": self._is_stex_enabled,
                "miahsms": self._is_miahsms_enabled,
                "mk": self._is_mk_enabled,
            }
            if prov in panel_on and not panel_on[prov]():
                await self.send_message(
                    chat_id,
                    "⚠️ This panel is turned <b>OFF</b> right now. Try another range from Live Radar.",
                )
                return
            cands = self._find_custom_range_candidates(rng_code, allow_all=self._is_admin(user_id))

            def _cand_panel(c: str) -> str:
                for k, pfx in pref_map.items():
                    if c.startswith(pfx):
                        return k
                return "mk"

            if prov in pref_map:
                # Panel-locked: only this same panel's ranges, never another panel
                target_rng = f"{pref_map[prov]}{rng_code}"
                fallbacks = [c for c in cands if c != target_rng and _cand_panel(c) == prov]
            elif prov == "mk":
                target_rng = rng_code
                fallbacks = [c for c in cands if c != target_rng and _cand_panel(c) == "mk"]
            else:
                target_rng = cands[0] if cands else rng_code
                fallbacks = cands[1:] if len(cands) > 1 else []
            if not self._is_admin(user_id) and (
                not self._service_visible(svc_q or "All Platforms")
                or not self._range_visible(target_rng)
            ):
                await self.send_message(
                    chat_id,
                    "⚠️ This service/range is not available right now. Try another range from Live Radar.",
                )
                return
            fallbacks = [c for c in fallbacks if self._range_visible(c)]
            await self._assign_and_reply(
                chat_id,
                user_id,
                range_name=target_rng,
                service_name=svc_q or "All Platforms",
                changed=True,
                requested_count=2,
                fallback_ranges=fallbacks[:3],
            )
            return

        if data.startswith("wm_toggle:") and self._is_admin(user_id):
            method = data.split(":", 1)[1]
            if method in _WITHDRAW_METHODS:
                cur = self._is_withdraw_method_enabled(method)
                new_val = "off" if cur else "on"
                self.db.set_setting(f"wm_{method}", new_val)
                await self.answer_callback(cb_id, f"{method}: {new_val.upper()}")
                if message_id:
                    await self.edit_message_text(
                        chat_id,
                        message_id,
                        "💳 <b>Withdraw Payment Methods</b>\nTap any method below to turn it <b>ON</b> or <b>OFF</b>:",
                        reply_markup=self._admin_withdraw_methods_keyboard(),
                    )
            else:
                await self.answer_callback(cb_id)
            return

        if data == "withdraw_cancel":
            self._user_state.pop(user_id, None)
            self._withdraw_method.pop(user_id, None)
            self._withdraw_amount.pop(user_id, None)
            self._withdraw_account.pop(user_id, None)
            if self._user_state.get(user_id) == "awaiting_withdraw_pin":
                self._user_state.pop(user_id, None)
            await self.answer_callback(cb_id, "Cancelled")
            if message_id:
                await self.edit_message_text(chat_id, message_id, "❌ Withdrawal cancelled.")
            return

        if data.startswith("withdraw_method:"):
            method = data.split(":", 1)[1]
            if not self._is_withdraw_method_enabled(method):
                await self.answer_callback(
                    cb_id,
                    f"⚠️ {method} is currently turned OFF by Admin.",
                    show_alert=True,
                )
                return
            bal = round(self.db.get_user_balance(user_id), 2)
            min_wd = self._get_min_withdraw()
            if bal < min_wd:
                await self.answer_callback(
                    cb_id,
                    f"⚠️ Minimum withdraw is {min_wd:.1f} ৳. Your balance: {bal:.1f} ৳",
                    show_alert=True,
                )
                return
            self._withdraw_method[user_id] = method
            self._user_state[user_id] = "awaiting_withdraw_amount"
            await self.answer_callback(cb_id)
            bal_str = f"{bal:.2f}" if round(bal, 2) != round(bal, 1) else f"{bal:.1f}"
            cancel_inline = {"inline_keyboard": [[{"text": "Cancel", "callback_data": "withdraw_cancel", "style": "danger"}]]}
            prompt_text = (
                f"💳 <b>{html.escape(method)} Withdrawal</b>\n\n"
                f"💰 <b>Available Balance:</b> <code>{bal_str} ৳</code>\n"
                f"🔐 <b>Minimum Withdraw:</b> <code>{min_wd:.1f} ৳</code>\n\n"
                "✏️ Enter the <b>Amount</b> you want to withdraw (e.g. <code>200</code>):"
            )
            if message_id:
                await self.edit_message_text(chat_id, message_id, prompt_text, reply_markup=cancel_inline)
            else:
                await self.send_message(chat_id, prompt_text, reply_markup=cancel_inline)
            return

        if data.startswith("wd_approve:") and self._is_admin(user_id):
            parts = data.split(":")
            if len(parts) == 2 and parts[1].isdigit():
                wd_id = int(parts[1])
                req = self.db.get_withdraw_request(wd_id)
                if not req:
                    await self.answer_callback(cb_id, "⚠️ Request not found.", show_alert=True)
                    return
                if req["status"] != "pending":
                    await self.answer_callback(cb_id, f"⚠️ Already {req['status']}!", show_alert=True)
                    return
                target_uid = int(req["user_id"])
                amt = float(req["amount_bdt"])
                method = str(req["method"])
                cur_bal = round(self.db.get_user_balance(target_uid), 2)
                if cur_bal < amt:
                    await self.answer_callback(
                        cb_id,
                        f"⚠️ User balance ({cur_bal:.2f} ৳) is lower than {amt:.2f} ৳!",
                        show_alert=True,
                    )
                    return
                if not self.db.resolve_withdraw_request(wd_id, "approved"):
                    await self.answer_callback(cb_id, "⚠️ Already processed!", show_alert=True)
                    return
                new_bal = self.db.adjust_user_balance(target_uid, "add", -amt)
                rem = round(new_bal or 0.0, 2)
                amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
                rem_str = f"{rem:.2f}" if round(rem, 2) != round(rem, 1) else f"{rem:.1f}"
                await self.answer_callback(cb_id, "✅ Approved & deducted!")
                orig_text = msg.get("text") or f"💸 Withdrawal Request #{wd_id}"
                if message_id:
                    await self.edit_message_text(
                        chat_id,
                        message_id,
                        f"{html.escape(orig_text)}\n\n✅ <b>APPROVED</b> (Remaining: <code>{rem_str} ৳</code>)",
                    )
                await self.send_message(
                    target_uid,
                    (
                        "✅ <b>Withdrawal Approved!</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        f"💰 <b>Remaining Balance:</b> <code>{rem_str} ৳</code>"
                    ),
                )
            elif len(parts) == 4 and parts[1].isdigit():
                target_uid = int(parts[1])
                amt = float(parts[2])
                method = parts[3]
                cur_bal = round(self.db.get_user_balance(target_uid), 2)
                if cur_bal < amt:
                    await self.answer_callback(
                        cb_id,
                        f"⚠️ User balance ({cur_bal:.2f} ৳) is lower than {amt:.2f} ৳!",
                        show_alert=True,
                    )
                    return
                new_bal = self.db.adjust_user_balance(target_uid, "add", -amt)
                rem = round(new_bal or 0.0, 2)
                amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
                rem_str = f"{rem:.2f}" if round(rem, 2) != round(rem, 1) else f"{rem:.1f}"
                await self.answer_callback(cb_id, "✅ Approved & deducted!")
                orig_text = msg.get("text") or "💸 Withdrawal Request"
                if message_id:
                    await self.edit_message_text(
                        chat_id,
                        message_id,
                        f"{html.escape(orig_text)}\n\n✅ <b>APPROVED</b> (Remaining: <code>{rem_str} ৳</code>)",
                    )
                await self.send_message(
                    target_uid,
                    (
                        "✅ <b>Withdrawal Approved!</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        f"💰 <b>Remaining Balance:</b> <code>{rem_str} ৳</code>"
                    ),
                )
            else:
                await self.answer_callback(cb_id)
            return

        if data.startswith("wd_reject:") and self._is_admin(user_id):
            parts = data.split(":")
            if len(parts) == 2 and parts[1].isdigit():
                wd_id = int(parts[1])
                req = self.db.get_withdraw_request(wd_id)
                if not req:
                    await self.answer_callback(cb_id, "⚠️ Request not found.", show_alert=True)
                    return
                if not self.db.resolve_withdraw_request(wd_id, "rejected"):
                    await self.answer_callback(cb_id, f"⚠️ Already {req['status']}!", show_alert=True)
                    return
                target_uid = int(req["user_id"])
                amt = float(req["amount_bdt"])
                method = str(req["method"])
                amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
                await self.answer_callback(cb_id, "❌ Rejected")
                orig_text = msg.get("text") or f"💸 Withdrawal Request #{wd_id}"
                if message_id:
                    await self.edit_message_text(
                        chat_id,
                        message_id,
                        f"{html.escape(orig_text)}\n\n❌ <b>REJECTED</b>",
                    )
                await self.send_message(
                    target_uid,
                    (
                        "❌ <b>Withdrawal Rejected</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        "💬 Please contact <b>Support</b> if you have questions."
                    ),
                )
            elif len(parts) == 4 and parts[1].isdigit():
                target_uid = int(parts[1])
                amt = float(parts[2])
                method = parts[3]
                amt_str = f"{amt:.2f}" if round(amt, 2) != round(amt, 1) else f"{amt:.1f}"
                await self.answer_callback(cb_id, "❌ Rejected")
                orig_text = msg.get("text") or "💸 Withdrawal Request"
                if message_id:
                    await self.edit_message_text(
                        chat_id,
                        message_id,
                        f"{html.escape(orig_text)}\n\n❌ <b>REJECTED</b>",
                    )
                await self.send_message(
                    target_uid,
                    (
                        "❌ <b>Withdrawal Rejected</b>\n\n"
                        f"💳 <b>Method:</b> {html.escape(method)}\n"
                        f"💵 <b>Amount:</b> <code>{amt_str} ৳</code>\n"
                        "💬 Please contact <b>Support</b> if you have questions."
                    ),
                )
            else:
                await self.answer_callback(cb_id)
            return

        if data == "change_same_range":
            await self.answer_callback(cb_id)
            rng = self._last_range.get(user_id)
            svc = self._user_service.get(user_id)
            if not rng:
                mk_req = self.db.get_latest_mk_request_for_user(user_id)
                current = None if mk_req else self.db.get_user_number(user_id)
                rng = (mk_req.get("range_code") or mk_req.get("country")) if mk_req else (current["range_name"] if current else None)
                svc = svc or (mk_req.get("service_name") if mk_req else None)
            await self._assign_and_reply(
                chat_id,
                user_id,
                range_name=rng,
                service_name=svc,
                changed=True,
                edit_message_id=int(message_id) if message_id else None,
            )
            return

        if data == "toggle_cc":
            await self.answer_callback(cb_id)
            if not message_id:
                return
            card_reqs = self.db.get_mk_requests_by_card(user_id, int(message_id))
            if card_reqs:
                nums = [r["number"] for r in card_reqs]
                cty = card_reqs[0].get("country", "")
                svc = self._user_service.get(user_id) or card_reqs[0].get("service_name") or "All Platforms"
            else:
                mk_req = self.db.get_latest_mk_request_for_user(user_id)
                current = self.db.get_user_number(user_id)
                active_num = (mk_req["number"] if mk_req else None) or (current["number"] if current else None)
                if not active_num:
                    return
                nums = [active_num]
                cty = (mk_req.get("country") if mk_req else "") or (current.get("range_name") if current else "")
                svc = self._user_service.get(user_id) or (mk_req.get("service_name") if mk_req else None) or "All Platforms"

            cc_removed = not self._user_cc_removed.get(user_id, False)
            self._user_cc_removed[user_id] = cc_removed
            await self.edit_message_reply_markup(
                chat_id,
                int(message_id),
                number_card_inline_keyboard(
                    service_name=svc,
                    numbers=nums,
                    cc_removed=cc_removed,
                    otp_group_url=self.otp_group_url,
                    country=cty,
                ),
            )
            return

        if data == "fake_name_next":
            await self.answer_callback(cb_id)
            fn_text, fn_markup = _build_fake_name_card()
            if message_id:
                await self.edit_message_text(chat_id, int(message_id), fn_text, reply_markup=fn_markup)
            else:
                await self.send_message(chat_id, fn_text, reply_markup=fn_markup)
            return

        if data == "back_to_menu":
            await self.answer_callback(cb_id)
            self._user_state.pop(user_id, None)
            is_admin = self._is_admin(user_id)
            await self.send_message(
                chat_id,
                "🏠 <b>Main Menu</b>",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        await self.answer_callback(cb_id)

    @staticmethod
    def _extract_items(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for key in ("items", "results", "ranges", "records", "radar", "data", "list"):
                val = data.get(key)
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
        return []

    async def _pick_mk_range(self, range_hint: str | None, service_name: str | None) -> str | None:
        """Resolve a range code from user hint, /radar, or /access_list."""
        if range_hint:
            cleaned = range_hint.strip()
            # If user pasted an actual range code like 23276345XXX or 6281234XXX
            if sum(ch.isdigit() for ch in cleaned) >= 4:
                return cleaned
            # Otherwise search /access_list by country/query
            try:
                acc = await self.mk.access_list(q=cleaned, limit=50)
                items = self._extract_items(acc)
                if not items:
                    acc = await self.mk.access_list(country=cleaned, limit=50)
                    items = self._extract_items(acc)
                for item in items:
                    rng = item.get("range") or item.get("range_code") or item.get("prefix")
                    if rng:
                        return str(rng)
            except MKNetworkError:
                pass
            return cleaned

        # Pick top active range from /radar for the selected service
        q_val = service_name if (service_name and service_name != "Any Service") else None
        try:
            radar_data = await self.mk.radar(q=q_val, limit=100, charts=True)
            for item in self._extract_items(radar_data):
                rng = item.get("range") or item.get("range_code") or item.get("prefix")
                if rng:
                    return str(rng)
            # If no match for specific service in /radar, try general /radar
            if q_val:
                radar_all = await self.mk.radar(limit=50, charts=False)
                for item in self._extract_items(radar_all):
                    rng = item.get("range") or item.get("range_code") or item.get("prefix")
                    if rng:
                        return str(rng)
        except MKNetworkError:
            pass

        # Fallback to /access_list (prefer health=excellent first)
        try:
            acc = await self.mk.access_list(health="excellent", limit=100)
            items = self._extract_items(acc)
            if not items:
                acc = await self.mk.access_list(limit=100)
                items = self._extract_items(acc)
            for item in items:
                rng = item.get("range") or item.get("range_code") or item.get("prefix")
                if rng:
                    return str(rng)
        except MKNetworkError:
            pass
        return None

    async def _pick_miahsms_range(self, range_hint: str | None, service_name: str | None) -> str | None:
        """Resolve a MiahSMS range code (e.g. 26134XXX) from hint, dynamic_ranges, or /api/liveaccess."""
        if range_hint:
            cleaned = range_hint.strip()
            if sum(ch.isdigit() for ch in cleaned) >= 4:
                up = cleaned.upper()
                return up if up.endswith("XXX") else f"{up}XXX"
            dyn = self.db.get_dynamic_ranges()
            cat = find_country_by_label(cleaned, dynamic_rows=dyn)
            if cat and cat.range_code:
                up = cat.range_code.strip().upper()
                return up if up.endswith("XXX") else f"{up}XXX"
            for row in dyn:
                if row.get("is_active") and cleaned.lower() in str(row.get("country") or "").lower():
                    up = str(row["range_code"]).strip().upper()
                    return up if up.endswith("XXX") else f"{up}XXX"

        svc_q = (service_name or "").strip().lower()
        for row in self.db.get_dynamic_ranges():
            if not row.get("is_active"):
                continue
            svcs = str(row.get("services") or "").lower()
            if not svc_q or svc_q == "any service" or svc_q == "all platforms" or svc_q in svcs:
                up = str(row["range_code"]).strip().upper()
                return up if up.endswith("XXX") else f"{up}XXX"

        try:
            acc = await self.miahsms.live_access()
            for svc_obj in acc.get("services") or []:
                sid = str(svc_obj.get("sid") or "").strip().lower()
                if not svc_q or svc_q in ("any service", "all platforms") or svc_q == sid:
                    ranges = svc_obj.get("ranges") or []
                    if ranges:
                        return str(ranges[0]).strip().upper()
        except MiahSMSError:
            pass
        return None

    async def _pick_2oo9_range(
        self,
        api_client: StexSMSClient,
        prefix: str,
        range_hint: str | None,
        service_name: str | None,
    ) -> str | None:
        """Resolve a StexSMS/VoltxSMS range code from hint, dynamic_ranges, or /liveaccess."""
        if range_hint:
            cleaned = range_hint.strip()
            if sum(ch.isdigit() for ch in cleaned) >= 4:
                return cleaned.upper()
            dyn = [r for r in self.db.get_dynamic_ranges() if str(r["range_code"]).startswith(prefix)]
            cat = find_country_by_label(cleaned, dynamic_rows=dyn, service_name=service_name)
            if cat and cat.range_code:
                rc = cat.range_code.strip().upper()
                return rc[len(prefix):] if rc.startswith(prefix) else rc
            for row in dyn:
                if row.get("is_active") and cleaned.lower() in str(row.get("country") or "").lower():
                    rc = str(row["range_code"]).strip().upper()
                    return rc[len(prefix):] if rc.startswith(prefix) else rc

        svc_q = (service_name or "").strip().lower()
        for row in self.db.get_dynamic_ranges():
            rc_full = str(row["range_code"]).strip().upper()
            if not row.get("is_active") or not rc_full.startswith(prefix):
                continue
            svcs = str(row.get("services") or "").lower()
            if not svc_q or svc_q in ("any service", "all platforms") or svc_q in svcs:
                return rc_full[len(prefix):]

        try:
            acc = await api_client.live_access()
            for svc_obj in (acc.get("data") or {}).get("services") or acc.get("services") or []:
                sid = str(svc_obj.get("sid") or "").strip().lower()
                if not svc_q or svc_q in ("any service", "all platforms") or svc_q == sid:
                    ranges = svc_obj.get("ranges") or []
                    if ranges:
                        return str(ranges[0]).strip().upper()
        except StexSMSError:
            pass
        return None

    async def _assign_2oo9_and_reply(
        self,
        *,
        chat_id: int,
        user_id: int,
        is_admin: bool,
        svc: str,
        provider_key: str,
        api_client: StexSMSClient,
        prefix: str,
        range_name: str | None = None,
        service_name: str | None = None,
        changed: bool = False,
        edit_message_id: int | None = None,
        requested_count: int | None = None,
        fallback_ranges: list[str] | None = None,
        _is_fallback: bool = False,
    ) -> None:
        user_limit = max(1, min(15, requested_count)) if requested_count is not None else self.db.get_user_number_limit(user_id)
        if not is_admin and not _is_fallback:
            rem = self._check_cooldown(user_id, seconds=1.0)
            if rem > 0:
                await self.send_message(
                    chat_id,
                    f"⏳ Please wait <b>{int(rem) + 1}s</b> before requesting another number.",
                )
                return

        if not changed and range_name is None and service_name is None:
            existing = self.db.get_latest_mk_request_for_user(user_id)
            if existing:
                cc_removed = self._user_cc_removed.get(user_id, False)
                _, c_disp = format_country_with_flag(existing["country"], existing["number"])
                await self.send_message(
                    chat_id,
                    (
                        f"📱 <b>Service:</b> {html.escape(svc)}\n"
                        f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
                        "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
                        "will be sent to your inbox.\n\n"
                        "<b>ACTIVE NUMBER</b>"
                    ),
                    reply_markup=number_card_inline_keyboard(
                        service_name=svc,
                        numbers=[existing["number"]],
                        cc_removed=cc_removed,
                        otp_group_url=self.otp_group_url,
                        country=existing["country"],
                    ),
                )
                return

        loading_task: asyncio.Task[dict[str, Any] | None] | None = None
        if not edit_message_id:
            loading_task = asyncio.create_task(
                self.send_message(
                    chat_id,
                    "⏳ <b>Getting your number...</b>",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            )

        target_range = await self._pick_2oo9_range(api_client, prefix, range_name, svc)
        loading_msg_id: int | None = None
        if not target_range:
            if fallback_ranges:
                await self._assign_and_reply(
                    chat_id,
                    user_id,
                    range_name=fallback_ranges[0],
                    service_name=service_name,
                    changed=changed,
                    edit_message_id=loading_msg_id or edit_message_id,
                    requested_count=requested_count,
                    fallback_ranges=fallback_ranges[1:],
                    _is_fallback=True,
                )
                return
            if loading_task:
                loading_res = await loading_task
                loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
            if loading_msg_id:
                await self.edit_message_text(chat_id, loading_msg_id, "⚠️ No active range found right now. Please try again later.")
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ No active range found right now. Please try again later.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        async def _reserve_one() -> dict[str, Any] | StexSMSError:
            async with self._mk_reserve_sem:
                try:
                    return await api_client.get_number(target_range)
                except StexSMSError as exc:
                    return exc

        batch_results = await asyncio.gather(*(_reserve_one() for _ in range(user_limit)))
        if loading_task:
            loading_res = await loading_task
            loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
        success_items = [r for r in batch_results if isinstance(r, dict)]
        if not success_items:
            if fallback_ranges:
                await self._assign_and_reply(
                    chat_id,
                    user_id,
                    range_name=fallback_ranges[0],
                    service_name=service_name,
                    changed=changed,
                    edit_message_id=loading_msg_id or edit_message_id,
                    requested_count=requested_count,
                    fallback_ranges=fallback_ranges[1:],
                    _is_fallback=True,
                )
                return
            first_err = next((r for r in batch_results if isinstance(r, StexSMSError)), None)
            err_msg = (
                f"⚠️ {api_client.provider_label} ({first_err.status_code}): <code>{html.escape(first_err.message)}</code>"
                if (is_admin and first_err)
                else "⚠️ No numbers available for this country right now. Please try another country."
            )
            if loading_msg_id:
                await self.edit_message_text(chat_id, loading_msg_id, err_msg)
            else:
                await self.send_message(
                    chat_id,
                    err_msg,
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        base_req_id = int(time.time() * 1000) * 100
        exp_iso = (
            datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        allocated: list[tuple[int, str, str, str]] = []
        for idx, res in enumerate(success_items):
            full_num = str(res.get("no_plus_number") or res.get("full_number") or "").lstrip("+")
            cty = str(res.get("country") or target_range)
            if full_num:
                allocated.append((base_req_id + idx, full_num, cty, exp_iso))

        if not allocated:
            if loading_msg_id:
                await self.edit_message_text(chat_id, loading_msg_id, "⚠️ Could not reserve numbers right now. Please try again.")
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ Could not reserve numbers right now. Please try again.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        country = allocated[0][2]
        nums_only = [a[1] for a in allocated]
        cc_removed = self._user_cc_removed.get(user_id, False)
        _, c_disp = format_country_with_flag(country, nums_only[0])
        card_text = (
            f"📱 <b>Service:</b> {html.escape(svc)}\n"
            f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
            "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
            "will be sent to your inbox.\n\n"
            "<b>NEW NUMBER</b>"
        )
        card_markup = number_card_inline_keyboard(
            service_name=svc,
            numbers=nums_only,
            cc_removed=cc_removed,
            otp_group_url=self.otp_group_url,
            country=country,
        )
        if edit_message_id:
            edit_res = await self.edit_message_text(chat_id, edit_message_id, card_text, reply_markup=card_markup)
            if edit_res and edit_res.get("ok"):
                card_msg_id = edit_message_id
            else:
                sent_res = await self.send_message(chat_id, card_text, reply_markup=card_markup)
                card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)
        else:
            if loading_msg_id:
                _, sent_res = await asyncio.gather(
                    self.edit_message_text(chat_id, loading_msg_id, "✅ <b>Number Ready</b>"),
                    self.send_message(chat_id, card_text, reply_markup=card_markup),
                )
            else:
                _, sent_res = await asyncio.gather(
                    self.send_message(
                        chat_id,
                        "✅ <b>Number Ready</b>",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    ),
                    self.send_message(chat_id, card_text, reply_markup=card_markup),
                )
            card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)

        self._last_range[user_id] = f"{prefix}{target_range}"
        batch_rows = [
            (req_id, user_id, full_num, cty, target_range, svc, exp, card_msg_id, provider_key)
            for req_id, full_num, cty, exp in allocated
        ]
        asyncio.create_task(asyncio.to_thread(self.db.save_mk_requests_batch, batch_rows))

    async def _assign_and_reply(
        self,
        chat_id: int,
        user_id: int,
        range_name: str | None = None,
        service_name: str | None = None,
        changed: bool = False,
        edit_message_id: int | None = None,
        requested_count: int | None = None,
        fallback_ranges: list[str] | None = None,
        _is_fallback: bool = False,
    ) -> None:
        is_admin = self._is_admin(user_id)
        svc = service_name or self._user_service.get(user_id) or "Any Service"
        forced_provider: str | None = None
        if range_name:
            if range_name.startswith("SX:"):
                forced_provider = "stex"
                range_name = range_name[3:]
            elif range_name.startswith("MS:"):
                forced_provider = "miahsms"
                range_name = range_name[3:]
            elif range_name.startswith("VX:"):
                forced_provider = "voltx"
                range_name = range_name[3:]
            elif range_name.startswith("IV:"):
                forced_provider = "ivas"
                range_name = range_name[3:]

        # API Number: shudhu ON API thekei number jabe (1ta ON thakle shudhu shetai)
        _prov_key = forced_provider or "mk"
        if not self._provider_on(_prov_key):
            if fallback_ranges:
                await self._assign_and_reply(
                    chat_id, user_id, range_name=fallback_ranges[0],
                    service_name=service_name, changed=changed,
                    edit_message_id=edit_message_id, requested_count=requested_count,
                    fallback_ranges=fallback_ranges[1:], _is_fallback=True,
                )
            else:
                await self.send_message(
                    chat_id,
                    "⚠️ Ei API ekhon OFF ache, tai number deya jacche na. ON API theke try koro.",
                    reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                )
            return

        async def _try_fallback(edit_id: int | None = None) -> bool:
            """Try the next range/API (e.g. Nigeria on another panel)."""
            if not fallback_ranges:
                return False
            await self._assign_and_reply(
                chat_id,
                user_id,
                range_name=fallback_ranges[0],
                service_name=service_name,
                changed=changed,
                edit_message_id=edit_id or edit_message_id,
                requested_count=requested_count,
                fallback_ranges=fallback_ranges[1:],
                _is_fallback=True,
            )
            return True

        if self._is_mk_enabled() and forced_provider is None:
            user_limit = max(1, min(15, requested_count)) if requested_count is not None else self.db.get_user_number_limit(user_id)
            if not is_admin and not _is_fallback:
                rem = self._check_cooldown(user_id, seconds=1.0)
                if rem > 0:
                    await self.send_message(
                        chat_id,
                        f"⏳ Please wait <b>{int(rem) + 1}s</b> before requesting another number.",
                    )
                    return

            if not changed and range_name is None and service_name is None:
                existing = self.db.get_latest_mk_request_for_user(user_id)
                if existing:
                    cc_removed = self._user_cc_removed.get(user_id, False)
                    _, c_disp = format_country_with_flag(existing["country"], existing["number"])
                    await self.send_message(
                        chat_id,
                        (
                            f"📱 <b>Service:</b> {html.escape(svc)}\n"
                            f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
                            "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
                            "will be sent to your inbox.\n\n"
                            "<b>ACTIVE NUMBER</b>"
                        ),
                        reply_markup=number_card_inline_keyboard(
                            service_name=svc,
                            numbers=[existing["number"]],
                            cc_removed=cc_removed,
                            otp_group_url=self.otp_group_url,
                            country=existing["country"],
                        ),
                    )
                    return

            loading_task: asyncio.Task[dict[str, Any] | None] | None = None
            if not edit_message_id:
                loading_task = asyncio.create_task(
                    self.send_message(
                        chat_id,
                        "⏳ <b>Getting your number...</b>",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                )

            target_range = await self._pick_mk_range(range_name, svc)
            loading_msg_id: int | None = None
            if not target_range:
                if loading_task:
                    loading_res = await loading_task
                    loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
                if await _try_fallback(loading_msg_id):
                    return
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, "⚠️ No active range found right now. Please try again later.")
                else:
                    await self.send_message(
                        chat_id,
                        "⚠️ No active range found right now. Please try again later.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return

            async def _reserve_one() -> dict[str, Any] | MKNetworkError:
                async with self._mk_reserve_sem:
                    for attempt in range(2):
                        try:
                            return await self.mk.get_number(target_range)
                        except MKNetworkError as exc:
                            if exc.status_code == 429 and attempt == 0:
                                await asyncio.sleep(0.6)
                                continue
                            return exc
                return MKNetworkError(500, "Failed to reserve")

            batch_results = await asyncio.gather(*(_reserve_one() for _ in range(user_limit)))
            if loading_task:
                loading_res = await loading_task
                loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
            success_items = [r for r in batch_results if isinstance(r, dict)]
            if not success_items:
                if await _try_fallback(loading_msg_id):
                    return
                first_err = next((r for r in batch_results if isinstance(r, MKNetworkError)), None)
                if first_err and first_err.status_code >= 500:
                    self._mk_consecutive_failures += 1
                    if self._mk_consecutive_failures >= 2 and await self.trigger_mk_failover(f"HTTP {first_err.status_code}"):
                        await self._assign_and_reply(
                            chat_id,
                            user_id,
                            range_name=range_name,
                            service_name=service_name,
                            changed=changed,
                            edit_message_id=loading_msg_id or edit_message_id,
                            requested_count=requested_count,
                            fallback_ranges=fallback_ranges,
                            _is_fallback=True,
                        )
                        return
                    err_msg = (
                        f"⚠️ MK Error ({first_err.status_code}): <code>{html.escape(first_err.message)}</code>"
                        if is_admin
                        else "⚠️ No numbers available for this country right now. Please try another country."
                    )
                    if loading_msg_id:
                        await self.edit_message_text(chat_id, loading_msg_id, err_msg)
                    else:
                        await self.send_message(
                            chat_id,
                            err_msg,
                            reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                        )
                    return
                err_msg = (
                    f"⚠️ MK Error ({first_err.status_code}): <code>{html.escape(first_err.message)}</code>"
                    if (is_admin and first_err)
                    else "⚠️ No numbers available for this country right now. Please try another country."
                )
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, err_msg)
                else:
                    await self.send_message(
                        chat_id,
                        err_msg,
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return
            self._mk_consecutive_failures = 0

            allocated: list[tuple[int, str, str, str]] = []
            for res in success_items:
                req_id = int(res.get("request_id", 0))
                full_num = str(res.get("full_number") or res.get("number") or "").lstrip("+")
                cty = str(res.get("country") or target_range)
                exp = str(res.get("expires_at") or "")
                if req_id and full_num:
                    allocated.append((req_id, full_num, cty, exp))

            if not allocated:
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, "⚠️ Could not reserve numbers right now. Please try again.")
                else:
                    await self.send_message(
                        chat_id,
                        "⚠️ Could not reserve numbers right now. Please try again.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return

            country = allocated[0][2]
            nums_only = [a[1] for a in allocated]
            cc_removed = self._user_cc_removed.get(user_id, False)
            _, c_disp = format_country_with_flag(country, nums_only[0])
            card_text = (
                f"📱 <b>Service:</b> {html.escape(svc)}\n"
                f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
                "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
                "will be sent to your inbox.\n\n"
                "<b>NEW NUMBER</b>"
            )
            card_markup = number_card_inline_keyboard(
                service_name=svc,
                numbers=nums_only,
                cc_removed=cc_removed,
                otp_group_url=self.otp_group_url,
                country=country,
            )
            if edit_message_id:
                edit_res = await self.edit_message_text(chat_id, edit_message_id, card_text, reply_markup=card_markup)
                if edit_res and edit_res.get("ok"):
                    card_msg_id = edit_message_id
                else:
                    sent_res = await self.send_message(chat_id, card_text, reply_markup=card_markup)
                    card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)
            else:
                if loading_msg_id:
                    _, sent_res = await asyncio.gather(
                        self.edit_message_text(chat_id, loading_msg_id, "✅ <b>Number Ready</b>"),
                        self.send_message(chat_id, card_text, reply_markup=card_markup),
                    )
                else:
                    _, sent_res = await asyncio.gather(
                        self.send_message(
                            chat_id,
                            "✅ <b>Number Ready</b>",
                            reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                        ),
                        self.send_message(chat_id, card_text, reply_markup=card_markup),
                    )
                card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)

            self._last_range[user_id] = target_range
            batch_rows = [
                (req_id, user_id, full_num, cty, target_range, svc, exp, card_msg_id, "mk")
                for req_id, full_num, cty, exp in allocated
            ]
            asyncio.create_task(asyncio.to_thread(self.db.save_mk_requests_batch, batch_rows))
            return

        if self._is_miahsms_enabled() and forced_provider in (None, "miahsms"):
            user_limit = self.db.get_user_number_limit(user_id)
            if not is_admin and not _is_fallback:
                rem = self._check_cooldown(user_id, seconds=1.0)
                if rem > 0:
                    await self.send_message(
                        chat_id,
                        f"⏳ Please wait <b>{int(rem) + 1}s</b> before requesting another number.",
                    )
                    return

            if not changed and range_name is None and service_name is None:
                existing = self.db.get_latest_mk_request_for_user(user_id)
                if existing:
                    cc_removed = self._user_cc_removed.get(user_id, False)
                    _, c_disp = format_country_with_flag(existing["country"], existing["number"])
                    await self.send_message(
                        chat_id,
                        (
                            f"📱 <b>Service:</b> {html.escape(svc)}\n"
                            f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
                            "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
                            "will be sent to your inbox.\n\n"
                            "<b>ACTIVE NUMBER</b>"
                        ),
                        reply_markup=number_card_inline_keyboard(
                            service_name=svc,
                            numbers=[existing["number"]],
                            cc_removed=cc_removed,
                            otp_group_url=self.otp_group_url,
                            country=existing["country"],
                        ),
                    )
                    return

            loading_task_ms: asyncio.Task[dict[str, Any] | None] | None = None
            if not edit_message_id:
                loading_task_ms = asyncio.create_task(
                    self.send_message(
                        chat_id,
                        "⏳ <b>Getting your number...</b>",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                )

            target_range = await self._pick_miahsms_range(range_name, svc)
            loading_msg_id = None
            if not target_range:
                if loading_task_ms:
                    loading_res = await loading_task_ms
                    loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
                if await _try_fallback(loading_msg_id):
                    return
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, "⚠️ No active range found right now. Please try again later.")
                else:
                    await self.send_message(
                        chat_id,
                        "⚠️ No active range found right now. Please try again later.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return

            async def _reserve_ms() -> dict[str, Any] | MiahSMSError:
                async with self._mk_reserve_sem:
                    try:
                        return await self.miahsms.get_number(target_range)
                    except MiahSMSError as exc:
                        return exc

            batch_results = await asyncio.gather(*(_reserve_ms() for _ in range(max(1, min(15, requested_count)) if requested_count is not None else user_limit)))
            if loading_task_ms:
                loading_res = await loading_task_ms
                loading_msg_id = int((loading_res or {}).get("result", {}).get("message_id") or 0) or None
            success_items = [r for r in batch_results if isinstance(r, dict)]
            if not success_items:
                if await _try_fallback(loading_msg_id):
                    return
                first_err = next((r for r in batch_results if isinstance(r, MiahSMSError)), None)
                err_msg = (
                    f"⚠️ MiahSMS ({first_err.status_code}): <code>{html.escape(first_err.message)}</code>"
                    if (is_admin and first_err)
                    else "⚠️ No numbers available for this country right now. Please try another country."
                )
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, err_msg)
                else:
                    await self.send_message(
                        chat_id,
                        err_msg,
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return

            base_req_id = int(time.time() * 1000) * 100
            exp_iso = (
                datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            allocated_ms: list[tuple[int, str, str, str]] = []
            for idx, res in enumerate(success_items):
                full_num = str(res.get("no_plus_number") or res.get("full_number") or "").lstrip("+")
                cty = str(res.get("country") or target_range)
                if full_num:
                    allocated_ms.append((base_req_id + idx, full_num, cty, exp_iso))

            if not allocated_ms:
                if loading_msg_id:
                    await self.edit_message_text(chat_id, loading_msg_id, "⚠️ Could not reserve numbers right now. Please try again.")
                else:
                    await self.send_message(
                        chat_id,
                        "⚠️ Could not reserve numbers right now. Please try again.",
                        reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                    )
                return

            country = allocated_ms[0][2]
            nums_only = [a[1] for a in allocated_ms]
            cc_removed = self._user_cc_removed.get(user_id, False)
            _, c_disp = format_country_with_flag(country, nums_only[0])
            card_text = (
                f"📱 <b>Service:</b> {html.escape(svc)}\n"
                f"🌍 <b>Country:</b> {html.escape(c_disp)}\n"
                "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
                "will be sent to your inbox.\n\n"
                "<b>NEW NUMBER</b>"
            )
            card_markup = number_card_inline_keyboard(
                service_name=svc,
                numbers=nums_only,
                cc_removed=cc_removed,
                otp_group_url=self.otp_group_url,
                country=country,
            )
            if edit_message_id:
                edit_res = await self.edit_message_text(chat_id, edit_message_id, card_text, reply_markup=card_markup)
                if edit_res and edit_res.get("ok"):
                    card_msg_id = edit_message_id
                else:
                    sent_res = await self.send_message(chat_id, card_text, reply_markup=card_markup)
                    card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)
            else:
                if loading_msg_id:
                    _, sent_res = await asyncio.gather(
                        self.edit_message_text(chat_id, loading_msg_id, "✅ <b>Number Ready</b>"),
                        self.send_message(chat_id, card_text, reply_markup=card_markup),
                    )
                else:
                    _, sent_res = await asyncio.gather(
                        self.send_message(
                            chat_id,
                            "✅ <b>Number Ready</b>",
                            reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
                        ),
                        self.send_message(chat_id, card_text, reply_markup=card_markup),
                    )
                card_msg_id = int((sent_res or {}).get("result", {}).get("message_id") or 0)

            self._last_range[user_id] = f"MS:{target_range}"
            batch_rows = [
                (req_id, user_id, full_num, cty, target_range, svc, exp, card_msg_id, "miahsms")
                for req_id, full_num, cty, exp in allocated_ms
            ]
            asyncio.create_task(asyncio.to_thread(self.db.save_mk_requests_batch, batch_rows))
            return

        if self._is_stex_enabled() and forced_provider in (None, "stex"):
            await self._assign_2oo9_and_reply(
                chat_id=chat_id,
                user_id=user_id,
                is_admin=is_admin,
                svc=svc,
                provider_key="stex",
                api_client=self.stex,
                prefix="SX:",
                range_name=range_name,
                service_name=service_name,
                changed=changed,
                edit_message_id=edit_message_id,
                requested_count=requested_count,
                fallback_ranges=fallback_ranges,
                _is_fallback=_is_fallback,
            )
            return

        if self._is_voltx_enabled() and forced_provider in (None, "voltx"):
            await self._assign_2oo9_and_reply(
                chat_id=chat_id,
                user_id=user_id,
                is_admin=is_admin,
                svc=svc,
                provider_key="voltx",
                api_client=self.voltx,
                prefix="VX:",
                range_name=range_name,
                service_name=service_name,
                changed=changed,
                edit_message_id=edit_message_id,
                requested_count=requested_count,
                fallback_ranges=fallback_ranges,
                _is_fallback=_is_fallback,
            )
            return

        # Fallback to local DB pool if MK_API_KEY is not set
        assigned = self.db.assign_number_to_user(
            user_id,
            range_name=range_name,
            service_name=service_name,
        )
        if not assigned:
            if await _try_fallback():
                return
            await self.send_message(
                chat_id,
                "⚠️ No fresh numbers available right now. Please try another country or try again later.",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        cc_removed = self._user_cc_removed.get(user_id, False)
        card_text = (
            f"📱 <b>Service:</b> {html.escape(svc)}\n"
            f"🌍 <b>Country:</b> {html.escape(assigned['range_name'])}\n"
            "⏰ <b>Number validity:</b> 15 minutes. All OTPs received within 15 minutes "
            "will be sent to your inbox.\n\n"
            "<b>NEW NUMBER</b>"
        )
        card_markup = number_card_inline_keyboard(
            service_name=svc,
            numbers=assigned["number"],
            cc_removed=cc_removed,
            otp_group_url=self.otp_group_url,
            country=assigned["range_name"],
        )
        if edit_message_id:
            await self.edit_message_text(chat_id, edit_message_id, card_text, reply_markup=card_markup)
        else:
            await self.send_message(
                chat_id,
                "✅ <b>Number Ready</b>",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            await self.send_message(chat_id, card_text, reply_markup=card_markup)

    async def _send_ranges_keyboard(self, chat_id: int, user_id: int, is_admin: bool) -> None:
        self._user_state[user_id] = "choosing_range"
        await self.send_message(
            chat_id,
            (
                "🌍 <b>Custom Country</b>\n\n"
                "Send or paste the country / range name (e.g. <code>INDONESIA 101</code>):"
            ),
            reply_markup=cancel_keyboard(),
        )

    @staticmethod
    def _normalize_radar_service(raw: str) -> str:
        s = str(raw or "").strip()
        if not s:
            return "Unknown"
        canon = {
            "facebook": "Facebook",
            "whatsapp": "WhatsApp",
            "telegram": "Telegram",
            "imo": "IMO",
            "tiktok": "TikTok",
            "instagram": "Instagram",
            "twilio": "Twilio",
            "authmsg": "Authmsg",
            "twverify": "Twverify",
            "x app": "X App",
            "xapp": "X App",
            "twitter": "Twitter",
            "paypal": "PayPal",
            "google": "Google",
            "gmail": "Gmail",
            "apple": "Apple",
            "ding": "Ding",
            "verify": "Verify",
            "alipay": "Alipay",
            "info": "Info",
            "didi": "Didi",
            "microsoft": "Microsoft",
            "snapchat": "Snapchat",
            "viber": "Viber",
            "line": "Line",
            "uber": "Uber",
            "amazon": "Amazon",
            "discord": "Discord",
            "indrive": "inDrive",
            "lalamove": "Lalamove",
            "plvotp": "PLVOTP",
            "bolt": "Bolt",
        }
        low = s.lower()
        if low in canon:
            return canon[low]
        return s.title() if s.isupper() or s.islower() else s

    @staticmethod
    def _radar_service_icon(svc: str) -> str:
        low = svc.lower()
        icons = {
            "facebook": "📘",
            "whatsapp": "💬",
            "telegram": "✈️",
            "imo": "💬",
            "tiktok": "🎵",
            "instagram": "📸",
            "google": "🔎",
            "gmail": "📧",
            "apple": "🍎",
            "paypal": "💳",
            "twitter": "🐦",
            "x app": "🐦",
            "discord": "🎮",
            "snapchat": "👻",
            "amazon": "📦",
        }
        return icons.get(low, "🖥")

    @staticmethod
    def _normalize_radar_range(number: str, range_name: str) -> str:
        num = str(number or "").strip().lstrip("+")
        rng = str(range_name or "").strip()
        if num.upper().endswith("X"):
            return num.upper()
        if rng.upper().endswith("X"):
            return rng.upper()
        digits = "".join(ch for ch in num if ch.isdigit())
        if len(digits) >= 7:
            return f"{digits[:5]}XXX"
        return num or rng or "-"

    @staticmethod
    def _resolve_radar_country(range_name: str, number: str) -> tuple[str, str, str]:
        """Return (flag, 'Country (ISO)', 'ISO_OR_KEY') cleanly without duplicate flags."""
        clean_num = str(number or "").strip().lstrip("+")
        resolved = country_for_range(clean_num)
        if resolved == "Unknown":
            raw = re.sub(r"[\U0001F1E6-\U0001F1FF]{2}", "", str(range_name or "")).strip()
            raw = re.sub(r"\s*\([A-Z]{2}\)\s*$", "", raw).strip()
            resolved = raw or "Unknown"
        meta = COUNTRY_META.get(resolved.lower())
        if meta:
            flag, iso = meta
            return flag, f"{resolved} ({iso})", iso
        flag = flag_for_number(clean_num) if clean_num else "🌍"
        short_key = re.sub(r"[^A-Za-z0-9]", "", resolved)[:12].upper() or "UNK"
        return flag, resolved, short_key

    def _build_radar_snapshot(self) -> dict[str, Any]:
        rows = self.db.get_recent_traffic_rows(minutes=60, limit=3000)
        svc_totals: dict[str, int] = {}
        cty_totals: dict[str, dict[str, int]] = {}
        cty_meta: dict[str, tuple[str, str]] = {}
        rng_totals: dict[tuple[str, str], dict[str, int]] = {}

        for r in rows:
            cnt = int(r.get("cnt") or 0)
            if cnt <= 0:
                continue
            svc = self._normalize_radar_service(str(r.get("source") or ""))
            num = str(r.get("number") or "")
            rname = str(r.get("range_name") or "")
            prov = str(r.get("provider") or "").strip().lower()
            flag, cty_disp, cty_key = self._resolve_radar_country(rname, num)
            rng_code = self._normalize_radar_range(num, rname)

            svc_totals[svc] = svc_totals.get(svc, 0) + cnt
            cty_meta[cty_key] = (flag, cty_disp)
            cty_map = cty_totals.setdefault(svc, {})
            cty_map[cty_key] = cty_map.get(cty_key, 0) + cnt
            rng_map = rng_totals.setdefault((svc, cty_key), {})
            rng_key = (rng_code, prov)
            rng_map[rng_key] = rng_map.get(rng_key, 0) + cnt

        sorted_svcs = sorted(svc_totals.items(), key=lambda x: x[1], reverse=True)
        return {
            "services": sorted_svcs,
            "cty_totals": cty_totals,
            "cty_meta": cty_meta,
            "rng_totals": rng_totals,
        }

    def _render_radar_main(self) -> tuple[str, dict[str, Any]]:
        snap = self._build_radar_snapshot()
        services = snap["services"][:20]
        lines = [
            "╔═══════════════╗",
            "║ 📈 <b>NETWORK TRAFFIC</b>",
            "╚═══════════════╝",
        ]
        buttons: list[list[dict[str, Any]]] = []
        if not services:
            lines.append("\n⏳ <i>No live OTP traffic recorded yet. Tap Refresh to check again.</i>")
        else:
            for svc, cnt in services:
                lines.append(f"» 🖥 <b>{html.escape(svc)}</b>")
                lines.append(f"➥ {cnt} OTP\n")
                icon = self._radar_service_icon(svc)
                buttons.append([{
                    "text": f"{icon} Explore {svc} Range",
                    "callback_data": f"radar_svc:{svc[:48]}",
                    "style": "primary",
                }])
        buttons.append([
            {"text": "🔄 Refresh", "callback_data": "radar_refresh", "style": "success"},
            {"text": "❌ Close", "callback_data": "radar_close", "style": "danger"},
        ])
        return "\n".join(lines).rstrip(), {"inline_keyboard": buttons}

    def _render_radar_service(self, svc_query: str) -> tuple[str, dict[str, Any]]:
        snap = self._build_radar_snapshot()
        svc_name = next((s for s, _ in snap["services"] if s.lower() == svc_query.lower()), svc_query)
        cty_map = snap["cty_totals"].get(svc_name, {})
        sorted_ctys = sorted(cty_map.items(), key=lambda x: x[1], reverse=True)[:15]
        lines = [
            f"👑 <b>Explore Service:</b> {html.escape(svc_name)}",
            "",
            "Select a country to view available ranges:" if sorted_ctys else "<i>No countries found for this service right now.</i>",
        ]
        buttons: list[list[dict[str, Any]]] = []
        for idx, (cty_key, cnt) in enumerate(sorted_ctys, start=1):
            flag, cty_disp = snap["cty_meta"].get(cty_key, ("🌍", cty_key))
            buttons.append([{
                "text": f"{flag} {idx}. {cty_disp} - {cnt} OTP",
                "callback_data": f"radar_cty:{svc_name[:28]}|{cty_key[:20]}",
                "style": "primary",
            }])
        buttons.append([{"text": "⬅️ Back", "callback_data": "radar_main", "style": "danger"}])
        return "\n".join(lines), {"inline_keyboard": buttons}

    def _render_radar_country(self, svc_query: str, cty_key: str) -> tuple[str, dict[str, Any]]:
        snap = self._build_radar_snapshot()
        svc_name = next((s for s, _ in snap["services"] if s.lower() == svc_query.lower()), svc_query)
        flag, cty_disp = snap["cty_meta"].get(cty_key, ("🌍", cty_key))
        rng_map = snap["rng_totals"].get((svc_name, cty_key), {})
        sorted_rngs = sorted(rng_map.items(), key=lambda x: x[1], reverse=True)[:15]
        lines = [
            f"👑 <b>Ranges for</b> {html.escape(svc_name)} - {flag} {html.escape(cty_key)}",
            "",
            (
                "Tap any range below to instantly get <b>2 numbers</b> from that <b>same live panel</b> "
                "(VX / SX / MS / MK / IVAS shown on each button)."
                if sorted_rngs
                else f"<i>No ranges found for {html.escape(cty_disp)}.</i>"
            ),
        ]
        buttons: list[list[dict[str, Any]]] = []
        panel_tags = {"voltx": "VX", "stex": "SX", "miahsms": "MS", "mk": "MK", "ivas": "IVAS"}
        for (rng_code, prov), cnt in sorted_rngs:
            tag = panel_tags.get(prov, "AUTO")
            buttons.append([{
                "text": f"📲 {rng_code} · {tag} ({cnt}) — Get Number",
                "callback_data": f"radar_get:{prov}|{rng_code}|{svc_name[:20]}",
                "style": "success",
            }])
        buttons.append([{"text": "⬅️ Back", "callback_data": f"radar_svc:{svc_name[:48]}", "style": "danger"}])
        return "\n".join(lines), {"inline_keyboard": buttons}

    def _find_custom_range_candidates(self, raw_input: str, allow_all: bool = False) -> list[str]:
        """Match a user prefix/range (e.g. 26136XXX, 880, 225070, 5115) against active enabled panels,
        prioritizing panels that actually received live OTPs for that range in the last 60 min."""
        raw = raw_input.strip().lstrip("+").upper()
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            return []

        live_prov_hits: dict[str, int] = {}
        for tr in self.db.get_recent_traffic_rows(minutes=60, limit=1500):
            prov = str(tr.get("provider") or "").strip().lower()
            if not prov:
                continue
            tr_digits = "".join(ch for ch in str(tr.get("number") or "") if ch.isdigit())
            if not tr_digits:
                continue
            if tr_digits == digits or tr_digits.startswith(digits) or digits.startswith(tr_digits):
                live_prov_hits[prov] = live_prov_hits.get(prov, 0) + int(tr.get("cnt") or 0)

        # Tie / fallback priority when live activity is equal: VX > SX > MS > MK
        prov_priority = {"voltx": 0, "stex": 1, "miahsms": 2, "mk": 3}
        scored: list[tuple[int, int, int, int, int, str]] = []
        for row in self.db.get_dynamic_ranges():
            if not row.get("is_active", 1):
                continue
            rc = str(row.get("range_code") or "").strip()
            if not rc:
                continue
            if rc.startswith("VX:"):
                if not self._is_voltx_enabled():
                    continue
                prov_key = "voltx"
                bare = rc[3:]
            elif rc.startswith("SX:"):
                if not self._is_stex_enabled():
                    continue
                prov_key = "stex"
                bare = rc[3:]
            elif rc.startswith("MS:"):
                if not self._is_miahsms_enabled():
                    continue
                prov_key = "miahsms"
                bare = rc[3:]
            else:
                if not self._is_mk_enabled():
                    continue
                prov_key = "mk"
                bare = rc

            row_digits = "".join(ch for ch in bare if ch.isdigit())
            if not row_digits:
                continue
            live_rank = -live_prov_hits.get(prov_key, 0)
            pri = prov_priority.get(prov_key, 9)
            is_exc = 0 if "excellent" in str(row.get("health") or "").lower() else 1
            if row_digits == digits or bare.upper() == raw:
                scored.append((live_rank, pri, 0, is_exc, len(row_digits), rc))
            elif row_digits.startswith(digits):
                scored.append((live_rank, pri, 1, is_exc, len(row_digits), rc))
            elif digits.startswith(row_digits):
                scored.append((live_rank, pri, 2, is_exc, -len(row_digits), rc))

        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        # Default-hide: only ranges the admin turned ON can be taken,
        # even when the user types the range in Custom Number / Radar.
        candidates = [item[5] for item in scored if allow_all or self._range_visible(item[5])]

        rng_val = raw if raw.endswith("X") else f"{digits}XXX"
        fallbacks: list[tuple[int, str]] = []
        if self._is_voltx_enabled():
            fallbacks.append((-live_prov_hits.get("voltx", 0), f"VX:{rng_val}"))
        if self._is_stex_enabled():
            fallbacks.append((-live_prov_hits.get("stex", 0), f"SX:{rng_val}"))
        if self._is_miahsms_enabled():
            fallbacks.append((-live_prov_hits.get("miahsms", 0), f"MS:{rng_val}"))
        if self._is_mk_enabled():
            fallbacks.append((-live_prov_hits.get("mk", 0), digits))
        fallbacks.sort(key=lambda x: x[0])

        for _, fb in fallbacks:
            if fb not in candidates and (allow_all or self._range_visible(fb)):
                candidates.append(fb)
        return candidates

    async def _send_live_traffic(
        self,
        chat_id: int,
        user_id: int,
        service_filter: str | None = None,
    ) -> None:
        self._stop_traffic_task(user_id)
        self._user_state.pop(user_id, None)
        if service_filter:
            text, markup = self._render_radar_service(service_filter)
        else:
            text, markup = self._render_radar_main()
        await self.send_message(chat_id, text, reply_markup=markup)

    def _render_profile_text(
        self,
        user_id: int,
        full_name: str,
        username: str | None,
    ) -> str:
        uname_str = f"@{html.escape(username)}" if username else "-"
        balance = self.db.get_user_balance(user_id)
        today_otp = self.db.get_user_today_otp_count(user_id)

        bal_str = f"{balance:g}" if round(balance, 2) == round(balance, 1) else f"{balance:.2f}"
        lines = [
            "╔══════════════════════╗",
            "  👤 <b>MY ACCOUNT PROFILE</b>",
            "╚══════════════════════╝",
            "",
            f"🪪 <b>Name:</b> {html.escape(full_name)}",
            f"🔗 <b>Username:</b> {uname_str}",
            f"🆔 <b>User ID:</b> <code>{user_id}</code>",
            f"💰 <b>Balance:</b> <code>{bal_str}</code>",
            f"📱 <b>Today OTP:</b> <code>{today_otp}</code>",
            f"🔐 <b>Withdraw PIN:</b> {'Set ✅' if self.db.has_withdraw_pin(user_id) else 'Not set'}",
        ]
        return "\n".join(lines)

    @staticmethod
    def _profile_reply_markup() -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": "📊 Work History", "callback_data": "work_history", "style": "primary"}],
                [{"text": "🔐 Set / Change Withdraw PIN", "callback_data": "set_withdraw_pin", "style": "success"}],
            ]
        }

    async def _profile_countdown_updater(
        self,
        chat_id: int,
        user_id: int,
        message_id: int,
        full_name: str,
        username: str | None,
        initial_text: str,
    ) -> None:
        """Keep the open My Profile card live: edit it in place whenever the
        balance or today's OTP count changes (checked every 2 seconds), so
        the user sees the new balance in realtime as codes arrive."""
        last_text = initial_text
        # Stop after 30 minutes so an abandoned profile card does not poll
        # forever; reopening My Profile starts live updates again.
        deadline = time.monotonic() + 30 * 60
        try:
            while self._user_state.get(user_id) == "viewing_profile":
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(2)
                if self._user_state.get(user_id) != "viewing_profile":
                    break
                new_text = await asyncio.to_thread(
                    self._render_profile_text, user_id, full_name, username
                )
                if new_text == last_text:
                    continue
                res = await self.edit_message_text(
                    chat_id, message_id, new_text,
                    reply_markup=self._profile_reply_markup(),
                )
                if res and res.get("ok"):
                    last_text = new_text
                elif res and res.get("error_code") == 429:
                    retry_after = int((res.get("parameters") or {}).get("retry_after", 3))
                    await asyncio.sleep(retry_after)
                elif res and res.get("error_code") == 400 and "not modified" not in str(res.get("description", "")).lower():
                    break
        except asyncio.CancelledError:
            pass
        finally:
            if self._profile_tasks.get(user_id) is asyncio.current_task():
                self._profile_tasks.pop(user_id, None)

    async def _send_profile(
        self,
        chat_id: int,
        user_id: int,
        full_name: str,
        username: str | None,
        is_admin: bool,
    ) -> None:
        self._stop_traffic_task(user_id)
        self._stop_profile_task(user_id)
        self._user_state[user_id] = "viewing_profile"
        text = self._render_profile_text(user_id, full_name, username)
        sent = await self.send_message(
            chat_id,
            text,
            reply_markup=self._profile_reply_markup(),
        )
        message_id = int(((sent or {}).get("result") or {}).get("message_id") or 0)
        if message_id:
            self._profile_tasks[user_id] = asyncio.create_task(
                self._profile_countdown_updater(
                    chat_id, user_id, message_id, full_name, username, text
                )
            )

    async def _send_work_history_xlsx(self, chat_id: int, user_id: int, full_name: str) -> None:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        except ImportError:
            await self.send_message(chat_id, "⚠️ Excel export module (openpyxl) is not installed yet.")
            return

        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        date_str = now_bdt.strftime("%Y-%m-%d")
        rows = self.db.get_user_today_work_history(user_id)

        wb = Workbook()
        ws = wb.active
        ws.title = f"Work {date_str}"

        title_font = Font(bold=True, size=13, color="1F4E79")
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
        bold_font = Font(bold=True)
        note_font = Font(bold=True, italic=True, color="0369A1")
        col_fonts = (
            Font(bold=True, color="1D4ED8"),  # Number (Royal Blue)
            Font(bold=True, color="15803D"),  # OTP (Emerald Green)
            Font(bold=True, color="B45309"),  # OTP Price (Amber/Orange)
            Font(bold=True, color="6D28D9"),  # Country (Deep Purple)
        )
        total_font = Font(bold=True, color="991B1B")
        total_fill = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")

        ws.merge_cells("A1:D1")
        ws["A1"] = f"Daily Work History — Date: {date_str} (BDT)"
        ws["A1"].font = title_font
        ws["A1"].alignment = Alignment(horizontal="left", vertical="center")

        ws.merge_cells("A2:D2")
        ws["A2"] = f"Worker: {full_name} (ID: {user_id})"
        ws["A2"].font = Font(bold=True, color="0F5132")

        headers = ["Number", "OTP", "OTP Price", "Country"]
        ws.append([])
        ws.append(headers)
        for col_idx in range(1, 5):
            cell = ws.cell(row=4, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")

        total_earned = 0.0
        for r in rows:
            num = f"+{str(r.get('number') or '').lstrip('+')}"
            otp_val = str(r.get("otp") or "-")
            price = float(r.get("user_earned_bdt") or 0.0)
            total_earned += price
            price_str = f"{price:g} tk" if round(price, 2) == round(price, 1) else f"{price:.2f} tk"
            country = str(r.get("range_name") or "Unknown")
            r_idx = ws.max_row + 1
            ws.append([num, otp_val, price_str, country])
            for c_i in range(1, 5):
                cell = ws.cell(row=r_idx, column=c_i)
                cell.font = col_fonts[c_i - 1]
                cell.alignment = Alignment(
                    horizontal="left" if c_i == 1 else "center",
                    vertical="center",
                )

        if not rows:
            r_idx = ws.max_row + 1
            ws.append(["No OTPs today yet", "-", "0 tk", "-"])
            for c_i in range(1, 5):
                ws.cell(row=r_idx, column=c_i).font = col_fonts[c_i - 1]

        ws.append([])
        total_str = f"{total_earned:g} tk" if round(total_earned, 2) == round(total_earned, 1) else f"{total_earned:.2f} tk"
        total_row_idx = ws.max_row + 1
        ws.append(["TOTAL", f"{len(rows)} OTPs", total_str, ""])
        for col_idx in range(1, 5):
            tc = ws.cell(row=total_row_idx, column=col_idx)
            tc.font = total_font
            tc.fill = total_fill
            tc.alignment = Alignment(horizontal="left" if col_idx == 1 else "center", vertical="center")

        # Top 3 Rankers (Style 1: Medal Highlight Table)
        top_rankers = self.db.get_today_top_rankers(limit=3)
        ws.append([])
        rank_hdr_row = ws.max_row + 1
        ws.merge_cells(start_row=rank_hdr_row, start_column=1, end_row=rank_hdr_row, end_column=4)
        hdr_cell = ws.cell(row=rank_hdr_row, column=1, value="🏆 TODAY'S TOP 3 RANKERS")
        hdr_cell.font = header_font
        hdr_cell.fill = header_fill
        hdr_cell.alignment = Alignment(horizontal="center", vertical="center")

        medal_labels = ["🥇 1st", "🥈 2nd", "🥉 3rd"]
        medal_fills = [
            PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"),
            PatternFill(start_color="EDEDED", end_color="EDEDED", fill_type="solid"),
            PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid"),
        ]
        thin_side = Side(style="thin", color="D9D9D9")
        rank_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        if top_rankers:
            for idx, tr in enumerate(top_rankers):
                uname = f"@{tr['username']}" if tr.get("username") else (tr.get("full_name") or "User")
                otps_cnt = int(tr.get("today_otps") or 0)
                r_idx = ws.max_row + 1
                ws.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=3)
                ws.cell(row=r_idx, column=1, value=medal_labels[idx])
                ws.cell(row=r_idx, column=2, value=uname)
                ws.cell(row=r_idx, column=4, value=f"{otps_cnt} OTPs")
                fill = medal_fills[idx]
                for col_i in range(1, 5):
                    c = ws.cell(row=r_idx, column=col_i)
                    c.fill = fill
                    c.border = rank_border
                    c.font = bold_font if col_i in (1, 4) else Font(bold=False)
                    c.alignment = Alignment(
                        horizontal="center" if col_i in (1, 4) else "left",
                        vertical="center",
                    )
        else:
            r_idx = ws.max_row + 1
            ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=4)
            c = ws.cell(row=r_idx, column=1, value="No OTPs recorded today yet.")
            c.alignment = Alignment(horizontal="center", vertical="center")

        ws.append([])
        note_row_idx = ws.max_row + 1
        ws.merge_cells(start_row=note_row_idx, start_column=1, end_row=note_row_idx, end_column=4)
        note_cell = ws.cell(
            row=note_row_idx,
            column=1,
            value="Thank you for your patience and working with us. We truly appreciate having you by our side!",
        )
        note_cell.font = note_font
        note_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.row_dimensions[note_row_idx].height = 32

        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 16
        ws.column_dimensions["C"].width = 16
        ws.column_dimensions["D"].width = 22

        wm_tmp_path = ""
        wm_bytes = self._build_watermark_png_bytes()
        if wm_bytes:
            try:
                from openpyxl.drawing.image import Image as XLImage

                wm_tmp_path = os.path.join(tempfile.gettempdir(), f"wm_{user_id}_{date_str}.png")
                with open(wm_tmp_path, "wb") as wfh:
                    wfh.write(wm_bytes)
                xl_img = XLImage(wm_tmp_path)
                xl_img.width = 1020
                xl_img.height = 860
                ws.add_image(xl_img, "A1")
            except Exception as exc:
                logger.warning("Failed to add inline xlsx watermark: %s", exc)

        tmp_path = os.path.join(
            tempfile.gettempdir(),
            f"work_history_{user_id}_{date_str}.xlsx",
        )
        try:
            wb.save(tmp_path)
            await self.send_document(
                chat_id,
                tmp_path,
                caption=f"📊 Work History ({date_str}) | OTPs: {len(rows)} | Earned: {total_str}",
            )
        finally:
            for p in (tmp_path, wm_tmp_path):
                if p and os.path.exists(p):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass

    @staticmethod
    def _build_watermark_png_bytes() -> bytes | None:
        """Return a soft transparent RGBA PNG watermark from watermark.png/.jpg or a clean text fallback."""
        try:
            import io
            from PIL import Image, ImageDraw, ImageEnhance, ImageFont
        except ImportError:
            return None

        base_dir = os.path.dirname(os.path.abspath(__file__))
        for fname in ("watermark.png", "watermark.jpg", "watermark.jpeg", "logo.png", "logo.jpg"):
            fpath = os.path.join(base_dir, fname)
            if os.path.exists(fpath):
                try:
                    img = Image.open(fpath).convert("RGBA")
                    img.thumbnail((1020, 1020))
                    img = ImageEnhance.Brightness(img).enhance(1.3)
                    alpha = img.split()[3].point(lambda p: int(p * 0.16))
                    img.putalpha(alpha)
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    return buf.getvalue()
                except Exception:
                    pass

        # Fallback: clean transparent text watermark (works on both Dark & Light mode)
        canvas = Image.new("RGBA", (420, 420), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default()
        draw.ellipse((30, 30, 390, 390), outline=(56, 189, 248, 120), width=5)
        draw.text((120, 185), "MR PRIME NUMBER BOT", fill=(56, 189, 248, 150), font=font)
        draw.text((155, 215), "OFFICIAL REPORT", fill=(100, 116, 139, 150), font=font)
        buf = io.BytesIO()
        canvas.save(buf, format="PNG")
        return buf.getvalue()

    def _attach_xlsx_watermark(self, xlsx_path: str) -> None:
        """Embed a true Excel sheet background watermark behind cells in sheet1.xml."""
        import zipfile
        import xml.etree.ElementTree as ET

        png_bytes = self._build_watermark_png_bytes()
        if not png_bytes:
            return

        tmp_zip = xlsx_path + ".wm.tmp"
        try:
            with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zout:
                names = set(zin.namelist())
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "[Content_Types].xml":
                        txt = data.decode("utf-8")
                        if 'Extension="png"' not in txt:
                            txt = txt.replace(
                                "</Types>",
                                '<Default Extension="png" ContentType="image/png"/></Types>',
                            )
                        data = txt.encode("utf-8")
                    elif item.filename == "xl/worksheets/sheet1.xml":
                        txt = data.decode("utf-8")
                        if 'xmlns:r=' not in txt:
                            txt = txt.replace(
                                "<worksheet ",
                                '<worksheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ',
                                1,
                            )
                        if "<picture " not in txt:
                            txt = txt.replace("</worksheet>", '<picture r:id="rIdBg1"/></worksheet>')
                        data = txt.encode("utf-8")
                    elif item.filename == "xl/worksheets/_rels/sheet1.xml.rels":
                        txt = data.decode("utf-8")
                        if "rIdBg1" not in txt:
                            txt = txt.replace(
                                "</Relationships>",
                                '<Relationship Id="rIdBg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/bg_watermark.png"/></Relationships>',
                            )
                        data = txt.encode("utf-8")
                    zout.writestr(item, data)

                if "xl/worksheets/_rels/sheet1.xml.rels" not in names:
                    rels_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rIdBg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/bg_watermark.png"/>'
                        "</Relationships>"
                    )
                    zout.writestr("xl/worksheets/_rels/sheet1.xml.rels", rels_xml.encode("utf-8"))

                zout.writestr("xl/media/bg_watermark.png", png_bytes)

            os.replace(tmp_zip, xlsx_path)
        except Exception as exc:
            logger.warning("Failed to attach xlsx watermark: %s", exc)
            if os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass

    async def _send_latest_sms(self, chat_id: int, user_id: int, is_admin: bool) -> None:
        current = self.db.get_user_number(user_id)
        if not current:
            await self.send_message(
                chat_id,
                "ℹ️ You don't have a number yet. Tap <b>Get Number</b> first.",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        msgs = self.db.get_messages_for_number(current["number"], limit=5)
        if not msgs:
            await self.send_message(
                chat_id,
                f"📭 No SMS received yet for <code>{html.escape(current['number'])}</code>.",
                reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin),
            )
            return

        lines = [f"📩 <b>Latest SMS for</b> <code>{html.escape(current['number'])}</code>:"]
        for m in msgs:
            otp_part = f" | OTP: <code>{html.escape(m['otp'])}</code>" if m.get("otp") else ""
            lines.append(
                f"\n• <b>{html.escape(m.get('source') or 'Unknown')}</b>{otp_part}\n"
                f"<pre>{html.escape(m.get('message') or '')}</pre>"
            )
        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._user_menu_keyboard(user_id, is_admin=is_admin))

    async def _handle_mk_whoami(self, chat_id: int) -> None:
        if not self.mk.is_configured:
            await self.send_message(
                chat_id,
                "⚠️ Set <code>MK_API_KEY</code> in <code>.env</code> first.",
                reply_markup=self._admin_kb(),
            )
            return
        try:
            who = await self.mk.whoami()
            lines = [
                "╔══════════════════════╗",
                "  🔑 <b>PRIME NETWORK WHOAMI</b>",
                "╚══════════════════════╝",
                "",
            ]
            for k, v in who.items():
                lines.append(f"• <b>{html.escape(str(k))}:</b> <code>{html.escape(str(v))}</code>")
            await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())
        except MKNetworkError as exc:
            await self.send_message(
                chat_id,
                f"❌ MK Whoami error ({exc.status_code}): <code>{html.escape(exc.message)}</code>",
                reply_markup=self._admin_kb(),
            )

    async def _handle_top_users(self, chat_id: int) -> None:
        top = self.db.get_top_users(limit=10)
        header = (
            "╔══════════════════════╗\n"
            "  🏆 <b>TOP 10 USERS</b>\n"
            "╚══════════════════════╝"
        )
        if not top:
            await self.send_message(chat_id, f"{header}\n\nNo users yet.", reply_markup=self._admin_kb())
            return
        lines = [header, ""]
        for idx, u in enumerate(top, start=1):
            uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
            name = html.escape(u.get("full_name") or "User")
            lines.append(
                f"{idx}. <b>{name}</b> ({uname}) [<code>{u['user_id']}</code>]\n"
                f"   📩 <b>{u['codes_received']}</b> codes | 📞 {u['numbers_taken']} numbers"
            )
        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())

    async def _handle_active_orders(self, chat_id: int) -> None:
        reqs = self.db.get_active_mk_requests()
        header = (
            "╔══════════════════════╗\n"
            "  ⏳ <b>ACTIVE ORDERS</b>\n"
            "╚══════════════════════╝"
        )
        if not reqs:
            await self.send_message(
                chat_id,
                f"{header}\n\nNo active 15-minute numbers right now.",
                reply_markup=self._admin_kb(),
            )
            return
        now = int(time.time())
        lines = [header, f"\n📊 <b>Total Active Polling:</b> {len(reqs)}\n"]
        for idx, r in enumerate(reqs[:25], start=1):
            rem = max(0, 900 - (now - int(r.get("created_at") or now)))
            mm, ss = divmod(rem, 60)
            lines.append(
                f"{idx}. <code>+{html.escape(r['number'])}</code> | "
                f"{html.escape(r['service_name'])} ({html.escape(r['country'])})\n"
                f"   👤 <code>{r['user_id']}</code> | {html.escape(r['status'])} | ⏱ <code>{mm:02d}:{ss:02d}</code>"
            )
        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())

    @staticmethod
    def _lookup_sms_lines(sms_list: list[dict[str, Any]], start: int = 1) -> list[str]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        lines: list[str] = []
        for i, m in enumerate(sms_list, start=start):
            when = datetime.datetime.fromtimestamp(
                int(m.get("created_at") or 0), tz=bdt
            ).strftime("%d %b %I:%M %p")
            svc = html.escape(str(m.get("source") or "Unknown"))
            code = html.escape(str(m.get("otp") or "-"))
            earned = float(m.get("user_earned_bdt") or 0)
            lines.append(
                f"{i}. <b>{svc}</b> | <code>+{html.escape(str(m.get('number') or ''))}</code>\n"
                f"    Code: <code>{code}</code> | +{earned:g} ৳ | {when}"
            )
        return lines

    @staticmethod
    def _lookup_sms_markup(
        uid: int, sms_list: list[dict[str, Any]], offset: int, total: int
    ) -> dict[str, Any] | None:
        if not sms_list:
            return None
        rows: list[list[dict[str, Any]]] = []
        row: list[dict[str, Any]] = []
        for i, m in enumerate(sms_list, start=offset + 1):
            row.append({
                "text": f"📩 {i} Full SMS",
                "callback_data": f"lookup_sms:{m['id']}",
                "style": "primary",
            })
            if len(row) == 2:
                rows.append(row); row = []
        if row:
            rows.append(row)
        if offset + len(sms_list) < total:
            rows.append([{
                "text": "⬇️ Aro 10 SMS",
                "callback_data": f"lookup_more:{uid}:{offset + len(sms_list)}",
                "style": "success",
            }])
        return {"inline_keyboard": rows}

    async def _process_user_lookup(self, chat_id: int, query: str) -> None:
        info = self.db.lookup_user_details(query)
        if not info:
            await self.send_message(
                chat_id,
                f"⚠️ User <code>{html.escape(query)}</code> not found.",
                reply_markup=self._admin_kb(),
            )
            return
        u = info["user"]
        uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
        status = "🚫 BANNED" if u.get("is_banned") else "✅ ACTIVE"
        uid = int(u["user_id"])
        bal = round(float(u.get("balance_bdt") or 0.0), 2)
        mult_pct = round(float(u.get("rate_multiplier") or 1.0) * 100.0, 1)
        earn = self.db.get_user_earnings_breakdown(uid)
        lines = [
            "╔══════════════════════╗",
            "  🔍 <b>USER LOOKUP</b>",
            "╚══════════════════════╝",
            "",
            f"🪪 <b>Name:</b> {html.escape(u.get('full_name') or 'User')}",
            f"🔗 <b>Username:</b> {uname}",
            f"🆔 <b>User ID:</b> <code>{uid}</code>",
            f"📌 <b>Status:</b> {status}",
            f"🔢 <b>Number Limit:</b> <code>{u.get('number_limit') or 1}</code> | <b>Rate:</b> <code>{mult_pct:g}%</code>",
            f"💰 <b>Current Balance:</b> <code>{bal:.2f} ৳</code>",
            f"📱 <b>Today OTP:</b> <code>{earn['today_otps']}</code> (<code>{earn['today_tk']:.2f} ৳</code>)",
            f"📅 <b>Weekly Income (7d):</b> <code>{earn['weekly_tk']:.2f} ৳</code>",
            f"🗓 <b>Monthly Income:</b> <code>{earn['monthly_tk']:.2f} ৳</code>",
            f"🏆 <b>Lifetime Income:</b> <code>{earn['lifetime_tk']:.2f} ৳</code>",
            f"💸 <b>Total Withdrawn:</b> <code>{earn['withdrawn_tk']:.2f} ৳</code>",
            f"📞 <b>Total Numbers Taken:</b> <code>{info['total_requests']}</code>",
            f"📩 <b>Total Codes Received:</b> <code>{info['total_codes']}</code>",
        ]
        active = info["active_requests"]
        if active:
            lines.append(f"\n⏳ <b>Active Now ({len(active)}):</b>")
            for a in active:
                lines.append(f"• <code>+{html.escape(a['number'])}</code> ({html.escape(a['service_name'])})")
        if info["recent_logs"]:
            lines.append("\n📜 <b>Last Actions:</b>")
            for lg in info["recent_logs"]:
                lines.append(f"• <code>{html.escape(lg['action'])}</code>")

        details = self.db.get_user_code_details(uid, limit=10, offset=0)
        if details["services"]:
            lines.append("\n🧩 <b>Service-wise Codes:</b>")
            for sv in details["services"]:
                lines.append(
                    f"• <b>{html.escape(str(sv['service']))}</b>: {sv['codes']} code "
                    f"({float(sv['earned'] or 0):.2f} ৳)"
                )
        if details["numbers"]:
            lines.append("\n📱 <b>Number-wise Codes (1 number e koyta):</b>")
            for nm in details["numbers"]:
                lines.append(
                    f"• <code>+{html.escape(str(nm['number']))}</code> — "
                    f"<b>{nm['codes']} code</b> ({html.escape(str(nm.get('services') or ''))})"
                )
        sms_list = details["sms"]
        markup = self._lookup_sms_markup(uid, sms_list, offset=0, total=details["total"])
        if sms_list:
            lines.append(f"\n📩 <b>Last {len(sms_list)} SMS</b> (mot {details['total']}):")
            lines.extend(self._lookup_sms_lines(sms_list, start=1))
            lines.append("\nFull SMS dekhte niche button chap dao 👇")
        else:
            lines.append("\n📩 Ei user ekhono kono code ane nai.")
        await self.send_message(chat_id, "\n".join(lines), reply_markup=markup or self._admin_kb())

    async def send_full_report(
        self,
        reason: str = "Manual Report",
        target_chat_ids: list[int] | None = None,
        error_detail: str = "",
    ) -> None:
        """Send a formatted summary + detailed .txt report to admins."""
        recipients = target_chat_ids if target_chat_ids is not None else list(self.admin_ids)
        if not recipients or not self.token:
            return

        report = self.db.get_full_report_data()
        stats = report["stats"]
        users = report["users"]
        recent_sms = report["recent_sms"]
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts_str = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")

        summary_lines = [
            "╔══════════════════════╗",
            "  📊 <b>BOT FULL REPORT</b>",
            "╚══════════════════════╝",
            "",
            f"📌 <b>Reason:</b> {html.escape(reason)}",
            f"🕒 <b>Time:</b> <code>{ts_str}</code>",
            f"👥 <b>Total Users:</b> <b>{stats['total_users']}</b>",
            f"📞 <b>Total Numbers Taken:</b> <b>{stats['total_requests']}</b>",
            f"📩 <b>Total OTP Codes:</b> <b>{stats['total_messages']}</b>",
            f"💰 <b>Total Earnings:</b> <b>৳{stats['earned_bdt']:.2f}</b> (<code>${stats['earned_usd']:.5f}</code>)",
        ]
        if error_detail:
            summary_lines.append(f"⚠️ <b>Error:</b> <code>{html.escape(error_detail[:300])}</code>")

        if users:
            summary_lines.append("\n👤 <b>User Breakdown (Top 15):</b>")
            for idx, u in enumerate(users[:15], start=1):
                uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
                name = html.escape(u.get("full_name") or "User")
                summary_lines.append(
                    f"{idx}. <b>{name}</b> ({uname}) [<code>{u['user_id']}</code>] — "
                    f"<b>{u['numbers_taken']}</b> nums | <b>{u['codes_received']}</b> codes"
                )

        summary_text = "\n".join(summary_lines)

        # Build detailed .txt file
        txt_lines = [
            "============================================================",
            "MK NETWORK TELEGRAM BOT - FULL DETAILED REPORT",
            "============================================================",
            f"Reason            : {reason}",
            f"Generated At      : {ts_str}",
            f"Total Users       : {stats['total_users']}",
            f"Total Numbers     : {stats['total_requests']}",
            f"Total OTP Codes   : {stats['total_messages']}",
        ]
        if error_detail:
            txt_lines.append(f"Error Details     : {error_detail}")

        txt_lines.extend([
            "",
            "------------------------------------------------------------",
            "ALL USERS BREAKDOWN",
            "------------------------------------------------------------",
        ])
        if not users:
            txt_lines.append("No users recorded.")
        else:
            for idx, u in enumerate(users, start=1):
                uname = f"@{u['username']}" if u.get("username") else "-"
                status = "BANNED" if u.get("is_banned") else "ACTIVE"
                joined = datetime.datetime.fromtimestamp(int(u["first_seen"]), tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
                txt_lines.append(
                    f"{idx}. {u.get('full_name') or 'User'} ({uname}) | ID: {u['user_id']} | "
                    f"Numbers: {u['numbers_taken']} | Codes: {u['codes_received']} | "
                    f"Limit: {u.get('number_limit') or 1} | {status} | Joined: {joined} UTC"
                )

        txt_lines.extend([
            "",
            "------------------------------------------------------------",
            "RECENT 50 OTP / SMS RECORDS",
            "------------------------------------------------------------",
        ])
        if not recent_sms:
            txt_lines.append("No SMS recorded.")
        else:
            for idx, m in enumerate(recent_sms, start=1):
                t_val = m.get("received_at") or datetime.datetime.fromtimestamp(
                    int(m["created_at"]), tz=datetime.timezone.utc
                ).strftime("%Y-%m-%d %H:%M:%S")
                txt_lines.append(
                    f"{idx}. [{t_val}] {m.get('source') or 'Service'} | +{m['number']} | "
                    f"{m.get('range_name') or '-'} | OTP: {m.get('otp') or '-'}"
                )

        tmp_path = os.path.join(
            tempfile.gettempdir(),
            f"bot_report_{now_utc.strftime('%Y%m%d_%H%M%S')}.txt",
        )
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(txt_lines))

            markup = admin_panel_keyboard(self._is_maintenance()) if target_chat_ids is not None else None
            for rid in recipients:
                await self.send_message(rid, summary_text, reply_markup=markup)
                await self.send_document(rid, tmp_path, caption=f"📄 Full Report ({reason})")
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    def _render_logs_text(self) -> str:
        logs = self.db.get_recent_logs(limit=20)
        header = (
            "╔══════════════════════╗\n"
            "  📜 <b>BOT ACTIVITY LOGS</b>\n"
            "╚══════════════════════╝"
        )
        if not logs:
            return f"{header}\n\nNo activity recorded yet."
        lines = [header, ""]
        for row in logs:
            uname = f"@{html.escape(row['username'])}" if row.get("username") else "-"
            name = html.escape(row.get("full_name") or "User")
            ts = datetime.datetime.fromtimestamp(int(row["created_at"]), tz=datetime.timezone.utc).strftime("%H:%M:%S")
            lines.append(
                f"• <code>{ts}</code> | <b>{name}</b> ({uname}) [<code>{row['user_id']}</code>] → "
                f"<code>{html.escape(row['action'])}</code>"
            )
        lines.append("\n──────────────────────")
        lines.append("<i>⚡ Auto-updates every 3s</i>")
        return "\n".join(lines)

    async def _logs_updater(self, chat_id: int, user_id: int, message_id: int, initial_text: str) -> None:
        last_text = initial_text
        while self._user_state.get(user_id) == "viewing_logs":
            await asyncio.sleep(3)
            if self._user_state.get(user_id) != "viewing_logs":
                break
            new_text = self._render_logs_text()
            if new_text == last_text:
                continue
            res = await self.edit_message_text(chat_id, message_id, new_text)
            if res and res.get("ok"):
                last_text = new_text
            elif res and res.get("error_code") == 429:
                retry_after = int((res.get("parameters") or {}).get("retry_after", 3))
                await asyncio.sleep(retry_after)
            elif res and res.get("error_code") == 400 and "not modified" not in str(res.get("description", "")).lower():
                break

    async def _send_logs(self, chat_id: int, user_id: int) -> None:
        self._stop_traffic_task(user_id)
        self._user_state[user_id] = "viewing_logs"
        text = self._render_logs_text()
        res = await self.send_message(
            chat_id,
            text,
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )
        msg_id = (res or {}).get("result", {}).get("message_id")
        if msg_id:
            self._traffic_tasks[user_id] = asyncio.create_task(
                self._logs_updater(chat_id, user_id, int(msg_id), text)
            )

    async def _handle_users_list(self, chat_id: int) -> None:
        users = self.db.list_users(limit=25)
        if not users:
            await self.send_message(
                chat_id,
                "👥 No users have started the bot yet.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        lines = ["👥 <b>Recent Users (Latest 25)</b>\n"]
        for u in users:
            uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
            started = datetime.datetime.fromtimestamp(u["first_seen"], tz=datetime.timezone.utc).strftime("%m-%d %H:%M")
            ban_tag = " 🚫" if u.get("is_banned") else ""
            lim = u.get("number_limit") or 1
            lines.append(
                f"• <b>{html.escape(u.get('full_name') or 'User')}</b> ({uname}){ban_tag}\n"
                f"  ID: <code>{u['user_id']}</code> | Limit: <b>{lim}</b> | Joined: <code>{started} UTC</code>"
            )
        await self.send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _handle_daily_otps(self, chat_id: int) -> None:
        rows = self.db.get_daily_user_otp_stats(limit=25)
        if not rows:
            await self.send_message(
                chat_id,
                "📊 No user OTP data recorded yet.",
                reply_markup=self._admin_kb(),
            )
            return

        total_today = sum(r["today_otps"] for r in rows)
        total_yest = sum(r["yesterday_otps"] for r in rows)
        lines = [
            "📊 <b>Daily User OTP Report (BDT)</b>",
            f"• Today Total: <b>{total_today}</b> | Yesterday Total: <b>{total_yest}</b>\n",
        ]
        for idx, r in enumerate(rows, start=1):
            uname = f"@{html.escape(r['username'])}" if r.get("username") else "-"
            bal = float(r.get("balance_bdt") or 0.0)
            bal_str = f"{bal:g}" if round(bal, 2) == round(bal, 1) else f"{bal:.2f}"
            lines.append(
                f"{idx}. <b>{html.escape(r.get('full_name') or 'User')}</b> ({uname}) "
                f"[<code>{r['user_id']}</code>]\n"
                f"   Today: <b>{r['today_otps']}</b> | Yest: <b>{r['yesterday_otps']}</b> | "
                f"All: <b>{r['total_otps']}</b> | Bal: <b>{bal_str} tk</b>"
            )
        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())

    async def send_midnight_daily_report(self, date_label: str, day_start: int, day_end: int) -> None:
        if not self.admin_ids:
            return
        rep = self.db.get_daily_summary_report(day_start, day_end)
        lines = [
            "╔══════════════════════╗",
            f"  📊 <b>DAILY REPORT ({html.escape(date_label)})</b>",
            "╚══════════════════════╝",
            "",
            f"📱 <b>Total OTPs:</b> <code>{rep['total_otps']}</code>",
            f"💵 <b>MK Total:</b> <code>{rep['mk_total_bdt']:.2f} ৳</code>",
            f"👤 <b>User Paid:</b> <code>{rep['user_total_bdt']:.2f} ৳</code>",
            f"💰 <b>Net Benefit:</b> <code>{rep['profit_bdt']:.2f} ৳</code>",
        ]
        users = rep.get("users") or []
        if users:
            lines.append("\n👥 <b>Per-User Breakdown:</b>")
            for idx, u in enumerate(users, start=1):
                uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
                earned = float(u.get("earned_bdt") or 0.0)
                bal = float(u.get("balance_bdt") or 0.0)
                lines.append(
                    f"{idx}. <b>{html.escape(u.get('full_name') or 'User')}</b> ({uname}) "
                    f"[<code>{u['user_id']}</code>]\n"
                    f"   OTPs: <b>{u['otps']}</b> | Earned: <b>{earned:.2f} ৳</b> | Bal: <b>{bal:.2f} ৳</b>"
                )
        else:
            lines.append("\n<i>No user OTPs recorded on this day.</i>")

        text = "\n".join(lines)
        if len(text) > 3950:
            text = text[:3900] + "\n\n<i>... (truncated)</i>"
        await self._notify_admins(text)

    async def _handle_today_profit(self, chat_id: int) -> None:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        day_start = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        day_end = int(time.time()) + 1
        rep = self.db.get_daily_summary_report(day_start, day_end)
        lines = [
            "╔══════════════════════╗",
            f"  📈 <b>TODAY PROFIT ({now_bdt.strftime('%Y-%m-%d')})</b>",
            "╚══════════════════════╝",
            "",
            f"📱 <b>Today OTPs:</b> <code>{rep['total_otps']}</code>",
            f"💵 <b>MK Total:</b> <code>{rep['mk_total_bdt']:.2f} ৳</code>",
            f"👤 <b>User Paid:</b> <code>{rep['user_total_bdt']:.2f} ৳</code>",
            f"💰 <b>Net Benefit:</b> <code>{rep['profit_bdt']:.2f} ৳</code>",
        ]
        users = rep.get("users") or []
        if users:
            lines.append("\n👥 <b>Top Users Today:</b>")
            for idx, u in enumerate(users[:10], start=1):
                uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
                earned = float(u.get("earned_bdt") or 0.0)
                lines.append(
                    f"{idx}. <b>{html.escape(u.get('full_name') or 'User')}</b> ({uname}) — "
                    f"<b>{u['otps']} OTP</b> (<b>{earned:.2f} ৳</b>)"
                )
        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())

    async def _handle_withdraw_history(self, chat_id: int) -> None:
        totals = self.db.get_withdraw_totals()
        pending = self.db.list_withdraw_requests(status="pending", limit=10)
        recent = self.db.list_withdraw_requests(limit=15)

        summary = (
            "╔══════════════════════╗\n"
            "  💳 <b>WITHDRAW HISTORY</b>\n"
            "╚══════════════════════╝\n\n"
            f"⏳ <b>Pending:</b> <code>{totals['pending_count']}</code> (<code>{totals['pending_bdt']:.2f} ৳</code>)\n"
            f"📅 <b>Today Paid:</b> <code>{totals['today_paid_bdt']:.2f} ৳</code>\n"
            f"🗓 <b>This Month Paid:</b> <code>{totals['month_paid_bdt']:.2f} ৳</code>\n"
            f"💰 <b>All-Time Paid:</b> <code>{totals['all_paid_bdt']:.2f} ৳</code>"
        )
        if recent:
            summary += "\n\n📜 <b>Recent Requests:</b>"
            for r in recent[:10]:
                icon = "⏳" if r["status"] == "pending" else ("✅" if r["status"] == "approved" else "❌")
                summary += (
                    f"\n{icon} <b>#{r['id']}</b> | <code>{r['user_id']}</code> | "
                    f"{html.escape(r['method'])} | <b>{float(r['amount_bdt']):.1f} ৳</b>"
                )
        await self.send_message(chat_id, summary, reply_markup=self._admin_kb())

        for r in pending[:5]:
            uname = f"@{html.escape(r['username'])}" if r.get("username") else "-"
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "✅ Approve", "callback_data": f"wd_approve:{r['id']}", "style": "success"},
                        {"text": "❌ Reject", "callback_data": f"wd_reject:{r['id']}", "style": "danger"},
                    ]
                ]
            }
            await self.send_message(
                chat_id,
                (
                    f"⏳ <b>Pending Withdraw #{r['id']}</b>\n"
                    f"👤 {html.escape(r.get('full_name') or 'User')} ({uname}) [<code>{r['user_id']}</code>]\n"
                    f"💳 {html.escape(r['method'])} | 💵 <b>{float(r['amount_bdt']):.1f} ৳</b> | "
                    f"📱 <code>{html.escape(r['account'])}</code>"
                ),
                reply_markup=kb,
            )

    async def apply_lucky_code(self, user_id: int, earn: float) -> float:
        """Admin-controlled lucky bonus: random codes pay extra to the user."""
        if earn <= 0 or self.db.get_setting("lucky_enabled", "off") != "on":
            return earn
        try:
            chance = float(self.db.get_setting("lucky_chance_pct", "5") or 5)
            bonus = round(float(self.db.get_setting("lucky_bonus_tk", "2") or 2), 2)
        except ValueError:
            return earn
        if bonus <= 0 or chance <= 0 or random.random() * 100 >= min(chance, 100):
            return earn
        self.db.adjust_user_balance(user_id, "add", bonus)
        try:
            await self.send_message(
                user_id,
                f"🍀 <b>Lucky Code!</b>\nExtra bonus added: <b>+{bonus:g} tk</b> 🎉",
            )
        except Exception:
            pass
        return round(earn + bonus, 2)

    async def _process_lucky_code(self, chat_id: int, raw: str) -> None:
        text = raw.strip().lower()
        if text == "off":
            self.db.set_setting("lucky_enabled", "off")
            await self.send_message(chat_id, "🍀 Lucky Code <b>OFF</b> kore dilam.", reply_markup=self._admin_kb())
            return
        parts = text.replace("%", "").split()
        try:
            chance = float(parts[0]); bonus = round(float(parts[1]), 2)
            if not (0 < chance <= 100) or bonus <= 0:
                raise ValueError
        except (ValueError, IndexError):
            await self.send_message(
                chat_id,
                "⚠️ Format: <code>5 2</code> (5% chance, 2 tk bonus) ba <code>off</code>",
                reply_markup=self._admin_kb(),
            )
            return
        self.db.set_setting("lucky_enabled", "on")
        self.db.set_setting("lucky_chance_pct", f"{chance:g}")
        self.db.set_setting("lucky_bonus_tk", f"{bonus:g}")
        await self.send_message(
            chat_id,
            f"✅ 🍀 <b>Lucky Code ON</b> — {chance:g}% code e user extra <b>{bonus:g} tk</b> pabe.",
            reply_markup=self._admin_kb(),
        )


    _APINUM_PROVIDERS = (
        ("mk", "MK Network"),
        ("ivas", "IVAS"),
        ("miahsms", "MiahSMS"),
        ("stex", "STEX"),
        ("voltx", "VoltxSMS"),
    )

    def _provider_on(self, prov: str) -> bool:
        return {
            "mk": self._is_mk_enabled,
            "ivas": self._is_ivas_enabled,
            "miahsms": self._is_miahsms_enabled,
            "stex": self._is_stex_enabled,
            "voltx": self._is_voltx_enabled,
        }[prov]()

    def _apinum_ranges(self, prov: str, svc: str) -> list[tuple[str, str]]:
        """(label, range_code) list for one provider + service. Admin bypasses Hide/Show."""
        if prov == "ivas":
            return [
                (f"{r['range_name']} ({int(r.get('avail') or 0)})", f"IV:{r['range_name']}")
                for r in self.db.list_all_ranges_stock()
                if int(r.get("avail") or 0) > 0
            ]
        rows = get_countries_for_service(
            svc,
            dynamic_rows=self.db.get_dynamic_ranges(),
            include_mk=prov == "mk",
            include_miahsms=prov == "miahsms",
            include_stex=prov == "stex",
            include_voltx=prov == "voltx",
        )
        prefix = {"miahsms": "MS:", "stex": "SX:", "voltx": "VX:"}.get(prov, "")
        out = []
        for c in rows:
            if prefix and not c.range_code.startswith(prefix):
                continue
            if prov == "mk" and ":" in c.range_code:
                continue
            out.append((f"{c.label} {c.range_code}", c.range_code))
        return out

    async def _send_apinum_apis(self, chat_id: int, user_id: int) -> None:
        rows = []
        for k, name in self._APINUM_PROVIDERS:
            on = self._provider_on(k)
            rows.append([{
                "text": f"{'✅' if on else '❌'} {name} — {'ON' if on else 'OFF'}",
                "callback_data": f"apinum_toggle:{k}",
                "style": "success" if on else "danger",
            }])
        rows.append([{
            "text": f"🌐 MK Link: {self._mk_domain_label()}",
            "callback_data": "api_mk_url",
            "style": "primary",
        }])
        await self.send_message(
            chat_id,
            (
                "📡 <b>API Number (Admin Only)</b>\n"
                "Default shob API <b>ON</b> thake.\n"
                "Ekta API <b>OFF</b> korle user shei API er number pabe na, ar "
                "Get Number er service/country theke shei API er range auto hide hoye jabe.\n"
                "API te chap dile ON/OFF hobe:"
            ),
            reply_markup={"inline_keyboard": rows},
        )

    async def _send_apinum_services(self, chat_id: int, user_id: int, prov: str) -> None:
        name = dict(self._APINUM_PROVIDERS)[prov]
        if prov == "ivas":
            services = [s for s in SERVICE_CHOICES]
        else:
            services = [s for s in get_all_services(self.db.get_dynamic_ranges()) if self._apinum_ranges(prov, s)]
        self._apinum[user_id] = {"prov": prov, "services": services}
        if not services:
            await self.send_message(
                chat_id,
                f"📡 <b>{name}</b>\n\n⚠️ Ei API te ekhon kono service/range nai. Console sync hole ashbe.",
                reply_markup={"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "apinum_back_api", "style": "danger"}]]},
            )
            return
        rows = []
        for i in range(0, len(services), 2):
            rows.append([
                {"text": svc, "callback_data": f"apinum_svc:{j}", "style": "primary"}
                for j, svc in enumerate(services[i:i + 2], start=i)
            ])
        rows.append([{"text": "⬅️ Back", "callback_data": "apinum_back_api", "style": "danger"}])
        await self.send_message(
            chat_id,
            f"📡 <b>{name}</b> — Service choose koro",
            reply_markup={"inline_keyboard": rows},
        )

    async def _send_apinum_ranges(self, chat_id: int, user_id: int, svc: str) -> None:
        sess = self._apinum.get(user_id) or {}
        prov = sess.get("prov") or "mk"
        name = dict(self._APINUM_PROVIDERS)[prov]
        ranges = self._apinum_ranges(prov, svc)[:60]
        sess["svc"] = svc
        sess["ranges"] = ranges
        self._apinum[user_id] = sess
        if not ranges:
            await self.send_message(
                chat_id,
                f"📡 <b>{name} → {html.escape(svc)}</b>\n\n⚠️ Ei API te ei service er country/range ekhon nai.",
                reply_markup={"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": "apinum_back_svc", "style": "danger"}]]},
            )
            return
        rows = [[{"text": label[:60], "callback_data": f"apinum_range:{i}", "style": "primary"}] for i, (label, _c) in enumerate(ranges)]
        rows.append([{"text": "⬅️ Back", "callback_data": "apinum_back_svc", "style": "danger"}])
        await self.send_message(
            chat_id,
            f"📡 <b>{name} → {html.escape(svc)}</b>\nCountry/range chap dile shudhu {name} thekei number ashbe:",
            reply_markup={"inline_keyboard": rows},
        )

    async def _process_number_timer(self, chat_id: int, raw: str) -> None:
        global _NUMBER_TIMER_MINUTES
        try:
            minutes = int(float(raw.strip()))
            if minutes < 0 or minutes > 60:
                raise ValueError
        except ValueError:
            await self.send_message(
                chat_id,
                "⚠️ <b>1–60</b> er moddhe minute pathao, jemon <code>15</code>, <code>25</code>, <code>60</code>. Bondho korte <code>0</code>",
                reply_markup=self._admin_kb(),
            )
            return
        _NUMBER_TIMER_MINUTES = minutes
        self.db.set_setting("number_timer_minutes", str(minutes))
        msg = (
            "⏳ Number Timer <b>OFF</b> — number auto-expire hobe na."
            if minutes == 0
            else f"✅ ⏳ <b>Number Timer {minutes} min</b> — code na ashle {minutes} min por number auto-release hobe, user card eo dekhabe."
        )
        await self.send_message(chat_id, msg, reply_markup=self._admin_kb())

    async def _process_min_withdraw(self, chat_id: int, raw: str) -> None:
        try:
            val = round(float(raw.strip()), 2)
            if val <= 0:
                raise ValueError
        except ValueError:
            await self.send_message(chat_id, "⚠️ Invalid amount. Example: <code>200</code>", reply_markup=self._admin_kb())
            return
        self.db.set_setting("min_withdraw_bdt", f"{val:g}")
        await self.send_message(
            chat_id,
            f"✅ Minimum Withdraw updated to <b>{val:.1f} ৳</b>.",
            reply_markup=self._admin_kb(),
        )

    async def _process_global_rate(self, chat_id: int, raw: str) -> None:
        val_raw = raw.strip().lower()
        if val_raw in ("reset", "off"):
            self.db.set_setting("global_rate_pct", "off")
            await self.send_message(
                chat_id,
                "♻️ Global Rate % turned <b>OFF</b>. Restored default country rates.",
                reply_markup=self._admin_kb(),
            )
            return
        try:
            pct = round(float(val_raw.rstrip("%")), 2)
            if pct < 0 or pct > 100:
                raise ValueError
        except ValueError:
            await self.send_message(
                chat_id,
                "⚠️ Enter a valid percentage (0–100) or <code>reset</code>.",
                reply_markup=self._admin_kb(),
            )
            return
        self.db.set_setting("global_rate_pct", f"{pct:g}")
        await self.send_message(
            chat_id,
            f"✅ Global User Rate set to <b>{pct:g}%</b> of MK rate (custom per-range overrides still apply).",
            reply_markup=self._admin_kb(),
        )

    async def _process_user_rate(self, chat_id: int, raw: str) -> None:
        parts = raw.strip().split()
        if len(parts) != 2 or not parts[0].lstrip("-").isdigit():
            await self.send_message(
                chat_id,
                "⚠️ Format: <code>User_ID Percent</code> (e.g. <code>123456789 120</code> or <code>123456789 reset</code>)",
                reply_markup=self._admin_kb(),
            )
            return
        target_uid = int(parts[0])
        val_raw = parts[1].lower().rstrip("%")
        if val_raw == "reset":
            ok = self.db.set_user_rate_pct(target_uid, None)
            msg = (
                f"♻️ Reset rate for <code>{target_uid}</code> back to <b>100%</b>."
                if ok
                else f"❌ User <code>{target_uid}</code> not found in database."
            )
            await self.send_message(chat_id, msg, reply_markup=self._admin_kb())
            return
        try:
            pct = round(float(val_raw), 2)
            if pct < 0 or pct > 500:
                raise ValueError
        except ValueError:
            await self.send_message(
                chat_id,
                "⚠️ Invalid percentage (0–500).",
                reply_markup=self._admin_kb(),
            )
            return
        ok = self.db.set_user_rate_pct(target_uid, pct)
        msg = (
            f"✅ Per-OTP rate for <code>{target_uid}</code> set to <b>{pct:g}%</b> of normal rate."
            if ok
            else f"❌ User <code>{target_uid}</code> not found in database."
        )
        await self.send_message(chat_id, msg, reply_markup=self._admin_kb())

    async def _process_bot_notice(self, chat_id: int, raw: str) -> None:
        txt = raw.strip()
        if txt.lower() in ("clear", "off", "none"):
            self.db.set_setting("bot_notice", "")
            await self.send_message(chat_id, "🗑 Bot notice cleared.", reply_markup=self._admin_kb())
            return
        self.db.set_setting("bot_notice", txt)
        await self.send_message(
            chat_id,
            f"✅ Bot notice updated:\n\n📢 {html.escape(txt)}",
            reply_markup=self._admin_kb(),
        )

    async def _send_txt_backup(self, chat_id: int) -> bool:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_str = datetime.datetime.now(bdt).strftime("%Y-%m-%d %H:%M:%S BDT")
        stats = self.db.get_stats()
        users = self.db.list_users(limit=5000)
        wd_rows = self.db.list_withdraw_requests(limit=200)
        wd_totals = self.db.get_withdraw_totals()
        custom_rates = self.db.get_custom_user_rates()

        lines = [
            "========================================",
            "MR PRIME NUMBER BOT - TEXT BACKUP",
            f"Generated: {now_str}",
            "========================================",
            f"Total Users: {stats['total_users']}",
            f"Total SMS: {stats['total_messages']}",
            f"Pending Withdraw: {wd_totals['pending_count']} ({wd_totals['pending_bdt']:.2f} BDT)",
            f"All-Time Paid: {wd_totals['all_paid_bdt']:.2f} BDT",
            f"Min Withdraw: {self._get_min_withdraw():.1f} BDT",
            f"Global Rate %: {self.db.get_setting('global_rate_pct', 'off')}",
            f"Notice: {self._get_bot_notice() or 'None'}",
            "",
            "--- USERS (ID | Name | Username | Balance BDT | Limit | Banned) ---",
        ]
        for u in users:
            uname = f"@{u['username']}" if u.get("username") else "-"
            bal = float(u.get("balance_bdt") or 0.0)
            lines.append(
                f"{u['user_id']} | {u.get('full_name') or 'User'} | {uname} | "
                f"{bal:.2f} BDT | Limit:{u.get('number_limit') or 1} | Banned:{u.get('is_banned') or 0}"
            )

        if custom_rates:
            lines.append("")
            lines.append("--- CUSTOM USER RATES ---")
            for k, v in sorted(custom_rates.items()):
                lines.append(f"{k}: {v:.2f} BDT")

        if wd_rows:
            lines.append("")
            lines.append("--- WITHDRAW REQUESTS (ID | UserID | Method | Amount | Account | Status) ---")
            for r in wd_rows:
                lines.append(
                    f"#{r['id']} | {r['user_id']} | {r['method']} | {float(r['amount_bdt']):.2f} BDT | "
                    f"{r['account']} | {r['status']}"
                )

        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                prefix="prime_bot_backup_",
                suffix=".txt",
                encoding="utf-8",
                delete=False,
            ) as fp:
                fp.write("\n".join(lines))
                tmp_path = fp.name
            return await self.send_document(
                chat_id,
                tmp_path,
                caption=f"📄 Prime Bot TXT Backup ({now_str})",
            )
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    async def _process_user_balance(self, chat_id: int, raw: str) -> None:
        parts = raw.strip().split()
        if len(parts) != 2 or not parts[0].isdigit():
            await self.send_message(
                chat_id,
                "⚠️ Format: <code>User_ID +10</code>, <code>User_ID -5</code>, or <code>User_ID =50</code>",
                reply_markup=self._admin_kb(),
            )
            return

        target_uid = int(parts[0])
        expr = parts[1].strip()
        try:
            if expr.startswith("="):
                mode = "set"
                amount = float(expr[1:])
            else:
                mode = "add"
                amount = float(expr)
        except ValueError:
            await self.send_message(
                chat_id,
                "⚠️ Invalid amount. Example: <code>123456789 +10</code>",
                reply_markup=self._admin_kb(),
            )
            return

        old_bal = self.db.get_user_balance(target_uid)
        new_bal = self.db.adjust_user_balance(target_uid, mode, amount)
        if new_bal is None:
            await self.send_message(
                chat_id,
                f"❌ User <code>{target_uid}</code> not found in database.",
                reply_markup=self._admin_kb(),
            )
            return

        bal_str = f"{new_bal:g}" if round(new_bal, 2) == round(new_bal, 1) else f"{new_bal:.2f}"
        await self.send_message(
            chat_id,
            f"✅ Updated balance for <code>{target_uid}</code>.\n💰 New Balance: <b>{bal_str} tk</b>",
            reply_markup=self._admin_kb(),
        )
        if mode == "add" and amount > 0:
            amt_str = f"{amount:g}" if round(amount, 2) == round(amount, 1) else f"{amount:.2f}"
            unlock_line = ""
            if old_bal < WITHDRAW_UNLOCK_BALANCE <= new_bal:
                unlock_line = "\n🎉 <b>Withdraw Unlocked!</b> The 𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪 button is now in your menu below 👇"
            await self.send_message(
                target_uid,
                f"🎁 <b>Bonus Added!</b>\nAdmin added <b>+{amt_str} tk</b> to your balance.\n💰 Balance: <b>{bal_str} tk</b>{unlock_line}",
                # Carry the refreshed menu so WITHDRAW appears at once if
                # this bonus pushed the user to 205+ tk.
                reply_markup=self._user_menu_keyboard(target_uid),
            )

    def _country_rate_groups(self) -> dict[str, dict[str, Any]]:
        """Country -> {label, ranges[]} from catalog + live dynamic ranges."""
        groups: dict[str, dict[str, Any]] = {}

        def add(country: str, label: str, code: str) -> None:
            country = country.strip()
            if not country or country.lower() == "unknown":
                return
            g = groups.setdefault(country, {"label": label, "ranges": []})
            if code and code not in g["ranges"]:
                g["ranges"].append(code)

        for c in MK_CATALOG:
            add(c.country, c.label, c.range_code)
        # Nigeria is always available in Instagram, so it is always settable.
        add("Nigeria", "🇳🇬 Nigeria", "234XXX")
        for row in self.db.get_dynamic_ranges():
            code = str(row.get("range_code") or "").strip()
            country = str(row.get("country") or "").strip()
            bare = code
            for pfx in ("MS:", "SX:", "VX:"):
                if bare.startswith(pfx):
                    bare = bare[len(pfx):]
                    break
            if not country or country.lower() == "unknown":
                country = country_for_range(bare)
            flag, _ = format_country_with_flag(country, bare)
            add(country, f"{flag} {country}", code)
        return groups

    @staticmethod
    def _extract_provider_rate(obj: Any) -> float:
        """Provider payout from an API object, any common field name."""
        if not isinstance(obj, dict):
            return 0.0
        for k in ("provider_rate", "rate_bdt", "payout_bdt", "earning_bdt",
                  "price_bdt", "bdt", "rate", "price", "payout", "earning", "amount"):
            v = obj.get(k)
            if v is not None:
                try:
                    r = float(str(v).replace("$", "").replace(",", "").strip() or 0)
                except ValueError:
                    r = 0.0
                if r > 0:
                    return r
        for k in ("rate_usd", "payout_usd", "earning_usd", "usd"):
            v = obj.get(k)
            if v is not None:
                try:
                    r = round(float(str(v).replace("$", "").strip() or 0) * 100, 4)
                except ValueError:
                    r = 0.0
                if r > 0:
                    return r
        return 0.0

    @staticmethod
    def _bare_range(code: str) -> str:
        for pfx in ("MS:", "SX:", "VX:", "IV:"):
            if code.startswith(pfx):
                return code[len(pfx):]
        return code

    def _country_rate_line(self, country: str, group: dict[str, Any], custom: dict[str, float]) -> str:
        # User rate: country key/prefix wins, else per-range effective.
        user_rates: list[float] = []
        provider_rates: list[float] = []
        for code in group["ranges"]:
            bare = self._bare_range(code).upper()
            user_rates.append(
                self.db.get_effective_user_rate(code, get_default_user_rate(bare))
            )
            mk_bdt = (
                self.db.get_provider_rate(code)
                or RANGE_RATES.get(bare, (0.0, 0.0))[0]
                or DEFAULT_PROVIDER_RATE_BDT
            )
            provider_rates.append(mk_bdt)
        user_str = "/".join(f"{r:g}" for r in sorted(set(user_rates))) or "0"
        custom_tag = " ✏️" if (
            country.upper() in custom
            or any(self._bare_range(c).upper() in custom or c.upper() in custom for c in group["ranges"])
        ) else ""
        if provider_rates and user_rates:
            profits = sorted({round(p - u, 2) for p in provider_rates for u in user_rates})
            profit_str = "/".join(f"{r:g}" for r in profits)
            prov_str = "/".join(f"{r:g}" for r in sorted(set(provider_rates)))
            return (
                f"{group['label']} → User <b>{user_str} tk</b>{custom_tag} | "
                f"Provider {prov_str} tk | Profit <b>{profit_str} tk/code</b>"
            )
        return f"{group['label']} → User <b>{user_str} tk</b>{custom_tag}"

    async def _send_set_rate_prompt(self, chat_id: int) -> None:
        custom = self.db.get_custom_user_rates()
        groups = self._country_rate_groups()
        lines = [
            "💱 <b>Country-wise User Rate (per OTP code)</b>",
            "Admin je country te jot tk set korbe, user code proti tot tk pabe.",
            "Profit = Provider rate − User rate",
            "API te rate na paile default: Provider 1.53 tk, User 1 tk, Profit 0.53 tk/code\n",
        ]
        for country in sorted(groups):
            lines.append(self._country_rate_line(country, groups[country], custom))
        lines.append(
            "\nSet korte pathao: <code>CountryName RATE</code>"
            "\nExample: <code>Nigeria 1.5</code>  •  <code>Italy 0.25</code>"
            "\nRange diyeo hobe: <code>393XXX 0.25</code>"
            "\nDefault firate: <code>Nigeria reset</code>"
            "\nProvider rate set korte: <code>Nigeria provider 1.53</code>"
        )
        # Send in chunks so a long country list never breaks the limit.
        chunk = ""
        first = True
        for line in lines:
            if len(chunk) + len(line) + 1 > 3500 and chunk:
                await self.send_message(
                    chat_id, chunk,
                    reply_markup=cancel_keyboard() if first else None,
                )
                first = False
                chunk = ""
            chunk = f"{chunk}\n{line}" if chunk else line
        if chunk:
            await self.send_message(
                chat_id, chunk,
                reply_markup=cancel_keyboard() if first else None,
            )

    async def _process_set_rate(self, chat_id: int, raw: str) -> None:
        parts = raw.strip().split()
        if len(parts) < 2:
            await self.send_message(
                chat_id,
                "⚠️ Format: <code>Nigeria 1.5</code> or <code>Italy 0.25</code> or <code>Nigeria reset</code>",
                reply_markup=self._admin_kb(),
            )
            return

        val_raw = parts[-1].lower()
        set_provider = len(parts) >= 3 and parts[-2].lower() == "provider"
        target = " ".join(parts[:-2] if set_provider else parts[:-1]).strip()
        groups = self._country_rate_groups()

        # Resolve target: country name, range code, or digit prefix.
        country: str | None = None
        for name in groups:
            if name.lower() == target.lower():
                country = name
                break
        range_only: str | None = None
        if country is None:
            t_up = target.upper()
            for name, g in groups.items():
                if any(c.upper() == t_up or self._bare_range(c).upper() == t_up for c in g["ranges"]):
                    country = name
                    range_only = t_up
                    break
            if country is None and t_up in RANGE_RATES:
                range_only = t_up
            if country is None and target.isdigit():
                for name, g in groups.items():
                    if any(
                        "".join(ch for ch in self._bare_range(c) if ch.isdigit()).startswith(target)
                        for c in g["ranges"]
                    ):
                        country = name
                        break
        if country is None and range_only is None:
            await self.send_message(
                chat_id,
                f"⚠️ Country/range <code>{html.escape(target)}</code> pawa gelo na. "
                "Set Rate list theke exact country name likho, jemon <code>Nigeria 1.5</code>.",
                reply_markup=self._admin_kb(),
            )
            return

        # Keys to write: country name + digit prefix + every range variant,
        # so the rate applies on every API (MK/MS/SX/VX/IVAS) and future ranges.
        keys: list[str] = []
        if range_only and country is None:
            keys = [range_only]
            label = range_only
        elif range_only:
            keys = [range_only]
            label = f"{groups[country]['label']} ({range_only})"
        else:
            label = groups[country]["label"]
            keys.append(country.upper())
            prefixes = {
                "".join(ch for ch in self._bare_range(c) if ch.isdigit())
                for c in groups[country]["ranges"]
            }
            # Common digit prefix of the country's ranges (Nigeria -> 234).
            if prefixes:
                common = os.path.commonprefix(sorted(prefixes))
                if len(common) >= 2:
                    keys.append(common)
            for code in groups[country]["ranges"]:
                bare = self._bare_range(code).upper()
                keys += [bare, f"MS:{bare}", f"SX:{bare}", f"VX:{bare}"]
        keys = list(dict.fromkeys(keys))

        if val_raw == "reset":
            for k in keys:
                if set_provider:
                    self.db.set_custom_provider_rate(k, None)
                else:
                    self.db.set_custom_user_rate(k, None)
            await self.send_message(
                chat_id,
                f"♻️ <b>{html.escape(label)}</b> rate default e fire gelo.",
                reply_markup=self._admin_kb(),
            )
            return

        try:
            rate_bdt = float(val_raw)
            if rate_bdt < 0:
                raise ValueError
        except ValueError:
            await self.send_message(
                chat_id,
                "⚠️ Invalid rate amount. Example: <code>Nigeria 1.5</code>",
                reply_markup=self._admin_kb(),
            )
            return

        for k in keys:
            if set_provider:
                self.db.set_custom_provider_rate(k, rate_bdt)
            else:
                self.db.set_custom_user_rate(k, rate_bdt)

        if set_provider:
            # Show resulting profit with the current user rate.
            user_rate = self.db.get_effective_user_rate(
                groups[country]["ranges"][0] if country else (range_only or ""),
                get_default_user_rate(
                    self._bare_range(groups[country]["ranges"][0]).upper() if country else (range_only or "")
                ),
            ) if (country or range_only) else 0.0
            profit = round(rate_bdt - user_rate, 2)
            await self.send_message(
                chat_id,
                (
                    f"✅ <b>{html.escape(label)}</b> provider rate set: <b>{rate_bdt:g} tk/code</b>\n"
                    f"User rate: <b>{user_rate:g} tk</b> | Profit: <b>{profit:g} tk/code</b>"
                    f"\n100 code e profit: <b>{round(profit * 100, 2):g} tk</b>"
                ),
                reply_markup=self._admin_kb(),
            )
            return

        # Profit view for this country/range.
        provider_rates: list[float] = []
        if country:
            for code in groups[country]["ranges"]:
                mk_bdt = (
                    self.db.get_provider_rate(code)
                    or RANGE_RATES.get(self._bare_range(code).upper(), (0.0, 0.0))[0]
                    or DEFAULT_PROVIDER_RATE_BDT
                )
                provider_rates.append(mk_bdt)
        elif range_only:
            mk_bdt = (
                self.db.get_provider_rate(range_only)
                or RANGE_RATES.get(range_only, (0.0, 0.0))[0]
                or DEFAULT_PROVIDER_RATE_BDT
            )
            provider_rates.append(mk_bdt)
        if provider_rates:
            prov = max(provider_rates)
            profit = round(prov - rate_bdt, 2)
            warn = "\n⚠️ <b>User rate provider rate er cheye besi — code proti loss hobe!</b>" if profit < 0 else ""
            profit_line = (
                f"\nProvider rate: <b>{prov:g} tk</b> | Profit: <b>{profit:g} tk/code</b>"
                f"\n100 code e profit: <b>{round(profit * 100, 2):g} tk</b>{warn}"
            )
        else:
            profit_line = ""
        await self.send_message(
            chat_id,
            (
                f"✅ <b>{html.escape(label)}</b> user rate set: <b>{rate_bdt:g} tk/code</b>"
                f"{profit_line}"
            ),
            reply_markup=self._admin_kb(),
        )

    @staticmethod
    def _health_rank(health: str) -> int:
        h = health.lower()
        if "excellent" in h:
            return 0
        if "good" in h:
            return 1
        if "fair" in h or "ok" in h:
            return 2
        return 3

    async def _fetch_mk_access_list_text(self) -> str:
        if not self.mk.is_configured:
            return "⚠️ Set <code>MK_API_KEY</code> in <code>.env</code> to view MK Access List."
        try:
            acc = await self.mk.access_list(limit=500)
            items = self._extract_items(acc)
        except MKNetworkError as exc:
            return f"⚠️ Could not load MK Access List: <code>{html.escape(exc.message)}</code>"

        header = (
            "╔══════════════════════╗\n"
            "  🌐 <b>PRIME ACCESS LIST</b>\n"
            "╚══════════════════════╝"
        )
        if not items:
            return f"{header}\n\nNo active ranges returned."

        sorted_items = sorted(
            items,
            key=lambda x: self._health_rank(str(x.get("health") or x.get("status") or "")),
        )

        lines = [header, f"\n📊 <b>Total Ranges:</b> {len(sorted_items)} (Top 15 shown)\n"]
        for idx, it in enumerate(sorted_items[:15], start=1):
            country = str(it.get("country") or "Unknown")
            rng = str(it.get("range") or it.get("range_code") or "-")
            cat = find_country_by_label(rng) or find_country_by_label(country)
            country_disp = cat.label if cat else country
            health = str(it.get("health") or it.get("status") or "-")
            hl = health.lower()
            svcs = it.get("services") or it.get("platforms") or it.get("operator") or ""
            if isinstance(svcs, list):
                svcs = ", ".join(str(s) for s in svcs)
            last_act = str(it.get("last_otp") or it.get("last_activity") or it.get("updated_at") or "")
            meta_parts = [p for p in [str(svcs).strip(), health, last_act] if p and p != "-"]
            lines.append(
                f"{idx}. <b>{html.escape(country_disp)}</b> — <code>{html.escape(rng)}</code>\n"
                f"   <i>{html.escape(' | '.join(meta_parts))}</i>"
            )

        lines.append("\n──────────────────────")
        lines.append("<i>⚡ Auto-updates every 5s</i>")
        return "\n".join(lines)

    async def _access_list_updater(
        self,
        chat_id: int,
        user_id: int,
        message_id: int,
        initial_text: str,
    ) -> None:
        last_text = initial_text
        while self._user_state.get(user_id) == "viewing_access_list":
            await asyncio.sleep(5)
            if self._user_state.get(user_id) != "viewing_access_list":
                break
            new_text = await self._fetch_mk_access_list_text()
            if new_text == last_text:
                continue
            res = await self.edit_message_text(chat_id, message_id, new_text)
            if res and res.get("ok"):
                last_text = new_text
            elif res and res.get("error_code") == 429:
                retry_after = int((res.get("parameters") or {}).get("retry_after", 3))
                await asyncio.sleep(retry_after)
            elif res and res.get("error_code") == 400 and "not modified" not in str(res.get("description", "")).lower():
                break

    async def _send_mk_access_list(self, chat_id: int, user_id: int) -> None:
        self._stop_traffic_task(user_id)
        self._user_state[user_id] = "viewing_access_list"
        text = await self._fetch_mk_access_list_text()
        res = await self.send_message(
            chat_id,
            text,
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )
        msg_id = (res or {}).get("result", {}).get("message_id")
        if msg_id:
            self._traffic_tasks[user_id] = asyncio.create_task(
                self._access_list_updater(chat_id, user_id, int(msg_id), text)
            )

    async def _handle_country_stock(self, chat_id: int) -> None:
        stock = self.db.list_all_ranges_stock()
        if not stock:
            await self.send_message(
                chat_id,
                "📦 No numbers in stock.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        lines = ["📦 <b>Country / Range Stock</b>\n"]
        for s in stock[:30]:
            lines.append(
                f"• <b>{html.escape(s['range_name'])}</b>: "
                f"Avail <b>{s['avail']}</b> | Assigned {s['assigned']} | Used {s['used']}"
            )
        await self.send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _handle_delete_range_prompt(self, chat_id: int, user_id: int) -> None:
        stock = self.db.list_all_ranges_stock()
        if not stock:
            await self.send_message(
                chat_id,
                "⚠️ No ranges found to delete.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        self._user_state[user_id] = "awaiting_delete_range"
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for s in stock[:20]:
            row.append({"text": s["range_name"]})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": "Cancel"}])
        await self.send_message(
            chat_id,
            "🗑 <b>Tap or send the exact Range Name to delete all its numbers:</b>",
            reply_markup={"keyboard": rows, "resize_keyboard": True},
        )

    async def _handle_recent_sms(self, chat_id: int) -> None:
        msgs = self.db.get_recent_messages(limit=10)
        if not msgs:
            await self.send_message(
                chat_id,
                "📭 No SMS received yet.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        lines = ["📩 <b>Recent 10 Incoming SMS</b>\n"]
        for m in msgs:
            otp_str = f"<code>{html.escape(m['otp'])}</code>" if m.get("otp") else "-"
            lines.append(
                f"• <b>{html.escape(m.get('source') or 'Unknown')}</b> | "
                f"<code>+{html.escape(m['number'])}</code> | OTP: {otp_str}"
            )
        await self.send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _process_set_limit(self, chat_id: int, text: str) -> None:
        parts = text.split()
        if len(parts) != 2 or not parts[0].lstrip("-").isdigit() or not parts[1].isdigit():
            await self.send_message(
                chat_id,
                "⚠️ Invalid format. Use: <code>User_ID Limit</code> (e.g. <code>123456789 5</code>)",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        target_id = int(parts[0])
        limit_val = int(parts[1])
        if not 1 <= limit_val <= 15:
            await self.send_message(
                chat_id,
                "⚠️ Limit must be between <b>1</b> and <b>15</b>.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        updated = self.db.set_user_number_limit(target_id, limit_val)
        if not updated:
            await self.send_message(
                chat_id,
                f"⚠️ User <code>{target_id}</code> not found in database (user must /start the bot first).",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        await self.send_message(
            chat_id,
            f"✅ Number limit for <code>{target_id}</code> set to <b>{limit_val}</b>.",
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _process_ban_toggle(self, chat_id: int, text: str) -> None:
        if not text.lstrip("-").isdigit():
            await self.send_message(
                chat_id,
                "⚠️ Invalid User ID.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return
        target_id = int(text)
        currently_banned = self.db.is_user_banned(target_id)
        updated = self.db.set_user_banned(target_id, not currently_banned)
        if not updated:
            await self.send_message(
                chat_id,
                f"⚠️ User <code>{target_id}</code> not found in database.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return
        status = "BANNED 🚫" if not currently_banned else "UNBANNED ✅"
        await self.send_message(
            chat_id,
            f"User <code>{target_id}</code> is now <b>{status}</b>.",
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _process_bulk_add(
        self,
        chat_id: int,
        body: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        items: list[tuple[str, str]] = []
        for token in body.replace(",", "\n").splitlines():
            token = token.strip()
            if not token:
                continue
            if "|" in token:
                num, rname = token.split("|", 1)
                items.append((num.strip(), rname.strip()))
            else:
                for num in token.split():
                    items.append((num.strip(), "Unknown"))

        added = self.db.bulk_upsert_numbers(items)
        await self.send_message(
            chat_id,
            f"✅ Added/updated <b>{added}</b> numbers in pool.",
            reply_markup=reply_markup or admin_panel_keyboard(),
        )

    async def _process_broadcast(self, admin_chat_id: int, text: str) -> None:
        user_ids = self.db.get_all_user_ids()
        sent = 0
        failed = 0
        for uid in user_ids:
            res = await self.send_message(uid, f"📢 <b>Announcement</b>\n\n{html.escape(text)}")
            if res and res.get("ok"):
                sent += 1
            else:
                failed += 1
        await self.send_message(
            admin_chat_id,
            f"✅ Broadcast complete: <b>{sent}</b> sent, <b>{failed}</b> failed.",
            reply_markup=admin_panel_keyboard(self._is_maintenance()),
        )

    async def _handle_all_user_ids(self, chat_id: int) -> None:
        users = self.db.list_all_users_basic()
        if not users:
            await self.send_message(chat_id, "👥 No users yet.", reply_markup=self._admin_kb())
            return

        lines = [f"🆔 <b>All User IDs ({len(users)} total)</b>\n"]
        for idx, u in enumerate(users[:60], start=1):
            uname = f"@{html.escape(u['username'])}" if u.get("username") else "-"
            name = html.escape(u.get("full_name") or "User")
            ban = " 🚫" if u.get("is_banned") else ""
            lines.append(f"{idx}. <code>{u['user_id']}</code> — {name} ({uname}){ban}")

        if len(users) > 60:
            lines.append(f"\n<i>Showing first 60 of {len(users)}. Full list attached as .txt below.</i>")

        await self.send_message(chat_id, "\n".join(lines), reply_markup=self._admin_kb())

        if len(users) > 60:
            tmp_path = os.path.join(tempfile.gettempdir(), "all_user_ids.txt")
            try:
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    for idx, u in enumerate(users, start=1):
                        uname = f"@{u['username']}" if u.get("username") else "-"
                        fh.write(f"{idx}. {u['user_id']} | {u.get('full_name') or 'User'} ({uname})\n")
                await self.send_document(chat_id, tmp_path, caption=f"📄 All {len(users)} User IDs")
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def _format_uptime(seconds: float) -> str:
        total = max(0, int(seconds))
        days, rem = divmod(total, 86400)
        hours, rem = divmod(rem, 3600)
        mins, secs = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours or days:
            parts.append(f"{hours}h")
        parts.append(f"{mins}m {secs}s")
        return " ".join(parts)

    async def _handle_success_rates(self, chat_id: int) -> None:
        rows = self.db.get_country_success_rates(hours=24, limit=25)
        if not rows:
            await self.send_message(
                chat_id,
                "📈 <b>Country Success Rate (Last 24h)</b>\n\nNo number requests recorded in the last 24 hours.",
                reply_markup=self._admin_kb(),
            )
            return
        prov_icon = {"mk": "⚡", "miahsms": "🔹", "stex": "💠", "voltx": "❇️", "ivas": "🔸"}
        lines = [
            "📈 <b>Country Success Rate (Last 24h)</b>",
            "<i>⚡MK | 🔹MiahSMS | 💠StexSMS | ❇️VoltxSMS | 🔸IVAS</i>\n",
        ]
        for r in rows:
            pct = float(r["rate_pct"])
            dot = "🟢" if pct >= 30.0 else ("🟡" if pct >= 10.0 else "🔴")
            p_ic = prov_icon.get(str(r["provider"]).lower(), "⚡")
            flag, c_disp = format_country_with_flag(r["country"], r["range_code"])
            lines.append(
                f"{dot} {p_ic} {html.escape(c_disp)} (<code>{html.escape(r['range_code'])}</code>) — "
                f"<b>{pct:g}%</b> ({r['otps']}/{r['taken']})"
            )
        await self.send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=self._admin_kb(),
        )

    async def _handle_stats(self, chat_id: int) -> None:
        stats = self.db.get_stats()
        maint = "ON" if self._is_maintenance() else "OFF"
        uptime_str = self._format_uptime(time.monotonic() - self._started_at)
        if getattr(self.db, "sync_pending", False) or getattr(self.db, "_dirty_tables", None):
            sync_str = "⏳ Syncing to Supabase..."
        elif getattr(self.db, "last_sync_at", 0):
            sync_str = "✅ Supabase Saved " + time.strftime("%I:%M:%S %p", time.localtime(self.db.last_sync_at))
        else:
            sync_str = "✅ Supabase Connected"
        await self.send_message(
            chat_id,
            (
                "📊 <b>Bot Stats</b>\n"
                f"• Live Uptime: <code>{uptime_str}</code>\n"
                f"• {sync_str}\n"
                f"• Maintenance: <b>{maint}</b>\n"
                f"• Total Users: <b>{stats['total_users']}</b>\n"
                f"• Total Numbers: <b>{stats['total_numbers']}</b>\n"
                f"• Available: <b>{stats['available_numbers']}</b>\n"
                f"• Currently Assigned: <b>{stats['assigned_numbers']}</b>\n"
                f"• Used (Burned): <b>{stats['used_numbers']}</b>\n"
                f"• Total SMS Received: <b>{stats['total_messages']}</b>\n"
                f"• Total Earnings: <b>৳{stats['earned_bdt']:.2f}</b> (<code>${stats['earned_usd']:.5f}</code>)"
            ),
            reply_markup=self._admin_kb(),
        )

    async def _handle_sync(self, chat_id: int) -> None:
        if not self.mk.is_configured:
            await self.send_message(
                chat_id,
                "⚠️ Set <code>MK_API_KEY</code> in <code>.env</code> first.",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
            return

        try:
            who = await self.mk.whoami()
            acc = await self.mk.access_list(limit=500)
            items = self._extract_items(acc)
            rate_limit = who.get("rate_limit", "-")
            await self.send_message(
                chat_id,
                (
                    "✅ <b>MK Network API Connected</b>\n"
                    f"• Rate Limit: <code>{html.escape(str(rate_limit))}</code>\n"
                    f"• Available Ranges: <b>{len(items)}</b>"
                ),
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
        except MKNetworkError as exc:
            await self.send_message(
                chat_id,
                f"❌ MK API error ({exc.status_code}): <code>{html.escape(exc.message)}</code>",
                reply_markup=admin_panel_keyboard(self._is_maintenance()),
            )
