"""Telegram Bot runner + MK Network OTP polling + health server."""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request

from bot_logic import (
    TelegramBotHandler,
    otp_group_inline_keyboard,
    radar_group_inline_keyboard,
    user_otp_inline_keyboard,
)
from db import BotDatabase
from formatter import (
    _infer_radar_service,
    extract_otp,
    format_otp_group_message,
    format_radar_feed_message,
    format_user_otp_message,
)
from ivas_client import IVASError
from miahsms_client import MiahSMSError
from mk_catalog import country_for_range, format_country_with_flag, get_default_user_rate, get_rate_for_number
from mk_client import MKNetworkError
from stex_client import StexSMSError

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Prevent httpx from logging full Telegram Bot API URLs (which contain the bot token)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("mk-telegram-bot")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_LOG_CHAT_ID = os.getenv("TELEGRAM_LOG_CHAT_ID", "").strip()
TELEGRAM_THREAD_ID = os.getenv("TELEGRAM_THREAD_ID", "").strip()
AUTO_REMOVE_UNUSED_MINUTES = int(os.getenv("AUTO_REMOVE_UNUSED_MINUTES", "60"))
MK_POLL_INTERVAL_SECONDS = float(os.getenv("MK_POLL_INTERVAL_SECONDS", "1.0"))
DB_PATH = os.getenv("DB_PATH", "bot.db").strip()

db = BotDatabase(DB_PATH)


def _provider_rate(range_code: str = "", number: str = "") -> tuple[float, float]:
    """Provider payout: live API-captured rate first, static table fallback."""
    live = db.get_provider_rate(range_code, number)
    if live > 0:
        return live, round(live / 100.0, 5)
    return get_rate_for_number(range_code, number)


async def _auto_cleanup_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Periodically auto-remove unused numbers, auto-hide dead ranges, and weekly-clean logs/cache (>7 days)."""
    while not stop_event.is_set():
        try:
            timer_min = int(float(db.get_setting("number_timer_minutes", "60") or 60))
        except ValueError:
            timer_min = 60
        if timer_min > 0:
            expired = db.release_expired_assignments(timer_min)
            for item in expired:
                if item.get("user_id"):
                    try:
                        await bot.send_message(
                            int(item["user_id"]),
                            f"⏳ Number <code>+{item['number']}</code> expired ({timer_min} min, no code). "
                            "Please Get Number again.",
                        )
                    except Exception:
                        pass
        if AUTO_REMOVE_UNUSED_MINUTES > 0:
            removed = db.cleanup_unused_numbers(AUTO_REMOVE_UNUSED_MINUTES)
            if removed:
                logger.info("Auto-removed %d unused numbers older than %d min", removed, AUTO_REMOVE_UNUSED_MINUTES)
        cleaned = db.cleanup_old_logs(days=7)
        if cleaned:
            logger.info("Weekly auto-clean removed %d old log/cache rows (>7 days)", cleaned)
        if bot._is_dead_guard_enabled():
            try:
                dead_list = await asyncio.to_thread(db.find_dead_ranges, 35, 12)
                if dead_list:
                    hide_codes = [d["hide_code"] for d in dead_list]
                    await asyncio.to_thread(db.set_ranges_hidden, hide_codes, True)
                    if bot.admin_ids:
                        lines = ["🧹 <b>Dead Range Auto-Hidden (0 OTPs / 35+ numbers)</b>\n"]
                        for d in dead_list[:10]:
                            _, c_disp = format_country_with_flag(d["country"], d["range_code"])
                            lines.append(
                                f"• <b>{c_disp}</b> (<code>{d['range_code']}</code>) — 0/{d['taken']} OTP"
                            )
                        lines.append("\n<i>Restore anytime from Admin Panel → Hide / Show.</i>")
                        await bot._notify_admins("\n".join(lines))
            except Exception as exc:
                logger.warning("Dead range guard error: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


async def _mk_status_poll_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Poll POST /check/status every 2s in parallel batches for 1000+ active users."""
    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None
    mk_sem = asyncio.Semaphore(5)
    tg_sem = asyncio.Semaphore(25)

    async def _poll_chunk(chunk: list[int]) -> list[dict[str, Any]]:
        async with mk_sem:
            data = await bot.mk.check_status(chunk)
            return data.get("results") or []

    async def _deliver_otp(req_info: dict[str, Any], item: dict[str, Any], m: dict[str, Any]) -> None:
        sms_id = str(m.get("sms_id") or "")
        if not await asyncio.to_thread(db.mark_sms_id_seen, sms_id):
            return

        full_sms = str(m.get("full_sms") or "")
        otp = str(m.get("otp_code") or "") or extract_otp(full_sms)
        num = str(item.get("full_number") or item.get("number") or req_info["number"]).lstrip("+")
        country = str(item.get("country") or req_info["country"])
        svc = str(req_info["service_name"] or "Service")

        range_code = str(req_info.get("range_code", "") or "")
        rate_bdt, rate_usd = _provider_rate(range_code, num)
        global_pct_raw = db.get_setting("global_rate_pct", "off").strip().lower()
        if global_pct_raw not in ("", "off"):
            try:
                default_user_bdt = round(rate_bdt * float(global_pct_raw) / 100.0, 2)
            except ValueError:
                default_user_bdt = get_default_user_rate(range_code, num)
        else:
            default_user_bdt = get_default_user_rate(range_code, num)
        base_earn = db.get_effective_user_rate(range_code, default_user_bdt, num)
        user_mult = db.get_user_rate_multiplier(int(req_info["user_id"]))
        user_earn = round(base_earn * user_mult, 2)

        payload = {
            "source": svc,
            "number": num,
            "range_name": country,
            "message": full_sms or str(otp or ""),
        }
        # Save first so the circled counter (❶ ❷ ❸…) includes this code.
        code_count = await asyncio.to_thread(
            db.save_message,
            number=num,
            source=svc,
            message=full_sms or f"OTP: {otp or ''}",
            otp=otp,
            received_at=str(m.get("received_at") or ""),
            range_name=country,
            rate_bdt=rate_bdt,
            rate_usd=rate_usd,
            user_id=int(req_info["user_id"]),
            user_earned_bdt=user_earn,
            provider="mk",
        )
        user_text, user_otp = format_user_otp_message(payload, code_count=code_count)
        final_otp = otp or user_otp

        async def _send_user() -> None:
            try:
                await bot.send_message(
                    req_info["user_id"],
                    user_text,
                    reply_markup=user_otp_inline_keyboard(final_otp, added_tk=user_earn),
                )
            except Exception as exc:
                logger.warning("Failed to deliver OTP to user %s: %s", req_info["user_id"], exc)

        async def _send_group() -> None:
            if TELEGRAM_LOG_CHAT_ID and bot._is_mk_console_enabled() and db.get_setting("otp_group_enabled", "on") != "off":
                try:
                    group_text, _ = format_otp_group_message(payload)
                    group_markup = otp_group_inline_keyboard(final_otp, bot.bot_username)
                    await bot.send_message(
                        TELEGRAM_LOG_CHAT_ID,
                        group_text,
                        reply_markup=group_markup,
                        message_thread_id=thread_id,
                    )
                except Exception as exc:
                    logger.warning("Failed to deliver OTP to group %s: %s", TELEGRAM_LOG_CHAT_ID, exc)

        async with tg_sem:
            await asyncio.gather(_send_user(), _send_group())
        user_earn = await bot.apply_lucky_code(int(req_info["user_id"]), user_earn)
        await bot.notify_withdraw_unlocked(int(req_info["user_id"]), user_earn)

    while not stop_event.is_set():
        active_reqs = await asyncio.to_thread(db.get_active_mk_requests)
        if active_reqs:
            mk_reqs = [r for r in active_reqs if (r.get("provider") or "mk") == "mk"]

            if mk_reqs and bot.mk.is_configured:
                req_map = {int(r["request_id"]): r for r in mk_reqs}
                all_ids = list(req_map.keys())
                chunks = [all_ids[i : i + 100] for i in range(0, len(all_ids), 100)]
                try:
                    chunk_results = await asyncio.gather(*(_poll_chunk(c) for c in chunks))
                    results = [item for sub in chunk_results for item in sub]
                    deliver_tasks: list[asyncio.Task[None]] = []

                    for item in results:
                        req_id = int(item.get("request_id", 0))
                        req_info = req_map.get(req_id)
                        if not req_info:
                            continue

                        status = str(item.get("status") or "pending")
                        if status in ("expired", "not_found"):
                            db.update_mk_request_status(req_id, status)
                            card_msg_id = int(req_info.get("card_message_id") or 0)
                            if (
                                status == "expired"
                                and req_info["status"] != "expired"
                                and card_msg_id > 0
                                and not db.card_has_received_otp(req_info["user_id"], card_msg_id)
                            ):
                                card_reqs = db.get_mk_requests_by_card(req_info["user_id"], card_msg_id)
                                all_done = all(r["status"] in ("expired", "not_found") for r in card_reqs) if card_reqs else True
                                if all_done:
                                    nums_for_card = card_reqs or [req_info]
                                    kb_rows: list[list[dict[str, Any]]] = []
                                    for cr in nums_for_card:
                                        num_disp = f"+{cr['number']}"
                                        exp_flag, _ = format_country_with_flag(cr.get("country", ""), cr["number"])
                                        kb_rows.append([
                                            {"text": f"{exp_flag} {num_disp}", "copy_text": {"text": num_disp}, "style": "primary"}
                                        ])
                                    kb_rows.append([
                                        {"text": "SESSION EXPIRED (15 MIN)", "callback_data": "noop", "style": "danger"}
                                    ])
                                    deliver_tasks.append(
                                        asyncio.create_task(
                                            bot.edit_message_text(
                                                req_info["user_id"],
                                                card_msg_id,
                                                "Session Expired (15 min)",
                                                reply_markup={"inline_keyboard": kb_rows},
                                            )
                                        )
                                    )
                            continue

                        if status != req_info["status"]:
                            db.update_mk_request_status(req_id, status)

                        messages = item.get("messages") or []
                        if not messages and (item.get("otp_code") or item.get("full_sms")):
                            messages = [{
                                "sms_id": f"req:{req_id}:{item.get('otp_code') or item.get('full_sms')}",
                                "otp_code": item.get("otp_code") or "",
                                "full_sms": item.get("full_sms") or "",
                                "received_at": item.get("received_at") or "",
                            }]

                        for m in messages:
                            deliver_tasks.append(asyncio.create_task(_deliver_otp(req_info, item, m)))

                    if deliver_tasks:
                        await asyncio.gather(*deliver_tasks, return_exceptions=True)

                except MKNetworkError as exc:
                    if exc.status_code == 429:
                        logger.warning("MK /check/status rate-limited (429); backing off 8s")
                        await asyncio.sleep(8)
                    else:
                        logger.warning("MK /check/status error (%s): %s", exc.status_code, exc.message)
                except Exception as exc:
                    logger.exception("Unexpected MK poll error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(1.0, MK_POLL_INTERVAL_SECONDS))
        except asyncio.TimeoutError:
            pass


async def _mk_monitor_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Monitor MK /access_list every 2 min, sync live catalog, and notify ADMIN_IDS with clean cards."""
    prev_ranges: dict[str, dict[str, Any]] | None = None
    last_api_error: int | None = None

    while not stop_event.is_set():
        if bot._is_mk_console_enabled():
            try:
                acc = await bot.mk.access_list(limit=500)
                items = bot._extract_items(acc)
                if items:
                    db.sync_mk_ranges(items)

                curr_ranges: dict[str, dict[str, Any]] = {}
                for it in items:
                    rng = str(it.get("range") or it.get("range_code") or "").strip()
                    if not rng:
                        continue
                    curr_ranges[rng] = {
                        "country": str(it.get("country") or "Unknown").strip(),
                        "health": str(it.get("health") or it.get("status") or "unknown").strip(),
                        "services": it.get("services") or it.get("platforms") or "All Platforms",
                    }

                if last_api_error is not None and bot.admin_ids:
                    await bot._notify_admins("✅ <b>Prime API is back online!</b>")
                    last_api_error = None

                if prev_ranges is not None and bot.admin_ids:
                    added = [r for r in curr_ranges if r not in prev_ranges]
                    removed = [r for r in prev_ranges if r not in curr_ranges]
                    upgraded = [
                        r for r, info in curr_ranges.items()
                        if r in prev_ranges
                        and "excellent" in info["health"].lower()
                        and "excellent" not in prev_ranges[r]["health"].lower()
                    ]

                    blocks: list[str] = []
                    if added:
                        blocks.append("🆕 <b>NEW RANGE ADDED (Auto-added to User Menu & Hide/Show)</b>")
                        for r in added[:10]:
                            info = curr_ranges[r]
                            _, c_disp = format_country_with_flag(info["country"], r)
                            svcs = info["services"]
                            if isinstance(svcs, list):
                                svcs = ", ".join(str(s) for s in svcs)
                            blocks.append(
                                f"• <b>{c_disp}</b> (<code>{r}</code>)\n"
                                f"  <i>Services: {svcs} | Health: {info['health']}</i>"
                            )

                    if upgraded:
                        blocks.append("\n🔥 <b>NOW EXCELLENT (Real-Time)</b>")
                        for r in upgraded[:10]:
                            info = curr_ranges[r]
                            _, c_disp = format_country_with_flag(info["country"], r)
                            blocks.append(f"• <b>{c_disp}</b> (<code>{r}</code>)")

                    if removed:
                        blocks.append("\n❌ <b>RANGE REMOVED (Auto-removed from User Menu)</b>")
                        for r in removed[:10]:
                            old_info = prev_ranges[r]
                            _, c_disp = format_country_with_flag(old_info["country"], r)
                            blocks.append(f"• <b>{c_disp}</b> (<code>{r}</code>)")

                    if blocks:
                        msg = (
                            "╔══════════════════════╗\n"
                            "  🔔 <b>PRIME NETWORK UPDATE</b>\n"
                            "╚══════════════════════╝\n\n"
                            + "\n".join(blocks)
                        )
                        await bot._notify_admins(msg)

                prev_ranges = curr_ranges

            except MKNetworkError as exc:
                if exc.status_code >= 500:
                    bot._mk_consecutive_failures += 1
                    if bot._mk_consecutive_failures >= 2 and await bot.trigger_mk_failover(f"HTTP {exc.status_code}"):
                        last_api_error = exc.status_code
                        continue
                if exc.status_code in (401, 403, 500, 502, 503, 504) and exc.status_code != last_api_error:
                    last_api_error = exc.status_code
                    if bot.admin_ids:
                        await bot._notify_admins(
                            f"⚠️ <b>Prime API Alert ({exc.status_code})</b>\n"
                            f"<code>{exc.message}</code>"
                        )
            except Exception as exc:
                logger.warning("MK monitor loop error: %s", exc)
        elif db.get_setting("api_failover_active", "0") == "1" and bot._is_failover_enabled():
            # Probe MK periodically while in failover mode; auto-restore when MK recovers
            try:
                probe = await bot.mk.access_list(limit=10)
                if bot._extract_items(probe):
                    db.set_setting("api_mk_number_enabled", "on")
                    db.set_setting("api_failover_active", "0")
                    bot._mk_consecutive_failures = 0
                    last_api_error = None
                    if bot.admin_ids:
                        await bot._notify_admins(
                            "✅ <b>MK Network Back Online!</b>\n"
                            "Auto-switched back from MiahSMS to <b>MK Network</b>."
                        )
            except MKNetworkError:
                pass
            except Exception as exc:
                logger.debug("MK failover probe error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=120)
        except asyncio.TimeoutError:
            pass


def _is_radar_item_fresh(it: dict[str, Any], max_age_seconds: int = 30) -> bool:
    """Return True unless an explicit relative age string shows the item is older than max_age_seconds."""
    import re

    for key in ("ago", "time_ago", "age"):
        val = str(it.get(key) or "").strip().lower()
        if not val:
            continue
        m_sec = re.search(r"(\d+)\s*s", val)
        if m_sec and "min" not in val:
            return int(m_sec.group(1)) <= max_age_seconds
        if any(unit in val for unit in ("m", "min", "h", "hour", "d", "day")):
            return False
    return True


async def _mk_radar_forward_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Forward only fresh (<=5s) MK /radar live OTP feed items to TELEGRAM_LOG_CHAT_ID every 5s."""
    from collections import OrderedDict
    import hashlib
    import time

    seen_radar: OrderedDict[str, None] = OrderedDict()
    recent_demo_codes: OrderedDict[str, None] = OrderedDict()
    last_sent_combo: dict[tuple[str, str], float] = {}
    seeded = False
    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None

    while not stop_event.is_set():
        if bot._is_mk_console_enabled():
            # Group forwarding is optional; Live Radar recording runs whenever MK is ON.
            forward_to_group = bool(TELEGRAM_LOG_CHAT_ID) and db.get_setting("radar_group_enabled", "on") != "off"
            try:
                radar_data = await bot.mk.radar(limit=20, charts=False)
                items = bot._extract_items(radar_data)
                new_items: list[dict[str, Any]] = []

                for it in items:
                    raw_id = str(it.get("id") or it.get("sms_id") or "").strip()
                    if not raw_id:
                        ts_val = it.get("received_at") or it.get("created_at") or it.get("timestamp") or ""
                        sig = f"{it.get('range')}|{it.get('sender') or it.get('service')}|{it.get('message') or it.get('full_sms')}|{ts_val}"
                        raw_id = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]

                    if raw_id in seen_radar:
                        continue
                    seen_radar[raw_id] = None
                    while len(seen_radar) > 1000:
                        seen_radar.popitem(last=False)
                    if seeded and _is_radar_item_fresh(it, max_age_seconds=30):
                        new_items.append(it)

                # Record every fresh MK feed OTP for Live Radar (so e.g. Instagram codes seen in the
                # OTP group also appear in Live Radar and in Auto Smart Routing live activity).
                for it in new_items:
                    try:
                        rng_val = str(it.get("range") or it.get("range_code") or it.get("range_name") or "").strip()
                        sms_val = str(it.get("message") or it.get("full_sms") or it.get("sms") or "")
                        num_val = str(it.get("number") or it.get("masked_number") or "").strip()
                        # Prefer the range code (e.g. 26136XXX); masked numbers like 26136***12 break prefix math
                        rec_num = rng_val if any(ch.isdigit() for ch in rng_val) else num_val
                        if rec_num:
                            db.add_radar_hit(
                                _infer_radar_service(it, sms_val),
                                rec_num,
                                str(it.get("country") or rng_val or "Unknown"),
                                "mk",
                            )
                    except Exception as rec_exc:
                        logger.debug("radar hit record failed: %s", rec_exc)

                if not seeded:
                    seeded = True
                elif forward_to_group:
                    now_mono = time.monotonic()
                    sent_this_tick: set[tuple[str, str]] = set()
                    for it in reversed(new_items):
                        svc = str(it.get("sender") or it.get("source") or it.get("service") or "SMS").strip()
                        rng = str(it.get("range") or it.get("range_code") or "-").strip()
                        combo = (rng.lower(), svc.lower())
                        # Relaxed anti-repeat: max 1 card per (range, service) every 20s
                        if combo in sent_this_tick or (now_mono - last_sent_combo.get(combo, 0.0) < 20.0):
                            continue
                        sent_this_tick.add(combo)
                        last_sent_combo[combo] = now_mono

                        text, demo_otp = format_radar_feed_message(it, recent_codes=recent_demo_codes)
                        markup = otp_group_inline_keyboard(demo_otp or None, bot.bot_username)
                        await bot.send_message(
                            TELEGRAM_LOG_CHAT_ID,
                            text,
                            reply_markup=markup,
                            message_thread_id=thread_id,
                        )
                        await asyncio.sleep(0.3)

            except MKNetworkError as exc:
                if exc.status_code == 429:
                    await asyncio.sleep(15)
            except Exception as exc:
                logger.warning("MK radar forward error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass


async def _daily_midnight_report_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Send daily OTP, payout & profit report to Admins every night at 12:00 AM BDT (UTC+6)."""
    bdt = datetime.timezone(datetime.timedelta(hours=6))
    while not stop_event.is_set():
        try:
            now_bdt = datetime.datetime.now(bdt)
            if now_bdt.hour == 0 and now_bdt.minute < 15:
                yest_date = str((now_bdt - datetime.timedelta(days=1)).date())
                if db.get_setting("last_daily_report_bdt_date", "") != yest_date:
                    day_end = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
                    day_start = day_end - 86400
                    await bot.send_midnight_daily_report(yest_date, day_start, day_end)
                    db.set_setting("last_daily_report_bdt_date", yest_date)
        except Exception as exc:
            logger.warning("Daily midnight report error: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass


async def _ivas_sync_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Sync IVAS assigned numbers & recent messages every 65s (within 10 req/min limit) when enabled."""
    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None
    while not stop_event.is_set():
        if bot._is_ivas_console_enabled():
            try:
                await bot.sync_ivas_numbers()
                res = await bot.ivas.get_messages(per_page=100)
                for m in reversed(res.get("data") or []):
                    num = str(m.get("number") or "").strip().lstrip("+")
                    src = str(m.get("source") or "Service").strip()
                    msg_txt = str(m.get("message") or "").strip()
                    rng_name = str(m.get("range_name") or "Unknown").strip()
                    rec_at = str(m.get("received_at") or "").strip()
                    sms_key = f"ivas:{num}:{src}:{rec_at}:{msg_txt[:40]}"
                    if not await asyncio.to_thread(db.mark_sms_id_seen, sms_key):
                        continue
                    otp = extract_otp(msg_txt)
                    owner_id = await asyncio.to_thread(db.get_number_owner, num)
                    rate_bdt, rate_usd = _provider_rate(rng_name, num)
                    user_earn = 0.0
                    if owner_id is not None:
                        default_user_bdt = get_default_user_rate(rng_name, num)
                        base_earn = db.get_effective_user_rate(rng_name, default_user_bdt, num)
                        user_earn = round(base_earn * db.get_user_rate_multiplier(owner_id), 2)
                    code_count = await asyncio.to_thread(
                        db.save_message,
                        num, src, msg_txt, otp, rec_at, rng_name, rate_bdt, rate_usd, owner_id, user_earn, "ivas",
                    )
                    payload = {"source": src, "number": num, "range_name": rng_name, "message": msg_txt}
                    if owner_id is not None:
                        u_txt, u_otp = format_user_otp_message(payload, code_count=code_count)
                        await bot.send_message(
                            owner_id,
                            u_txt,
                            reply_markup=user_otp_inline_keyboard(otp or u_otp, added_tk=user_earn),
                        )
                    if TELEGRAM_LOG_CHAT_ID and db.get_setting("otp_group_enabled", "on") != "off":
                        g_txt, g_otp = format_otp_group_message(payload)
                        await bot.send_message(
                            TELEGRAM_LOG_CHAT_ID,
                            g_txt,
                            reply_markup=otp_group_inline_keyboard(otp or g_otp, bot.bot_username),
                            message_thread_id=thread_id,
                        )
                    if owner_id is not None:
                        user_earn = await bot.apply_lucky_code(owner_id, user_earn)
                        await bot.notify_withdraw_unlocked(owner_id, user_earn)
            except IVASError as exc:
                logger.warning("IVAS sync error (%s): %s", exc.status_code, exc.message)
            except Exception as exc:
                logger.warning("IVAS sync unexpected error: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=65)
        except asyncio.TimeoutError:
            pass


async def _miahsms_console_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Poll MiahSMS /api/live-console incrementally (0.4s) for instant user OTPs & OTP Group forwarding,
    and refresh /api/liveaccess ranges in the background every 60s."""
    from collections import OrderedDict

    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None
    tg_sem = asyncio.Semaphore(25)
    last_access_sync = 0.0
    since_raw = db.get_setting("miahsms_last_id", "").strip()
    since_id = int(since_raw) if since_raw.isdigit() else None
    seen_local: OrderedDict[str, None] = OrderedDict()

    while not stop_event.is_set():
        if bot._is_miahsms_console_enabled():
            now_m = asyncio.get_running_loop().time()
            if (now_m - last_access_sync) >= 60.0:
                last_access_sync = now_m
                asyncio.create_task(bot.sync_miahsms_ranges())

            try:
                if since_id is None:
                    init_res = await bot.miahsms.live_console(since=0, limit=55)
                    init_max = int((init_res.get("data") or {}).get("max_id") or 0)
                    since_id = init_max
                    asyncio.create_task(asyncio.to_thread(db.set_setting, "miahsms_last_id", str(since_id)))
                else:
                    # Fetch live-console and (when users are waiting) success-otp-info in parallel
                    active_reqs = await asyncio.to_thread(db.get_active_mk_requests)
                    num_to_req: dict[str, dict[str, Any]] = {}
                    for r in active_reqs:
                        if (r.get("provider") or "mk") == "miahsms":
                            num_to_req[str(r["number"]).lstrip("+")] = r

                    if num_to_req:
                        res, succ_res = await asyncio.gather(
                            bot.miahsms.live_console(since=since_id, limit=100),
                            bot.miahsms.success_otp_info(),
                            return_exceptions=True,
                        )
                    else:
                        res = await bot.miahsms.live_console(since=since_id, limit=100)
                        succ_res = None

                    if isinstance(res, BaseException):
                        raise res

                    data = res.get("data") or {}
                    max_id = int(data.get("max_id") or since_id)
                    otps = list(data.get("otps") or [])

                    if isinstance(succ_res, dict):
                        succ_otps = ((succ_res.get("data") or {}).get("otps")) or []
                        for s_it in succ_otps:
                            s_num = str(s_it.get("number") or "").strip().lstrip("+")
                            if s_num in num_to_req:
                                otps.append({
                                    "number": s_num,
                                    "otp": s_it.get("otp") or "",
                                    "platform": s_it.get("platform") or "Service",
                                    "message": s_it.get("sms") or "",
                                    "range": num_to_req[s_num].get("range_code") or "",
                                    "country": num_to_req[s_num].get("country") or "Unknown",
                                })

                    if otps:
                        async def _process_item(item: dict[str, Any]) -> None:
                            if item.get("hidden"):
                                return
                            svc = str(item.get("platform") or "Service").strip()
                            if svc == "***":
                                return
                            num = str(item.get("number") or "").strip().lstrip("+")
                            otp_code = str(item.get("otp") or "").strip()
                            msg_txt = str(item.get("message") or "").strip()
                            if not num or (not otp_code and not msg_txt):
                                return

                            final_otp = otp_code or extract_otp(msg_txt)
                            seen_key = f"ms_otp:{num}:{final_otp or msg_txt[:40]}"
                            if seen_key in seen_local:
                                return
                            seen_local[seen_key] = None
                            while len(seen_local) > 2000:
                                seen_local.popitem(last=False)

                            if not await asyncio.to_thread(db.mark_sms_id_seen, seen_key):
                                return

                            rng_code = str(item.get("range") or "").strip()
                            country = str(item.get("country") or rng_code or "Unknown").strip()
                            payload = {
                                "source": svc,
                                "number": num,
                                "range_name": country,
                                "message": msg_txt or final_otp or "",
                            }

                            req_info = num_to_req.get(num)
                            rate_bdt, rate_usd = _provider_rate(rng_code, num)
                            owner_id: int | None = None
                            user_earn = 0.0
                            if req_info:
                                owner_id = int(req_info["user_id"])
                                global_pct_raw = db.get_setting("global_rate_pct", "off").strip().lower()
                                if global_pct_raw not in ("", "off"):
                                    try:
                                        default_user_bdt = round(rate_bdt * float(global_pct_raw) / 100.0, 2)
                                    except ValueError:
                                        default_user_bdt = get_default_user_rate(rng_code, num)
                                else:
                                    default_user_bdt = get_default_user_rate(rng_code, num)
                                base_earn = db.get_effective_user_rate(rng_code, default_user_bdt, num)
                                user_earn = round(base_earn * db.get_user_rate_multiplier(owner_id), 2)
                                if svc in ("", "Service", "Unknown") and req_info.get("service_name") and req_info.get("service_name") != "Any Service":
                                    payload["source"] = str(req_info["service_name"])

                            # Save first so the circled counter (❶ ❷ ❸…) includes this code.
                            code_count = await asyncio.to_thread(
                                db.save_message,
                                number=num,
                                source=payload["source"],
                                message=msg_txt or f"OTP: {final_otp or ''}",
                                otp=final_otp,
                                received_at=str(item.get("time") or ""),
                                range_name=country,
                                rate_bdt=rate_bdt,
                                rate_usd=rate_usd,
                                user_id=owner_id,
                                user_earned_bdt=user_earn,
                                provider="miahsms",
                            )

                            async def _send_user() -> None:
                                if owner_id is None:
                                    return
                                try:
                                    user_text, u_otp = format_user_otp_message(payload, code_count=code_count)
                                    await bot.send_message(
                                        owner_id,
                                        user_text,
                                        reply_markup=user_otp_inline_keyboard(final_otp or u_otp, added_tk=user_earn),
                                    )
                                    if req_info:
                                        asyncio.create_task(
                                            asyncio.to_thread(db.update_mk_request_status, int(req_info["request_id"]), "success")
                                        )
                                except Exception as exc:
                                    logger.warning("Failed to deliver MiahSMS OTP to user %s: %s", owner_id, exc)

                            async def _send_group() -> None:
                                if TELEGRAM_LOG_CHAT_ID and db.get_setting("otp_group_enabled", "on") != "off":
                                    try:
                                        group_text, g_otp = format_otp_group_message(payload)
                                        await bot.send_message(
                                            TELEGRAM_LOG_CHAT_ID,
                                            group_text,
                                            reply_markup=otp_group_inline_keyboard(final_otp or g_otp, bot.bot_username),
                                            message_thread_id=thread_id,
                                        )
                                    except Exception as exc:
                                        logger.warning("Failed to forward MiahSMS OTP to group: %s", exc)

                            async with tg_sem:
                                await asyncio.gather(_send_user(), _send_group())
                            if owner_id is not None:
                                user_earn = await bot.apply_lucky_code(owner_id, user_earn)
                                await bot.notify_withdraw_unlocked(owner_id, user_earn)

                        await asyncio.gather(*(_process_item(it) for it in otps), return_exceptions=True)

                    if max_id > since_id:
                        since_id = max_id
                        asyncio.create_task(asyncio.to_thread(db.set_setting, "miahsms_last_id", str(since_id)))
            except MiahSMSError as exc:
                logger.warning("MiahSMS console error (%s): %s", exc.status_code, exc.message)
            except Exception as exc:
                logger.exception("Unexpected MiahSMS console error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1.2)
        except asyncio.TimeoutError:
            pass


async def _hot_post_loop(bot: TelegramBotHandler, stop_event: asyncio.Event) -> None:
    """Every 30 minutes, post one combined 'HOT COUNTRIES NOW' card to the OTP Group."""
    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=90)
        return
    except asyncio.TimeoutError:
        pass

    while not stop_event.is_set():
        if TELEGRAM_LOG_CHAT_ID and bot._is_hot_post_enabled():
            try:
                card = await asyncio.to_thread(bot.build_hot_countries_card)
                if card:
                    text, markup = card
                    prev_id = db.get_setting("last_hot_post_msg_id", "").strip()
                    if prev_id.isdigit():
                        await bot.tg_call(
                            "deleteMessage",
                            {"chat_id": TELEGRAM_LOG_CHAT_ID, "message_id": int(prev_id)},
                        )
                    res = await bot.send_message(
                        TELEGRAM_LOG_CHAT_ID,
                        text,
                        reply_markup=markup,
                        message_thread_id=thread_id,
                    )
                    new_id = (res or {}).get("result", {}).get("message_id")
                    if new_id:
                        db.set_setting("last_hot_post_msg_id", str(new_id))
            except Exception as exc:
                logger.warning("Hot post loop error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1800)
        except asyncio.TimeoutError:
            pass


async def _2oo9_console_loop(
    bot: TelegramBotHandler,
    stop_event: asyncio.Event,
    provider_key: str,
    client_getter,
    enabled_getter,
    sync_fn,
) -> None:
    """Poll a 2oo9 provider (StexSMS / VoltxSMS) /success-otp & /console every 4.5s,
    and refresh /liveaccess ranges in the background every 60s."""
    import time as _time

    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None
    tg_sem = asyncio.Semaphore(25)
    last_access_sync = 0.0
    boot_ms = int((_time.time() - 30) * 1000)

    while not stop_event.is_set():
        had_timeout = False
        if enabled_getter():
            api_client = client_getter()
            now_m = asyncio.get_running_loop().time()
            if (now_m - last_access_sync) >= 60.0:
                last_access_sync = now_m
                asyncio.create_task(sync_fn())

            active_reqs_sx = await asyncio.to_thread(db.get_active_mk_requests)
            num_to_req: dict[str, dict[str, Any]] = {}
            for r in active_reqs_sx:
                if (r.get("provider") or "mk") == provider_key:
                    num_to_req[str(r["number"]).lstrip("+")] = r

            if num_to_req:
                succ_res, con_res = await asyncio.gather(
                    api_client.success_otp(),
                    api_client.console(),
                    return_exceptions=True,
                )
            else:
                succ_res = None
                try:
                    con_res = await api_client.console()
                except Exception as exc:
                    con_res = exc
            if isinstance(succ_res, BaseException):
                if isinstance(succ_res, StexSMSError):
                    if succ_res.status_code >= 500:
                        had_timeout = True
                    logger.warning("StexSMS /success-otp error (%s): %s", succ_res.status_code, succ_res.message)
                else:
                    logger.exception("Unexpected StexSMS /success-otp error: %s", succ_res)
            elif isinstance(succ_res, dict):
                otps = (succ_res.get("data") or {}).get("otps") or []
                if otps:

                    async def _deliver_stex_user(item: dict[str, Any]) -> None:
                        num = str(item.get("number") or "").strip().lstrip("+")
                        msg_txt = str(item.get("message") or "").strip()
                        if not num or not msg_txt:
                            return
                        otp_id = str(item.get("otp_id") or f"{num}:{item.get('time') or ''}:{msg_txt[:25]}")
                        if not await asyncio.to_thread(db.mark_sms_id_seen, f"{provider_key}_u:{otp_id}"):
                            return

                        req_info = num_to_req.get(num)
                        if not req_info:
                            return
                        owner_id = int(req_info["user_id"])
                        rng_code = str(req_info.get("range_code") or "")
                        country = str(req_info.get("country") or rng_code or "Unknown")
                        svc_from_msg = _infer_radar_service({}, msg_txt)
                        svc = svc_from_msg if svc_from_msg != "SMS" else str(item.get("sid") or req_info.get("service_name") or "Service")
                        final_otp = extract_otp(msg_txt)
                        rate_bdt, rate_usd = _provider_rate(rng_code, num)
                        global_pct_raw = db.get_setting("global_rate_pct", "off").strip().lower()
                        if global_pct_raw not in ("", "off"):
                            try:
                                default_user_bdt = round(rate_bdt * float(global_pct_raw) / 100.0, 2)
                            except ValueError:
                                default_user_bdt = get_default_user_rate(rng_code, num)
                        else:
                            default_user_bdt = get_default_user_rate(rng_code, num)
                        base_earn = db.get_effective_user_rate(rng_code, default_user_bdt, num)
                        user_earn = round(base_earn * db.get_user_rate_multiplier(owner_id), 2)
                        payload = {"source": svc, "number": num, "range_name": country, "message": msg_txt}

                        # Save first so the circled counter (❶ ❷ ❸…) includes this code.
                        code_count = await asyncio.to_thread(
                            db.save_message,
                            number=num,
                            source=svc,
                            message=msg_txt,
                            otp=final_otp,
                            received_at=str(item.get("time") or ""),
                            range_name=country,
                            rate_bdt=rate_bdt,
                            rate_usd=rate_usd,
                            user_id=owner_id,
                            user_earned_bdt=user_earn,
                            provider=provider_key,
                        )

                        async def _send_u() -> None:
                            try:
                                u_txt, u_otp = format_user_otp_message(payload, code_count=code_count)
                                await bot.send_message(
                                    owner_id,
                                    u_txt,
                                    reply_markup=user_otp_inline_keyboard(final_otp or u_otp, added_tk=user_earn),
                                )
                                db.update_mk_request_status(int(req_info["request_id"]), "success")
                            except Exception as exc:
                                logger.warning("StexSMS user DM failed (%s): %s", owner_id, exc)

                        async def _send_g() -> None:
                            if TELEGRAM_LOG_CHAT_ID and db.get_setting("otp_group_enabled", "on") != "off":
                                try:
                                    g_txt, g_otp = format_otp_group_message(payload)
                                    await bot.send_message(
                                        TELEGRAM_LOG_CHAT_ID,
                                        g_txt,
                                        reply_markup=otp_group_inline_keyboard(final_otp or g_otp, bot.bot_username),
                                        message_thread_id=thread_id,
                                    )
                                except Exception as exc:
                                    logger.warning("StexSMS user group post failed: %s", exc)

                        async with tg_sem:
                            await asyncio.gather(_send_u(), _send_g())
                        user_earn = await bot.apply_lucky_code(owner_id, user_earn)
                        await bot.notify_withdraw_unlocked(owner_id, user_earn)

                    await asyncio.gather(*(_deliver_stex_user(it) for it in otps), return_exceptions=True)

            if isinstance(con_res, BaseException):
                if isinstance(con_res, StexSMSError):
                    if con_res.status_code >= 500:
                        had_timeout = True
                    logger.warning("StexSMS /console error (%s): %s", con_res.status_code, con_res.message)
                else:
                    logger.exception("Unexpected StexSMS /console error: %s", con_res)
            else:
                hits = (con_res.get("data") or {}).get("hits") or []

                async def _deliver_stex_hit(h: dict[str, Any]) -> None:
                    hit_time = int(h.get("time") or 0)
                    if hit_time and hit_time < boot_ms:
                        return
                    rng = str(h.get("range") or "").strip().upper()
                    sid = str(h.get("sid") or "Service").strip()
                    msg_txt = str(h.get("message") or "").strip()
                    if not rng or not msg_txt:
                        return
                    hit_key = f"{provider_key}_c:{rng}:{sid}:{hit_time}:{msg_txt[:25]}"
                    if not await asyncio.to_thread(db.mark_sms_id_seen, hit_key):
                        return

                    clean_digits = "".join(ch for ch in rng if ch.isdigit())
                    c_name = country_for_range(clean_digits or rng)
                    _, c_disp = format_country_with_flag(c_name, clean_digits or rng)
                    otp_val = extract_otp(msg_txt)
                    rate_bdt, rate_usd = _provider_rate(rng, clean_digits or rng)

                    async def _send_hit_group() -> None:
                        if TELEGRAM_LOG_CHAT_ID and db.get_setting("otp_group_enabled", "on") != "off":
                            card_text, card_otp = format_radar_feed_message({
                                "country": c_name,
                                "range": rng,
                                "service": sid,
                                "message": msg_txt,
                            })
                            async with tg_sem:
                                await bot.send_message(
                                    TELEGRAM_LOG_CHAT_ID,
                                    card_text,
                                    reply_markup=otp_group_inline_keyboard(card_otp or otp_val or None, bot.bot_username),
                                    message_thread_id=thread_id,
                                )

                    await asyncio.gather(
                        _send_hit_group(),
                        asyncio.to_thread(
                            db.save_message,
                            rng,
                            sid,
                            msg_txt,
                            otp_val,
                            str(hit_time),
                            c_disp,
                            rate_bdt,
                            rate_usd,
                            None,
                            0.0,
                            provider_key,
                        ),
                    )

                if hits:
                    await asyncio.gather(*(_deliver_stex_hit(h) for h in hits), return_exceptions=True)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=12.0 if (enabled_getter() and had_timeout) else 4.5)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN is not set; Telegram bot will not start.")

    stop_event = asyncio.Event()
    crash_error = ""
    limits = httpx.Limits(max_connections=300, max_keepalive_connections=100)
    async with httpx.AsyncClient(timeout=35.0, limits=limits) as client:
        bot = TelegramBotHandler(db=db, client=client)
        app.state.http_client = client
        app.state.bot = bot

        # If previous run was killed abruptly without clean shutdown, notify admins on startup
        if db.get_setting("bot_running", "0") == "1":
            try:
                await bot.send_full_report(reason="Recovered After Unexpected Stop / Crash")
            except Exception as exc:
                logger.warning("Failed to send recovery report: %s", exc)
        db.set_setting("bot_running", "1")

        def _on_task_done(t: asyncio.Task[Any]) -> None:
            nonlocal crash_error
            if not t.cancelled() and t.exception() is not None:
                crash_error = repr(t.exception())
                logger.error("Background task crashed: %s", crash_error)

        async def _supervise(name: str, fn) -> None:
            while not stop_event.is_set():
                try:
                    await fn()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    err_str = repr(exc)
                    logger.exception("Task %s crashed (%s); auto-restarting in 3s...", name, err_str)
                    try:
                        await bot.send_full_report(
                            reason=f"Auto-Recovered Task ({name})",
                            error_detail=err_str,
                        )
                    except Exception:
                        pass
                    await asyncio.sleep(3)

        polling_task = asyncio.create_task(_supervise("telegram_polling", lambda: bot.run_polling(stop_event)))
        cleanup_task = asyncio.create_task(_supervise("auto_cleanup", lambda: _auto_cleanup_loop(bot, stop_event)))
        mk_poll_task = asyncio.create_task(_supervise("mk_status_poll", lambda: _mk_status_poll_loop(bot, stop_event)))
        mk_monitor_task = asyncio.create_task(_supervise("mk_monitor", lambda: _mk_monitor_loop(bot, stop_event)))
        radar_task = asyncio.create_task(_supervise("mk_radar_forward", lambda: _mk_radar_forward_loop(bot, stop_event)))
        daily_report_task = asyncio.create_task(_supervise("daily_midnight_report", lambda: _daily_midnight_report_loop(bot, stop_event)))
        ivas_task = asyncio.create_task(_supervise("ivas_sync", lambda: _ivas_sync_loop(bot, stop_event)))
        miahsms_task = asyncio.create_task(_supervise("miahsms_console", lambda: _miahsms_console_loop(bot, stop_event)))
        stex_task = asyncio.create_task(
            _supervise(
                "stex_console",
                lambda: _2oo9_console_loop(
                    bot, stop_event, "stex", lambda: bot.stex, bot._is_stex_console_enabled, bot.sync_stex_ranges
                ),
            )
        )
        voltx_task = asyncio.create_task(
            _supervise(
                "voltx_console",
                lambda: _2oo9_console_loop(
                    bot, stop_event, "voltx", lambda: bot.voltx, bot._is_voltx_console_enabled, bot.sync_voltx_ranges
                ),
            )
        )
        hot_post_task = asyncio.create_task(_supervise("hot_post", lambda: _hot_post_loop(bot, stop_event)))
        for task in (polling_task, cleanup_task, mk_poll_task, mk_monitor_task, radar_task, daily_report_task, ivas_task, miahsms_task, stex_task, voltx_task, hot_post_task):
            task.add_done_callback(_on_task_done)

        try:
            yield
        finally:
            stop_event.set()
            for task in (polling_task, cleanup_task, mk_poll_task, mk_monitor_task, radar_task, daily_report_task, ivas_task, miahsms_task, stex_task, voltx_task, hot_post_task):
                task.cancel()
            for task in (polling_task, cleanup_task, mk_poll_task, mk_monitor_task, radar_task, daily_report_task, ivas_task, miahsms_task, stex_task, voltx_task, hot_post_task):
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    crash_error = crash_error or repr(exc)

            reason = "Bot Crashed" if crash_error else "Bot Stopped / Shutdown"
            try:
                await bot.send_full_report(reason=reason, error_detail=crash_error)
            except Exception as exc:
                logger.warning("Failed to send shutdown/crash report: %s", exc)
            db.set_setting("bot_running", "0")


app = FastAPI(title="MK Network Telegram Bot", lifespan=lifespan)


@app.api_route("/", methods=["GET", "HEAD"])
async def root() -> dict[str, Any]:
    return {"ok": True, "service": "MK Network Telegram Bot"}


@app.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict[str, Any]:
    return {"ok": True, **db.get_stats()}


@app.post("/webhook/ivas")
async def ivas_webhook(request: Request) -> dict[str, Any]:
    bot: TelegramBotHandler | None = getattr(app.state, "bot", None)
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not ready")

    raw_body = await request.body()
    ts = request.headers.get("X-IVAS-Timestamp", "")
    sig = request.headers.get("X-IVAS-Signature", "")
    if not bot.ivas.verify_webhook_signature(ts, sig, raw_body):
        raise HTTPException(status_code=401, detail="Invalid signature")

    delivery_id = request.headers.get("X-IVAS-Delivery", "")
    if delivery_id and not await asyncio.to_thread(db.mark_delivery_seen, delivery_id):
        return {"ok": True, "duplicate": True}

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    event = str(body.get("event") or "")
    data = body.get("data") or {}
    thread_id = int(TELEGRAM_THREAD_ID) if TELEGRAM_THREAD_ID.isdigit() else None

    if event == "number.assigned":
        num = str(data.get("number") or "").strip().lstrip("+")
        rng = str(data.get("range_name") or "Unknown").strip()
        if num:
            await asyncio.to_thread(db.bulk_upsert_numbers, [(num, rng)])
    elif event == "number.removed":
        num = str(data.get("number") or "").strip().lstrip("+")
        if num:
            await asyncio.to_thread(db.remove_number, num)
    elif event == "message.received":
        num = str(data.get("number") or "").strip().lstrip("+")
        src = str(data.get("source") or "Service").strip()
        msg_txt = str(data.get("message") or "").strip()
        rng_name = str(data.get("range_name") or "Unknown").strip()
        rec_at = str(data.get("received_at") or "").strip()
        sms_key = f"ivas:{num}:{src}:{rec_at}:{msg_txt[:40]}"
        if await asyncio.to_thread(db.mark_sms_id_seen, sms_key):
            otp = extract_otp(msg_txt)
            owner_id = await asyncio.to_thread(db.get_number_owner, num)
            rate_bdt, rate_usd = _provider_rate(rng_name, num)
            user_earn = 0.0
            if owner_id is not None:
                default_user_bdt = get_default_user_rate(rng_name, num)
                base_earn = db.get_effective_user_rate(rng_name, default_user_bdt, num)
                user_earn = round(base_earn * db.get_user_rate_multiplier(owner_id), 2)
            code_count = await asyncio.to_thread(
                db.save_message,
                num, src, msg_txt, otp, rec_at, rng_name, rate_bdt, rate_usd, owner_id, user_earn, "ivas",
            )
            payload = {"source": src, "number": num, "range_name": rng_name, "message": msg_txt}
            if owner_id is not None:
                u_txt, u_otp = format_user_otp_message(payload, code_count=code_count)
                await bot.send_message(
                    owner_id,
                    u_txt,
                    reply_markup=user_otp_inline_keyboard(otp or u_otp, added_tk=user_earn),
                )
            if TELEGRAM_LOG_CHAT_ID and bot._is_ivas_console_enabled() and db.get_setting("otp_group_enabled", "on") != "off":
                g_txt, g_otp = format_otp_group_message(payload)
                await bot.send_message(
                    TELEGRAM_LOG_CHAT_ID,
                    g_txt,
                    reply_markup=otp_group_inline_keyboard(otp or g_otp, bot.bot_username),
                    message_thread_id=thread_id,
                )
            if owner_id is not None:
                user_earn = await bot.apply_lucky_code(owner_id, user_earn)
                await bot.notify_withdraw_unlocked(owner_id, user_earn)

    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=False,
    )
