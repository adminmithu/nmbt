"""SQLite storage for numbers, no-repeat tracking, live traffic, and users."""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class _HybridRow(dict):
    """Row supporting both dict-key access (row['col']) and positional access (row[0])."""

    def __init__(self, cols: list[str], vals: tuple[Any, ...]) -> None:
        super().__init__(zip(cols, vals))
        self._vals = vals

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return super().__getitem__(key)


def _hybrid_row_factory(cursor: Any) -> Any:
    cols = [d.name for d in (cursor.description or ())]
    def _make(values: tuple[Any, ...]) -> _HybridRow:
        return _HybridRow(cols, values)
    return _make


class _PgConnWrapper:
    """Thin adapter so existing SQLite SQL in BotDatabase works transparently on PostgreSQL."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._conn = pool.getconn()
        self._dirty = False

    def __enter__(self) -> "_PgConnWrapper":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if not getattr(self._conn, "autocommit", False):
                if exc_type is not None:
                    self._conn.rollback()
                elif self._dirty:
                    self._conn.commit()
        finally:
            self._pool.putconn(self._conn)

    @staticmethod
    def _translate_sql(sql: str) -> str:
        s = sql.replace("?", "%s")
        if "INSERT OR IGNORE" in s.upper():
            s = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", s, flags=re.IGNORECASE)
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        s = re.sub(
            r"ROUND\s*\(\s*balance_bdt\s*\+\s*%s\s*,\s*4\s*\)",
            "ROUND((balance_bdt + %s)::numeric, 4)",
            s,
            flags=re.IGNORECASE,
        )
        return s

    @staticmethod
    def _translate_ddl(sql: str) -> str:
        s = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
        s = re.sub(r"\bINTEGER\b", "BIGINT", s)
        s = re.sub(r"\bREAL\b", "DOUBLE PRECISION", s)
        return s

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        if not sql.lstrip()[:6].upper().startswith("SELECT"):
            self._dirty = True
        return self._conn.execute(self._translate_sql(sql), params)

    def executemany(self, sql: str, seq_of_params: list[tuple[Any, ...]]) -> Any:
        self._dirty = True
        with self._conn.cursor() as cur:
            cur.executemany(self._translate_sql(sql), seq_of_params)
            return cur

    def executescript(self, sql: str) -> None:
        self._dirty = True
        ddl = self._translate_ddl(sql)
        for stmt in ddl.split(";"):
            stmt_clean = stmt.strip()
            if stmt_clean:
                self._conn.execute(stmt_clean)


# Chhoto boro SHOB table Supabase e save hobe (Prime er order)
_SYNC_TABLES = [
    "numbers", "users", "settings", "user_number_history", "deliveries",
    "mk_requests", "seen_sms_ids", "hidden_ranges", "hidden_services",
    "enabled_services", "enabled_ranges", "enabled_service_ranges", "user_logs", "dynamic_ranges",
    "custom_user_rates", "withdraw_requests", "messages", "radar_hits",
]
# Boro history table: full na pathiye shudhu notun row pathai, tai sync atke na
_APPEND_TABLES = {"messages", "radar_hits", "user_logs"}  # seen_sms_ids e id column nai, full jabe


class _LocalConn:
    """Local SQLite connection that marks changed tables for Supabase sync."""

    def __init__(self, conn: Any, owner: Any) -> None:
        self._conn = conn
        self._owner = owner

    def __enter__(self) -> "_LocalConn":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()

    def _mark(self, sql: str) -> None:
        m = re.search(r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM)\s+(\w+)", sql, re.IGNORECASE)
        if m and m.group(1) in _SYNC_TABLES:
            self._owner._dirty_tables.add(m.group(1))

    def execute(self, sql: str, params: Any = ()) -> Any:
        self._mark(sql)
        return self._conn.execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> Any:
        self._mark(sql)
        return self._conn.executemany(sql, seq)

    def executescript(self, sql: str) -> Any:
        return self._conn.executescript(sql)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


class BotDatabase:
    """Thread-safe SQLite / PostgreSQL wrapper for number pool, OTP routing, and live traffic."""

    def __init__(self, db_path: str = "bot.db", database_url: str | None = None) -> None:
        self.db_path = db_path
        self.database_url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip()
        self._is_pg = bool(self.database_url)
        self._pg_pool: Any = None
        if self._is_pg:
            from psycopg_pool import ConnectionPool

            self._pg_pool = ConnectionPool(
                self.database_url,
                min_size=1,
                max_size=5,
                kwargs={"row_factory": _hybrid_row_factory, "autocommit": True, "prepare_threshold": None},
            )
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._user_seen_cache: dict[int, tuple[float, str, str | None]] = {}
        self._banned_cache: dict[int, tuple[float, bool]] = {}
        self._limit_cache: dict[int, tuple[float, int]] = {}
        self._settings_cache: dict[str, tuple[float, str]] = {}
        self._hidden_ranges_cache: tuple[float, set[str]] | None = None
        self._hidden_services_cache: tuple[float, set[str]] | None = None
        self._dynamic_ranges_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._custom_rates_cache: tuple[float, dict[str, float]] | None = None
        self._enabled_services_cache: tuple[float, set[str]] | None = None
        self._enabled_ranges_cache: tuple[float, set[str]] | None = None
        self._balance_cache: dict[int, tuple[float, float]] = {}
        self._dirty_tables: set[str] = set()
        self.last_sync_at: int = 0
        self.sync_pending: bool = False
        self.sync_error: str = ''
        self._pg_ensured: bool = False
        self._init_schema()
        self._restore_from_supabase()
        # Speed: shob setting/ON-OFF list start ei memory te load, click e DB trip lagbe na
        try:
            with self._connect() as conn:
                _now = time.monotonic()
                for _row in conn.execute("SELECT key, value FROM settings").fetchall():
                    self._settings_cache[str(_row["key"])] = (_now, str(_row["value"]))
            self.get_enabled_services()
            self.get_enabled_ranges()
            self.get_hidden_services()
            self.get_hidden_ranges()
            self.get_dynamic_ranges()
        except Exception:
            pass
        if self._is_pg:
            threading.Thread(target=self._sync_loop, daemon=True).start()

    def _pg_connect(self) -> Any:
        return _PgConnWrapper(self._pg_pool)

    def _restore_from_supabase(self) -> None:
        """Start ei Supabase theke shob data namiye local e boshao.
        Local e purono bot.db thakleo Supabase tai asol, tai always overwrite."""
        if not self._is_pg:
            return
        try:
            with self._pg_connect() as pg:
                self._ensure_pg_tables(pg)
                for table in _SYNC_TABLES:
                    try:
                        rows = pg.execute(f"SELECT * FROM {table}").fetchall()
                    except Exception as exc:
                        print(f"[sync] restore {table} failed: {exc}", flush=True)
                        continue
                    if not rows:
                        continue
                    cols = list(rows[0].keys())
                    # Local e j column nai, sheta bad diye baki nao
                    with self._connect() as conn:
                        local_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                    cols = [c for c in cols if c in local_cols]
                    if not cols:
                        continue
                    ph = ",".join("?" * len(cols))
                    try:
                        with self._connect() as conn:
                            conn.executemany(
                                f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({ph})",
                                [tuple(r[c] for c in cols) for r in rows],
                            )
                    except Exception as exc:
                        print(f"[sync] restore {table} failed: {exc}", flush=True)
            self._dirty_tables.clear()
            self._settings_cache.clear()
            self._enabled_services_cache = None
            self._enabled_ranges_cache = None
            print("[sync] Supabase theke restore complete", flush=True)
        except Exception as exc:
            print(f"[sync] restore failed: {exc}", flush=True)

    def _ensure_pg_tables(self, pg: Any) -> None:
        if self._pg_ensured:
            return
        self._pg_ensured = True
        pg.execute(
            "CREATE TABLE IF NOT EXISTS enabled_service_ranges "
            "(service_name TEXT NOT NULL, range_code TEXT NOT NULL, "
            "PRIMARY KEY (service_name, range_code))"
        )
        # Local e notun column thakle Supabase eo baniye nao, naile sync atke jay
        for table in _SYNC_TABLES:
            try:
                with self._connect() as conn:
                    local_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                pg_cols = {
                    r["column_name"]
                    for r in pg.execute(
                        "SELECT column_name FROM information_schema.columns WHERE table_name=?",
                        (table,),
                    ).fetchall()
                }
                for col in local_cols:
                    if col not in pg_cols:
                        pg.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} TEXT")
            except Exception as exc:
                print(f"[sync] column check {table}: {exc}", flush=True)

    def _push_to_supabase(self) -> None:
        if not self._is_pg or not self._dirty_tables:
            return
        tables = list(self._dirty_tables)
        self._dirty_tables.clear()
        self.sync_pending = True
        failed: list[str] = []
        try:
            with self._pg_connect() as pg:
                self._ensure_pg_tables(pg)
                for table in tables:
                    try:
                        if table in _APPEND_TABLES:
                            try:
                                mx = pg.execute(f"SELECT COALESCE(MAX(id),0) AS m FROM {table}").fetchone()["m"]
                            except Exception:
                                mx = 0
                            with self._connect() as conn:
                                rows = conn.execute(f"SELECT * FROM {table} WHERE id > ?", (int(mx or 0),)).fetchall()
                        else:
                            with self._connect() as conn:
                                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                            pg.execute(f"DELETE FROM {table}")
                        if rows:
                            cols = list(rows[0].keys())
                            ph = ",".join("?" * len(cols))
                            pg.executemany(
                                f"INSERT INTO {table} ({','.join(cols)}) VALUES ({ph})",
                                [tuple(r[c] for c in cols) for r in rows],
                            )
                    except Exception as exc:
                        print(f"[sync] {table} failed: {exc}", flush=True)
                        self.sync_error = f"{table}: {exc}"[:180]
                        failed.append(table)
        except Exception as exc:
            print(f"[sync] connect failed: {exc}", flush=True)
            self.sync_error = f"connect: {exc}"[:180]
            failed = tables
        if failed:
            self._dirty_tables.update(failed)
            self.sync_pending = True
        else:
            self.last_sync_at = int(time.time())
            self.sync_pending = False
            self.sync_error = ''

    def _sync_loop(self) -> None:
        while True:
            time.sleep(5)
            self._push_to_supabase()

    def _connect(self) -> Any:
        # Speed: bot shobshomoy local SQLite e chole (instant click),
        # Supabase background e sync hoy, restart e sekhan theke restore hoy.
        conn = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return _LocalConn(conn, self)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS numbers (
                    number TEXT PRIMARY KEY,
                    range_name TEXT NOT NULL DEFAULT 'Unknown',
                    status TEXT NOT NULL DEFAULT 'available',
                    assigned_to INTEGER,
                    assigned_at INTEGER,
                    has_received_sms INTEGER NOT NULL DEFAULT 0,
                    added_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    full_name TEXT,
                    username TEXT,
                    first_seen INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL,
                    is_banned INTEGER NOT NULL DEFAULT 0,
                    number_limit INTEGER NOT NULL DEFAULT 1,
                    balance_bdt REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_number_history (
                    user_id INTEGER NOT NULL,
                    number TEXT NOT NULL,
                    PRIMARY KEY (user_id, number)
                );

                CREATE TABLE IF NOT EXISTS deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    received_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mk_requests (
                    request_id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    number TEXT NOT NULL,
                    country TEXT NOT NULL DEFAULT 'Unknown',
                    range_code TEXT NOT NULL DEFAULT '',
                    service_name TEXT NOT NULL DEFAULT 'Any Service',
                    status TEXT NOT NULL DEFAULT 'pending',
                    expires_at TEXT,
                    card_message_id INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT 'mk',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS seen_sms_ids (
                    sms_id TEXT PRIMARY KEY,
                    seen_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hidden_ranges (
                    range_code TEXT PRIMARY KEY
                );

                CREATE TABLE IF NOT EXISTS hidden_services (
                    service_name TEXT PRIMARY KEY
                );

                -- Default-hide visibility: a service/country is shown to users
                -- only after the admin turns it ON (row present here).
                CREATE TABLE IF NOT EXISTS enabled_services (
                    service_name TEXT PRIMARY KEY
                );

                CREATE TABLE IF NOT EXISTS enabled_ranges (
                    range_code TEXT PRIMARY KEY
                );

                -- Per-service country ON/OFF: Facebook er country shudhu Facebook ei
                CREATE TABLE IF NOT EXISTS enabled_service_ranges (
                    service_name TEXT NOT NULL,
                    range_code TEXT NOT NULL,
                    PRIMARY KEY (service_name, range_code)
                );

                CREATE TABLE IF NOT EXISTS user_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    full_name TEXT,
                    username TEXT,
                    action TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dynamic_ranges (
                    range_code TEXT PRIMARY KEY,
                    country TEXT NOT NULL,
                    services TEXT NOT NULL DEFAULT 'All Platforms',
                    health TEXT NOT NULL DEFAULT 'unknown',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL,
                    provider_rate REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS custom_user_rates (
                    range_code TEXT PRIMARY KEY,
                    rate_bdt REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS withdraw_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    full_name TEXT,
                    username TEXT,
                    method TEXT NOT NULL,
                    amount_bdt REAL NOT NULL,
                    account TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    resolved_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_user_logs_id
                    ON user_logs (id DESC);

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    number TEXT NOT NULL,
                    range_name TEXT NOT NULL DEFAULT 'Unknown',
                    source TEXT,
                    message TEXT,
                    otp TEXT,
                    received_at TEXT,
                    rate_bdt REAL NOT NULL DEFAULT 0,
                    rate_usd REAL NOT NULL DEFAULT 0,
                    user_id INTEGER,
                    user_earned_bdt REAL NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_numbers_status_range
                    ON numbers (status, range_name);
                CREATE INDEX IF NOT EXISTS idx_numbers_assigned
                    ON numbers (assigned_to, status);
                CREATE INDEX IF NOT EXISTS idx_messages_number
                    ON messages (number, id DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_source_range
                    ON messages (source, range_name, created_at DESC);

                CREATE TABLE IF NOT EXISTS radar_hits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL DEFAULT 'Unknown',
                    number TEXT NOT NULL DEFAULT '',
                    range_name TEXT NOT NULL DEFAULT 'Unknown',
                    provider TEXT NOT NULL DEFAULT 'mk',
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_radar_hits_created
                    ON radar_hits (created_at);
                """
            )
            self._migrate_columns(conn)
            for _idx in (
                "CREATE INDEX IF NOT EXISTS idx_messages_user_created ON messages(user_id, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_mk_requests_user ON mk_requests(user_id)",
            ):
                try:
                    conn.execute(_idx)
                except Exception:
                    pass

    def _migrate_columns(self, conn: Any) -> None:
        """Auto-add any missing columns to existing tables without losing data."""
        migrations = {
            "users": {
                "is_banned": "INTEGER NOT NULL DEFAULT 0",
                "number_limit": "INTEGER NOT NULL DEFAULT 1",
                "balance_bdt": "REAL NOT NULL DEFAULT 0",
                "rate_multiplier": "REAL NOT NULL DEFAULT 1.0",
                "withdraw_pin_hash": "TEXT NOT NULL DEFAULT ''",
                "pin_attempts": "INTEGER NOT NULL DEFAULT 0",
                "pin_locked_until": "INTEGER NOT NULL DEFAULT 0",
            },
            "numbers": {
                "status": "TEXT NOT NULL DEFAULT 'available'",
                "has_received_sms": "INTEGER NOT NULL DEFAULT 0",
                "added_at": "INTEGER NOT NULL DEFAULT 0",
            },
            "messages": {
                "range_name": "TEXT NOT NULL DEFAULT 'Unknown'",
                "provider": "TEXT NOT NULL DEFAULT ''",
                "rate_bdt": "REAL NOT NULL DEFAULT 0",
                "rate_usd": "REAL NOT NULL DEFAULT 0",
                "user_id": "INTEGER",
                "user_earned_bdt": "REAL NOT NULL DEFAULT 0",
            },
            "dynamic_ranges": {
                "provider_rate": "REAL NOT NULL DEFAULT 0",
            },
            "mk_requests": {
                "card_message_id": "INTEGER NOT NULL DEFAULT 0",
                "provider": "TEXT NOT NULL DEFAULT 'mk'",
            },
        }
        for table, cols in migrations.items():
            # Bot local SQLite e chole, Supabase shudhu sync — tai local check
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col_name, col_def in cols.items():
                if col_name not in existing:
                    ddl_def = col_def
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {ddl_def}")

        # Purono global ON country gula ekbar prottek ON service e copy
        try:
            _seeded = conn.execute("SELECT value FROM settings WHERE key='svc_ranges_seeded'").fetchone()
            if not _seeded:
                conn.execute(
                    "INSERT OR IGNORE INTO enabled_service_ranges (service_name, range_code) "
                    "SELECT s.service_name, r.range_code FROM enabled_services s CROSS JOIN enabled_ranges r"
                )
                conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('svc_ranges_seeded','done')")
        except Exception:
            pass

        # Seed initial starting balance (৳24.20 / $0.2420) once if not yet set
        init_bdt = os.getenv("INITIAL_EARNED_BDT", "24.20").strip()
        init_usd = os.getenv("INITIAL_EARNED_USD", "0.2420").strip()
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('total_earned_bdt', ?)",
            (init_bdt,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('total_earned_usd', ?)",
            (init_usd,),
        )

    def upsert_user(self, user_id: int, full_name: str, username: str | None) -> bool:
        """Insert or update user; return True if this is a brand-new user."""
        now_m = time.monotonic()
        cached = self._user_seen_cache.get(user_id)
        if cached and (now_m - cached[0]) < 600.0 and cached[1] == full_name and cached[2] == username:
            return False

        now = int(time.time())
        with self._connect() as conn:
            existing = conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
            conn.execute(
                """
                INSERT INTO users (user_id, full_name, username, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    full_name = excluded.full_name,
                    username = excluded.username,
                    last_seen = excluded.last_seen
                """,
                (user_id, full_name, username, now, now),
            )
            self._user_seen_cache[user_id] = (now_m, full_name, username)
            return existing is None

    def list_users(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, full_name, username, first_seen, last_seen, is_banned, number_limit
                FROM users
                ORDER BY last_seen DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_all_users_basic(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, full_name, username, is_banned
                FROM users
                ORDER BY last_seen DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_user_number_limit(self, user_id: int) -> int:
        now_m = time.monotonic()
        cached = self._limit_cache.get(user_id)
        if cached is not None and (now_m - cached[0]) < 60.0:
            return cached[1]
        with self._connect() as conn:
            row = conn.execute("SELECT number_limit FROM users WHERE user_id = ?", (user_id,)).fetchone()
        val = 1 if (not row or row["number_limit"] is None) else max(1, min(15, int(row["number_limit"])))
        self._limit_cache[user_id] = (now_m, val)
        return val

    def set_user_number_limit(self, user_id: int, limit: int) -> bool:
        clamped = max(1, min(15, int(limit)))
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET number_limit = ? WHERE user_id = ?",
                (clamped, user_id),
            )
            if cur.rowcount > 0:
                self._limit_cache[user_id] = (time.monotonic(), clamped)
            return cur.rowcount > 0

    def is_user_banned(self, user_id: int) -> bool:
        now_m = time.monotonic()
        cached = self._banned_cache.get(user_id)
        if cached is not None and (now_m - cached[0]) < 30.0:
            return cached[1]
        with self._connect() as conn:
            row = conn.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,)).fetchone()
        val = bool(row and row["is_banned"])
        self._banned_cache[user_id] = (now_m, val)
        return val

    def set_user_banned(self, user_id: int, banned: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET is_banned = ? WHERE user_id = ?",
                (1 if banned else 0, user_id),
            )
            if cur.rowcount > 0:
                self._banned_cache[user_id] = (time.monotonic(), banned)
            return cur.rowcount > 0

    def get_setting(self, key: str, default: str = "") -> str:
        now_m = time.monotonic()
        cached = self._settings_cache.get(key)
        if cached is not None and (now_m - cached[0]) < 600.0:
            return cached[1]
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        val = str(row["value"]) if row else default
        self._settings_cache[key] = (now_m, val)
        return val

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
        self._settings_cache[key] = (time.monotonic(), value)

    def get_all_user_ids(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT user_id FROM users WHERE is_banned = 0").fetchall()
        return [int(r["user_id"]) for r in rows]

    def upsert_number(self, number: str, range_name: str = "Unknown") -> None:
        clean_num = number.strip().lstrip("+")
        if not clean_num:
            return
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO numbers (number, range_name, status, added_at)
                VALUES (?, ?, 'available', ?)
                ON CONFLICT(number) DO UPDATE SET
                    range_name = CASE
                        WHEN excluded.range_name != 'Unknown' THEN excluded.range_name
                        ELSE numbers.range_name
                    END,
                    status = CASE
                        WHEN numbers.status = 'removed' THEN 'available'
                        ELSE numbers.status
                    END,
                    added_at = CASE
                        WHEN numbers.status = 'removed' THEN excluded.added_at
                        ELSE numbers.added_at
                    END
                """,
                (clean_num, range_name or "Unknown", now),
            )

    def bulk_upsert_numbers(self, items: list[tuple[str, str]]) -> int:
        added = 0
        now = int(time.time())
        with self._connect() as conn:
            for number, range_name in items:
                clean_num = number.strip().lstrip("+")
                if not clean_num:
                    continue
                conn.execute(
                    """
                    INSERT INTO numbers (number, range_name, status, added_at)
                    VALUES (?, ?, 'available', ?)
                    ON CONFLICT(number) DO UPDATE SET
                        range_name = CASE
                            WHEN excluded.range_name != 'Unknown' THEN excluded.range_name
                            ELSE numbers.range_name
                        END,
                        status = CASE
                            WHEN numbers.status = 'removed' THEN 'available'
                            ELSE numbers.status
                        END,
                        added_at = CASE
                            WHEN numbers.status = 'removed' THEN excluded.added_at
                            ELSE numbers.added_at
                        END
                    """,
                    (clean_num, range_name or "Unknown", now),
                )
                added += 1
        return added

    def deactivate_number(self, number: str) -> None:
        clean_num = number.strip().lstrip("+")
        with self._connect() as conn:
            conn.execute(
                "UPDATE numbers SET status = 'removed', assigned_to = NULL, assigned_at = NULL WHERE number = ?",
                (clean_num,),
            )

    def list_available_ranges(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT range_name, COUNT(*) AS available_count
                FROM numbers
                WHERE status = 'available'
                GROUP BY range_name
                ORDER BY available_count DESC, range_name ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_user_number(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT number, range_name, assigned_at, has_received_sms
                FROM numbers
                WHERE assigned_to = ? AND status = 'assigned'
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def _release_current_for_user(self, conn: sqlite3.Connection, user_id: int) -> str | None:
        row = conn.execute(
            """
            SELECT number, has_received_sms
            FROM numbers
            WHERE assigned_to = ? AND status = 'assigned'
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return None

        # If an SMS was received on this number, mark it permanently 'used' so it NEVER repeats.
        next_status = "used" if row["has_received_sms"] else "available"
        conn.execute(
            "UPDATE numbers SET status = ?, assigned_to = NULL, assigned_at = NULL WHERE number = ?",
            (next_status, row["number"]),
        )
        return str(row["number"])

    def release_user_number(self, user_id: int) -> str | None:
        with self._connect() as conn:
            return self._release_current_for_user(conn, user_id)

    def assign_number_to_user(
        self,
        user_id: int,
        range_name: str | None = None,
        service_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Release user's previous number (marking it 'used' if it got SMS) and assign a fresh one."""
        now = int(time.time())
        with self._connect() as conn:
            self._release_current_for_user(conn, user_id)

            row = None
            if range_name:
                row = conn.execute(
                    """
                    SELECT n.number, n.range_name
                    FROM numbers n
                    WHERE n.status = 'available'
                      AND LOWER(n.range_name) = LOWER(?)
                      AND NOT EXISTS (
                          SELECT 1 FROM user_number_history h
                          WHERE h.user_id = ? AND h.number = n.number
                      )
                    ORDER BY RANDOM()
                    LIMIT 1
                    """,
                    (range_name, user_id),
                ).fetchone()
            elif service_name and service_name != "Any Service":
                # Prefer ranges that have the most Live Traffic in the last 30 min for this service
                cutoff_30m = now - 1800
                row = conn.execute(
                    """
                    SELECT n.number, n.range_name
                    FROM numbers n
                    LEFT JOIN (
                        SELECT range_name, COUNT(*) AS hits
                        FROM messages
                        WHERE LOWER(source) LIKE ? AND created_at >= ?
                        GROUP BY range_name
                    ) t ON t.range_name = n.range_name
                    WHERE n.status = 'available'
                      AND NOT EXISTS (
                          SELECT 1 FROM user_number_history h
                          WHERE h.user_id = ? AND h.number = n.number
                      )
                    ORDER BY COALESCE(t.hits, 0) DESC, RANDOM()
                    LIMIT 1
                    """,
                    (f"%{service_name.lower()}%", cutoff_30m, user_id),
                ).fetchone()

            if row is None and not range_name:
                row = conn.execute(
                    """
                    SELECT n.number, n.range_name
                    FROM numbers n
                    WHERE n.status = 'available'
                      AND NOT EXISTS (
                          SELECT 1 FROM user_number_history h
                          WHERE h.user_id = ? AND h.number = n.number
                      )
                    ORDER BY RANDOM()
                    LIMIT 1
                    """,
                    (user_id,),
                ).fetchone()

            if not row:
                return None

            conn.execute(
                """
                UPDATE numbers
                SET status = 'assigned', assigned_to = ?, assigned_at = ?
                WHERE number = ?
                """,
                (user_id, now, row["number"]),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_number_history (user_id, number) VALUES (?, ?)",
                (user_id, row["number"]),
            )
            return {"number": row["number"], "range_name": row["range_name"], "assigned_at": now}

    def get_number_owner(self, number: str) -> int | None:
        clean_num = number.strip().lstrip("+")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT assigned_to FROM numbers WHERE number = ? AND status = 'assigned'",
                (clean_num,),
            ).fetchone()
        if not row or row["assigned_to"] is None:
            return None
        return int(row["assigned_to"])

    def mark_delivery_seen(self, delivery_id: str) -> bool:
        """Return True if delivery_id is new, False if already seen."""
        if not delivery_id:
            return True
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO deliveries (delivery_id, received_at) VALUES (?, ?)",
                (delivery_id, now),
            )
            return cur.rowcount > 0

    def save_message(
        self,
        number: str,
        source: str,
        message: str,
        otp: str | None,
        received_at: str,
        range_name: str = "Unknown",
        rate_bdt: float = 0.0,
        rate_usd: float = 0.0,
        user_id: int | None = None,
        user_earned_bdt: float = 0.0,
        provider: str = "",
    ) -> int:
        """Save an incoming SMS and return this user's code count on the number.

        The count is 1 for the first code the user receives on this number,
        2 for the second, and so on. It only counts codes since the number
        was assigned to this user, so if the same number is assigned again
        later the counter starts again from 1.
        """
        clean_num = number.strip().lstrip("+")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (number, range_name, source, message, otp, received_at, rate_bdt, rate_usd, user_id, user_earned_bdt, provider, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_num, range_name or "Unknown", source or "Unknown", message, otp, received_at, rate_bdt, rate_usd, user_id, user_earned_bdt, provider or "", int(time.time())),
            )
            conn.execute(
                "UPDATE numbers SET has_received_sms = 1 WHERE number = ?",
                (clean_num,),
            )
            if user_id is not None and user_earned_bdt > 0:
                conn.execute(
                    "UPDATE users SET balance_bdt = ROUND(balance_bdt + ?, 4) WHERE user_id = ?",
                    (user_earned_bdt, user_id),
                )
            # Persist cumulative MK earnings in settings so restart/crash/cleanup never alters them
            if rate_bdt > 0 or rate_usd > 0:
                row_b = conn.execute("SELECT value FROM settings WHERE key = 'total_earned_bdt'").fetchone()
                row_u = conn.execute("SELECT value FROM settings WHERE key = 'total_earned_usd'").fetchone()
                cur_b = float(row_b["value"]) if row_b else 0.0
                cur_u = float(row_u["value"]) if row_u else 0.0
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('total_earned_bdt', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"{cur_b + rate_bdt:.6f}",),
                )
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('total_earned_usd', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"{cur_u + rate_usd:.6f}",),
                )
            # Code count for this user on this number, since it was assigned
            # to them (falls back to all of the user's codes on the number
            # when there is no current assignment row).
            if user_id is None:
                return 0
            assigned_at = 0
            row_a = conn.execute(
                "SELECT assigned_at FROM numbers WHERE number = ? AND assigned_to = ?",
                (clean_num, user_id),
            ).fetchone()
            if row_a and row_a["assigned_at"]:
                assigned_at = int(row_a["assigned_at"])
            row_c = conn.execute(
                """
                SELECT COUNT(*) AS c FROM messages
                WHERE number = ? AND user_id = ? AND created_at >= ?
                """,
                (clean_num, user_id, assigned_at),
            ).fetchone()
            return int(row_c["c"]) if row_c else 1

    def save_synced_message(
        self,
        external_id: str,
        number: str,
        source: str,
        message: str,
        otp: str | None,
        received_at: str,
        range_name: str = "Unknown",
    ) -> bool:
        """Save a message pulled from IVAS GET /messages, deduplicating by external_id."""
        clean_num = number.strip().lstrip("+")
        dedup_key = f"api:{external_id}" if external_id else (
            "api:" + hashlib.sha256(f"{clean_num}|{source}|{received_at}|{message}".encode("utf-8")).hexdigest()
        )

        created_ts = int(time.time())
        if received_at:
            try:
                dt = datetime.datetime.fromisoformat(received_at.replace("Z", "+00:00"))
                created_ts = int(dt.timestamp())
            except ValueError:
                pass

        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO deliveries (delivery_id, received_at) VALUES (?, ?)",
                (dedup_key, created_ts),
            )
            if cur.rowcount == 0:
                return False

            conn.execute(
                """
                INSERT INTO messages (number, range_name, source, message, otp, received_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_num, range_name or "Unknown", source or "Unknown", message, otp, received_at, created_ts),
            )
            return True

    def get_messages_for_number(self, number: str, limit: int = 5) -> list[dict[str, Any]]:
        clean_num = number.strip().lstrip("+")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT source, message, otp, received_at
                FROM messages
                WHERE number = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (clean_num, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_live_traffic(self, minutes: int = 30, service_filter: str | None = None) -> dict[str, Any]:
        """Return all services and top countries/ranges per service from recent SMS."""
        cutoff = int(time.time()) - (minutes * 60)
        with self._connect() as conn:
            if service_filter:
                rows = conn.execute(
                    """
                    SELECT m.source, m.range_name, COUNT(*) AS sms_count,
                           COALESCE(a.avail, 0) AS available_numbers
                    FROM messages m
                    LEFT JOIN (
                        SELECT range_name, COUNT(*) AS avail
                        FROM numbers
                        WHERE status = 'available'
                        GROUP BY range_name
                    ) a ON a.range_name = m.range_name
                    WHERE m.created_at >= ? AND LOWER(m.source) LIKE ?
                    GROUP BY m.source, m.range_name
                    ORDER BY sms_count DESC
                    LIMIT 20
                    """,
                    (cutoff, f"%{service_filter.lower()}%"),
                ).fetchall()
                return {"rows": [dict(r) for r in rows]}

            top_services = conn.execute(
                """
                SELECT source, COUNT(*) AS sms_count
                FROM messages
                WHERE created_at >= ?
                GROUP BY source
                ORDER BY sms_count DESC
                LIMIT 50
                """,
                (cutoff,),
            ).fetchall()

            by_service: list[dict[str, Any]] = []
            for svc in top_services:
                src = svc["source"]
                top_ranges = conn.execute(
                    """
                    SELECT m.range_name, COUNT(*) AS sms_count,
                           COALESCE(a.avail, 0) AS available_numbers
                    FROM messages m
                    LEFT JOIN (
                        SELECT range_name, COUNT(*) AS avail
                        FROM numbers
                        WHERE status = 'available'
                        GROUP BY range_name
                    ) a ON a.range_name = m.range_name
                    WHERE m.created_at >= ? AND m.source = ?
                    GROUP BY m.range_name
                    ORDER BY sms_count DESC
                    LIMIT 3
                    """,
                    (cutoff, src),
                ).fetchall()
                by_service.append(
                    {
                        "source": src,
                        "sms_count": int(svc["sms_count"]),
                        "top_ranges": [dict(r) for r in top_ranges],
                    }
                )
            return {"services": by_service}

    def add_radar_hit(self, source: str, number: str, range_name: str, provider: str = "mk") -> None:
        """Record one live panel feed OTP (e.g. MK /radar item forwarded to the OTP group) for Live Radar.
        These are NOT user deliveries, so they never touch messages / earnings. Rows older than 6h are pruned."""
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO radar_hits (source, number, range_name, provider, created_at) VALUES (?, ?, ?, ?, ?)",
                (source or "Unknown", str(number or "").strip().lstrip("+"), range_name or "Unknown", provider or "mk", now),
            )
            conn.execute("DELETE FROM radar_hits WHERE created_at < ?", (now - 6 * 3600,))

    def get_recent_traffic_rows(self, minutes: int = 60, limit: int = 3000) -> list[dict[str, Any]]:
        """Return aggregated (source, number, range_name, provider, cnt) rows for Network Traffic Radar.
        Combines OTPs delivered to bot users (messages) with live panel feed hits (radar_hits)."""
        cutoff = int(time.time()) - (minutes * 60) if minutes > 0 else 0
        union_sql = """
                SELECT source, number, range_name, provider, COUNT(*) AS cnt
                FROM (
                    SELECT source, number, range_name, provider, created_at FROM messages
                    UNION ALL
                    SELECT source, number, range_name, provider, created_at FROM radar_hits
                ) t
                WHERE created_at >= ?
                GROUP BY source, number, range_name, provider
                ORDER BY cnt DESC
                LIMIT ?
                """
        with self._connect() as conn:
            rows = conn.execute(union_sql, (cutoff, limit)).fetchall()
            if not rows and minutes > 0:
                rows = conn.execute(union_sql, (0, limit)).fetchall()
        return [dict(r) for r in rows]

    def reset_used_numbers(self) -> int:
        """Admin utility: reset 'used' numbers back to 'available' and clear history."""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE numbers SET status = 'available', has_received_sms = 0 WHERE status = 'used'"
            )
            conn.execute("DELETE FROM user_number_history")
            return cur.rowcount

    def clear_available_numbers(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM numbers WHERE status = 'available'")
            return cur.rowcount

    def list_all_ranges_stock(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT range_name,
                       SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END) AS avail,
                       SUM(CASE WHEN status = 'assigned' THEN 1 ELSE 0 END) AS assigned,
                       SUM(CASE WHEN status = 'used' THEN 1 ELSE 0 END) AS used
                FROM numbers
                WHERE status != 'removed'
                GROUP BY range_name
                ORDER BY avail DESC, range_name ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_range(self, range_name: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM numbers WHERE LOWER(range_name) = LOWER(?)",
                (range_name.strip(),),
            )
            return cur.rowcount

    def remove_number(self, number: str) -> None:
        clean_num = number.strip().lstrip("+")
        with self._connect() as conn:
            conn.execute(
                "UPDATE numbers SET status = 'removed', assigned_to = NULL WHERE number = ?",
                (clean_num,),
            )

    def get_recent_messages(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT number, range_name, source, otp, message, received_at
                FROM messages
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def cleanup_unused_numbers(self, max_age_minutes: int) -> int:
        """Auto-remove available numbers (and unused ranges) older than max_age_minutes."""
        if max_age_minutes <= 0:
            return 0
        cutoff = int(time.time()) - (max_age_minutes * 60)
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE numbers
                SET status = 'removed'
                WHERE status = 'available' AND added_at > 0 AND added_at < ?
                """,
                (cutoff,),
            )
            return cur.rowcount

    def release_expired_assignments(self, max_age_minutes: int) -> list[dict[str, Any]]:
        """Remove assigned numbers with no SMS after the admin-set timer."""
        if max_age_minutes <= 0:
            return []
        cutoff = int(time.time()) - (max_age_minutes * 60)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT number, assigned_to FROM numbers
                WHERE status = 'assigned' AND assigned_at IS NOT NULL
                  AND assigned_at < ? AND COALESCE(has_received_sms, 0) = 0
                """,
                (cutoff,),
            ).fetchall()
            out = [{"number": r["number"], "user_id": r["assigned_to"]} for r in rows]
            if out:
                conn.execute(
                    """
                    UPDATE numbers
                    SET status = 'removed', assigned_to = NULL, assigned_at = NULL
                    WHERE status = 'assigned' AND assigned_at IS NOT NULL
                      AND assigned_at < ? AND COALESCE(has_received_sms, 0) = 0
                    """,
                    (cutoff,),
                )
            return out

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM numbers WHERE status != 'removed'").fetchone()[0]
            available = conn.execute("SELECT COUNT(*) FROM numbers WHERE status = 'available'").fetchone()[0]
            assigned = conn.execute("SELECT COUNT(*) FROM numbers WHERE status = 'assigned'").fetchone()[0]
            used = conn.execute("SELECT COUNT(*) FROM numbers WHERE status = 'used'").fetchone()[0]
            msg_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            row_b = conn.execute("SELECT value FROM settings WHERE key = 'total_earned_bdt'").fetchone()
            row_u = conn.execute("SELECT value FROM settings WHERE key = 'total_earned_usd'").fetchone()
        return {
            "total_numbers": int(total),
            "available_numbers": int(available),
            "assigned_numbers": int(assigned),
            "used_numbers": int(used),
            "total_messages": int(msg_count),
            "total_users": int(user_count),
            "earned_bdt": float(row_b["value"]) if row_b else 0.0,
            "earned_usd": float(row_u["value"]) if row_u else 0.0,
        }

    def save_mk_request(
        self,
        request_id: int,
        user_id: int,
        number: str,
        country: str,
        range_code: str,
        service_name: str,
        expires_at: str = "",
        card_message_id: int = 0,
    ) -> None:
        clean_num = number.strip().lstrip("+")
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mk_requests (request_id, user_id, number, country, range_code, service_name, status, expires_at, card_message_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    status = 'pending',
                    expires_at = excluded.expires_at,
                    card_message_id = CASE
                        WHEN excluded.card_message_id > 0 THEN excluded.card_message_id
                        ELSE mk_requests.card_message_id
                    END
                """,
                (request_id, user_id, clean_num, country or "Unknown", range_code, service_name, expires_at, card_message_id, now),
            )
            conn.execute(
                """
                INSERT INTO numbers (number, range_name, status, assigned_to, assigned_at, added_at)
                VALUES (?, ?, 'assigned', ?, ?, ?)
                ON CONFLICT(number) DO UPDATE SET
                    range_name = excluded.range_name,
                    status = 'assigned',
                    assigned_to = excluded.assigned_to,
                    assigned_at = excluded.assigned_at
                """,
                (clean_num, country or range_code or "Unknown", user_id, now, now),
            )

    def save_mk_requests_batch(self, rows: list[tuple[Any, ...]]) -> None:
        """Save multiple provider requests in a single DB transaction."""
        if not rows:
            return
        now = int(time.time())
        req_params: list[tuple[Any, ...]] = []
        num_params: list[tuple[Any, ...]] = []
        for row in rows:
            if len(row) >= 9:
                req_id, uid, number, country, range_code, service_name, expires_at, card_msg_id, provider = row[:9]
            else:
                req_id, uid, number, country, range_code, service_name, expires_at, card_msg_id = row[:8]
                provider = "mk"
            clean_num = number.strip().lstrip("+")
            req_params.append((req_id, uid, clean_num, country or "Unknown", range_code, service_name, expires_at, card_msg_id, provider, now))
            num_params.append((clean_num, country or range_code or "Unknown", uid, now, now))
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO mk_requests (request_id, user_id, number, country, range_code, service_name, status, expires_at, card_message_id, provider, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    status = 'pending',
                    expires_at = excluded.expires_at,
                    provider = excluded.provider,
                    card_message_id = CASE
                        WHEN excluded.card_message_id > 0 THEN excluded.card_message_id
                        ELSE mk_requests.card_message_id
                    END
                """,
                req_params,
            )
            conn.executemany(
                """
                INSERT INTO numbers (number, range_name, status, assigned_to, assigned_at, added_at)
                VALUES (?, ?, 'assigned', ?, ?, ?)
                ON CONFLICT(number) DO UPDATE SET
                    range_name = excluded.range_name,
                    status = 'assigned',
                    assigned_to = excluded.assigned_to,
                    assigned_at = excluded.assigned_at
                """,
                num_params,
            )

    def get_active_mk_requests(self) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - 1260  # 20 min = 1200s + small buffer
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT request_id, user_id, number, country, range_code, service_name, status, card_message_id, provider, created_at
                FROM mk_requests
                WHERE status NOT IN ('expired', 'not_found')
                  AND created_at >= ?
                ORDER BY created_at DESC
                """,
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_user_active_mk_requests(self, user_id: int) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - 1200
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT request_id, number, country, range_code, service_name, status, created_at
                FROM mk_requests
                WHERE user_id = ?
                  AND created_at >= ?
                  AND status NOT IN ('expired', 'not_found')
                ORDER BY created_at DESC
                """,
                (user_id, cutoff),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_user_active_mk_requests(self, user_id: int) -> int:
        cutoff = int(time.time()) - 1200
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM mk_requests
                WHERE user_id = ?
                  AND created_at >= ?
                  AND status NOT IN ('expired', 'not_found')
                """,
                (user_id, cutoff),
            ).fetchone()
        return int(row[0]) if row else 0

    def get_latest_mk_request_for_user(self, user_id: int) -> dict[str, Any] | None:
        cutoff = int(time.time()) - 1200
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT request_id, user_id, number, country, range_code, service_name, status, expires_at
                FROM mk_requests
                WHERE user_id = ? AND created_at >= ? AND status NOT IN ('expired', 'not_found')
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id, cutoff),
            ).fetchone()
        return dict(row) if row else None

    def get_mk_requests_by_card(self, user_id: int, card_message_id: int) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - 1800
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT request_id, number, country, range_code, service_name, status
                FROM mk_requests
                WHERE user_id = ? AND card_message_id = ? AND created_at >= ?
                ORDER BY request_id ASC
                """,
                (user_id, card_message_id, cutoff),
            ).fetchall()
        return [dict(r) for r in rows]

    def card_has_received_otp(self, user_id: int, card_message_id: int) -> bool:
        """Return True if ANY number on this card has already received an OTP."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM mk_requests
                WHERE user_id = ? AND card_message_id = ? AND status IN ('success', 'multiple')
                LIMIT 1
                """,
                (user_id, card_message_id),
            ).fetchone()
        return row is not None

    def update_mk_request_status(self, request_id: int, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE mk_requests SET status = ? WHERE request_id = ?",
                (status, request_id),
            )

    def mark_sms_id_seen(self, sms_id: str) -> bool:
        """Return True if sms_id is new, False if already processed."""
        if not sms_id:
            return True
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO seen_sms_ids (sms_id, seen_at) VALUES (?, ?)",
                (sms_id, int(time.time())),
            )
            return cur.rowcount > 0

    def set_custom_provider_rate(self, key: str, rate_bdt: float | None) -> None:
        k = f"provider_rate:{key.strip().upper()}"
        if rate_bdt is None:
            with self._connect() as conn:
                conn.execute("DELETE FROM settings WHERE key = ?", (k,))
            self._settings_cache.pop(k, None)
        else:
            self.set_setting(k, str(round(float(rate_bdt), 4)))

    def get_custom_provider_rates(self) -> dict[str, float]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE key LIKE 'provider_rate:%'"
            ).fetchall()
        out: dict[str, float] = {}
        for r in rows:
            try:
                out[str(r["key"])[len("provider_rate:"):]] = float(r["value"])
            except (TypeError, ValueError):
                continue
        return out

    def get_provider_rate(self, range_code: str = "", number: str = "") -> float:
        """Provider payout (BDT/code) captured from API sync, 0 if API sends none."""
        rc = str(range_code or "").strip().upper()
        digits = "".join(ch for ch in str(number or "") if ch.isdigit())
        # Admin-set provider rate wins over API-captured rate.
        custom = self.get_custom_provider_rates()
        if rc in custom:
            return custom[rc]
        bare_rc = rc
        for pfx in ("MS:", "SX:", "VX:", "IV:"):
            if bare_rc.startswith(pfx):
                bare_rc = bare_rc[len(pfx):]
                break
        if bare_rc in custom:
            return custom[bare_rc]
        for key, val in custom.items():
            if key.isalpha() and len(key) >= 3 and key in rc:
                return val
        best_len = -1
        best = 0.0
        for key, val in custom.items():
            key_digits = key.rstrip("X")
            if key_digits.isdigit() and len(key_digits) >= 2 and (
                digits.startswith(key_digits)
                or "".join(ch for ch in bare_rc if ch.isdigit()).startswith(key_digits)
            ) and len(key_digits) > best_len:
                best_len = len(key_digits)
                best = val
        if best > 0:
            return best
        for row in self.get_dynamic_ranges():
            rate = float(row.get("provider_rate") or 0)
            if rate <= 0:
                continue
            code = str(row.get("range_code") or "").strip().upper()
            if code == rc:
                return rate
            bare = code
            for pfx in ("MS:", "SX:", "VX:", "IV:"):
                if bare.startswith(pfx):
                    bare = bare[len(pfx):]
                    break
            if bare == rc:
                return rate
            key_digits = "".join(ch for ch in bare if ch.isdigit())
            if digits and key_digits and digits.startswith(key_digits) and len(key_digits) > best_len:
                best_len = len(key_digits)
                best = rate
        return best

    def get_hidden_ranges(self) -> set[str]:
        now_m = time.monotonic()
        if self._hidden_ranges_cache and (now_m - self._hidden_ranges_cache[0]) < 600.0:
            return set(self._hidden_ranges_cache[1])
        with self._connect() as conn:
            rows = conn.execute("SELECT range_code FROM hidden_ranges").fetchall()
        res = {str(r["range_code"]) for r in rows}
        self._hidden_ranges_cache = (now_m, res)
        return set(res)

    def toggle_hidden_range(self, range_code: str) -> bool:
        """Toggle range_code visibility; return True if now hidden, False if visible."""
        code = range_code.strip()
        self._enabled_ranges_cache = None
        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM hidden_ranges WHERE range_code = ?",
                (code,),
            ).fetchone()
            if exists:
                conn.execute("DELETE FROM hidden_ranges WHERE range_code = ?", (code,))
                self._hidden_ranges_cache = None
                return False
            conn.execute("INSERT OR IGNORE INTO hidden_ranges (range_code) VALUES (?)", (code,))
            self._hidden_ranges_cache = None
            self._enabled_ranges_cache = None
            return True

    def set_ranges_hidden(self, range_codes: list[str], hidden: bool) -> int:
        with self._connect() as conn:
            if hidden:
                for code in range_codes:
                    conn.execute("INSERT OR IGNORE INTO hidden_ranges (range_code) VALUES (?)", (code,))
                self._hidden_ranges_cache = None
                return len(range_codes)
            for code in range_codes:
                conn.execute("DELETE FROM hidden_ranges WHERE range_code = ?", (code,))
            self._hidden_ranges_cache = None
            return len(range_codes)

    def get_hidden_services(self) -> set[str]:
        now_m = time.monotonic()
        if self._hidden_services_cache and (now_m - self._hidden_services_cache[0]) < 600.0:
            return set(self._hidden_services_cache[1])
        with self._connect() as conn:
            rows = conn.execute("SELECT service_name FROM hidden_services").fetchall()
        res = {str(r["service_name"]) for r in rows}
        self._hidden_services_cache = (now_m, res)
        return set(res)

    def toggle_hidden_service(self, service_name: str) -> bool:
        """Toggle service visibility; return True if now hidden, False if visible."""
        svc = service_name.strip()
        self._enabled_services_cache = None
        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM hidden_services WHERE service_name = ?",
                (svc,),
            ).fetchone()
            if exists:
                conn.execute("DELETE FROM hidden_services WHERE service_name = ?", (svc,))
                self._hidden_services_cache = None
                return False
            conn.execute("INSERT OR IGNORE INTO hidden_services (service_name) VALUES (?)", (svc,))
            self._hidden_services_cache = None
            self._enabled_services_cache = None
            return True

    # -- Default-hide visibility (admin must turn ON) --------------------
    def get_enabled_services(self) -> set[str]:
        now_m = time.monotonic()
        if self._enabled_services_cache and (now_m - self._enabled_services_cache[0]) < 600.0:
            return set(self._enabled_services_cache[1])
        with self._connect() as conn:
            rows = conn.execute("SELECT service_name FROM enabled_services").fetchall()
        out = {str(r["service_name"]) for r in rows}
        self._enabled_services_cache = (now_m, out)
        return set(out)

    def get_enabled_ranges(self, service_name: str | None = None) -> set[str]:
        if service_name:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT range_code FROM enabled_service_ranges WHERE service_name = ?",
                    (service_name.strip(),),
                ).fetchall()
            return {str(r["range_code"]) for r in rows}
        now_m = time.monotonic()
        if self._enabled_ranges_cache and (now_m - self._enabled_ranges_cache[0]) < 600.0:
            return set(self._enabled_ranges_cache[1])
        with self._connect() as conn:
            rows = conn.execute("SELECT range_code FROM enabled_ranges").fetchall()
        out = {str(r["range_code"]) for r in rows}
        self._enabled_ranges_cache = (now_m, out)
        return set(out)

    def toggle_enabled_service(self, service_name: str) -> bool:
        """Toggle admin ON/OFF for a service; return True if now ON."""
        svc = service_name.strip()
        self._enabled_services_cache = None
        with self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM enabled_services WHERE service_name = ?", (svc,)
            ).fetchone()
            if exists:
                conn.execute("DELETE FROM enabled_services WHERE service_name = ?", (svc,))
                return False
            conn.execute("INSERT OR IGNORE INTO enabled_services (service_name) VALUES (?)", (svc,))
            # Turning ON also clears any old Hide/Show hidden flag.
            conn.execute("DELETE FROM hidden_services WHERE service_name = ?", (svc,))
            self._hidden_services_cache = None
            self._enabled_services_cache = None
            return True

    def toggle_enabled_range(self, range_code: str, service_name: str | None = None) -> bool:
        """Toggle admin ON/OFF for a country/range; return True if now ON."""
        code = range_code.strip()
        self._enabled_ranges_cache = None
        with self._connect() as conn:
            if service_name:
                svc = service_name.strip()
                exists = conn.execute(
                    "SELECT 1 FROM enabled_service_ranges WHERE service_name = ? AND range_code = ?",
                    (svc, code),
                ).fetchone()
                if exists:
                    conn.execute(
                        "DELETE FROM enabled_service_ranges WHERE service_name = ? AND range_code = ?",
                        (svc, code),
                    )
                    return False
                conn.execute(
                    "INSERT OR IGNORE INTO enabled_service_ranges (service_name, range_code) VALUES (?, ?)",
                    (svc, code),
                )
                conn.execute("INSERT OR IGNORE INTO enabled_ranges (range_code) VALUES (?)", (code,))
            else:
                exists = conn.execute(
                    "SELECT 1 FROM enabled_ranges WHERE range_code = ?", (code,)
                ).fetchone()
                if exists:
                    conn.execute("DELETE FROM enabled_ranges WHERE range_code = ?", (code,))
                    return False
                conn.execute("INSERT OR IGNORE INTO enabled_ranges (range_code) VALUES (?)", (code,))
            conn.execute("DELETE FROM hidden_ranges WHERE range_code = ?", (code,))
            self._hidden_ranges_cache = None
            self._enabled_ranges_cache = None
            return True

    def set_ranges_enabled(self, range_codes: list[str], enabled: bool, service_name: str | None = None) -> int:
        with self._connect() as conn:
            for code in range_codes:
                if service_name:
                    if enabled:
                        conn.execute(
                            "INSERT OR IGNORE INTO enabled_service_ranges (service_name, range_code) VALUES (?, ?)",
                            (service_name.strip(), code),
                        )
                        conn.execute("INSERT OR IGNORE INTO enabled_ranges (range_code) VALUES (?)", (code,))
                        conn.execute("DELETE FROM hidden_ranges WHERE range_code = ?", (code,))
                    else:
                        conn.execute(
                            "DELETE FROM enabled_service_ranges WHERE service_name = ? AND range_code = ?",
                            (service_name.strip(), code),
                        )
                elif enabled:
                    conn.execute("INSERT OR IGNORE INTO enabled_ranges (range_code) VALUES (?)", (code,))
                    conn.execute("DELETE FROM hidden_ranges WHERE range_code = ?", (code,))
                else:
                    conn.execute("DELETE FROM enabled_ranges WHERE range_code = ?", (code,))
            self._hidden_ranges_cache = None
            self._enabled_ranges_cache = None
        return len(range_codes)

    def log_action(
        self,
        user_id: int,
        full_name: str,
        username: str | None,
        action: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_logs (user_id, full_name, username, action, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, full_name, username or "", action, int(time.time())),
            )

    def get_recent_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, full_name, username, action, created_at
                FROM user_logs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_full_report_data(self) -> dict[str, Any]:
        """Return overall bot stats, per-user numbers/codes breakdown, and recent SMS."""
        with self._connect() as conn:
            user_rows = conn.execute(
                """
                SELECT
                    u.user_id,
                    u.full_name,
                    u.username,
                    u.first_seen,
                    u.last_seen,
                    u.is_banned,
                    u.number_limit,
                    (SELECT COUNT(*) FROM mk_requests r WHERE r.user_id = u.user_id) AS numbers_taken,
                    (
                        SELECT COUNT(*)
                        FROM messages m
                        WHERE m.number IN (
                            SELECT DISTINCT r2.number FROM mk_requests r2 WHERE r2.user_id = u.user_id
                        )
                    ) AS codes_received
                FROM users u
                ORDER BY codes_received DESC, numbers_taken DESC, u.last_seen DESC
                """
            ).fetchall()
            total_reqs = conn.execute("SELECT COUNT(*) FROM mk_requests").fetchone()[0]
            recent_sms = conn.execute(
                """
                SELECT number, range_name, source, otp, received_at, created_at
                FROM messages
                ORDER BY id DESC
                LIMIT 50
                """
            ).fetchall()
        stats = self.get_stats()
        return {
            "stats": {**stats, "total_requests": int(total_reqs)},
            "users": [dict(r) for r in user_rows],
            "recent_sms": [dict(r) for r in recent_sms],
        }

    def lookup_user_details(self, query: str) -> dict[str, Any] | None:
        """Find a user by user_id or @username and return stats, active orders, and recent logs."""
        q = query.strip().lstrip("@")
        with self._connect() as conn:
            if q.lstrip("-").isdigit():
                user = conn.execute("SELECT * FROM users WHERE user_id = ?", (int(q),)).fetchone()
            else:
                user = conn.execute(
                    "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (q,)
                ).fetchone()
            if not user:
                return None

            uid = int(user["user_id"])
            total_reqs = conn.execute(
                "SELECT COUNT(*) FROM mk_requests WHERE user_id = ?", (uid,)
            ).fetchone()[0]
            total_codes = conn.execute(
                """
                SELECT COUNT(*) FROM messages m
                WHERE m.number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?)
                """,
                (uid,),
            ).fetchone()[0]
            logs = conn.execute(
                "SELECT action, created_at FROM user_logs WHERE user_id = ? ORDER BY id DESC LIMIT 5",
                (uid,),
            ).fetchall()

        return {
            "user": dict(user),
            "total_requests": int(total_reqs),
            "total_codes": int(total_codes),
            "active_requests": self.get_user_active_mk_requests(uid),
            "recent_logs": [dict(r) for r in logs],
        }

    def get_top_users(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return top users ranked by OTP codes received."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    u.user_id,
                    u.full_name,
                    u.username,
                    (SELECT COUNT(*) FROM mk_requests r WHERE r.user_id = u.user_id) AS numbers_taken,
                    (
                        SELECT COUNT(*) FROM messages m
                        WHERE m.number IN (
                            SELECT DISTINCT r2.number FROM mk_requests r2 WHERE r2.user_id = u.user_id
                        )
                    ) AS codes_received
                FROM users u
                ORDER BY codes_received DESC, numbers_taken DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def cleanup_old_logs(self, days: int = 7) -> int:
        """Delete user_logs, seen_sms_ids, and deliveries older than `days`."""
        cutoff = int(time.time()) - (days * 86400)
        total_deleted = 0
        with self._connect() as conn:
            total_deleted += conn.execute("DELETE FROM user_logs WHERE created_at < ?", (cutoff,)).rowcount
            total_deleted += conn.execute("DELETE FROM seen_sms_ids WHERE seen_at < ?", (cutoff,)).rowcount
            total_deleted += conn.execute("DELETE FROM deliveries WHERE received_at < ?", (cutoff,)).rowcount
        return total_deleted

    def sync_mk_ranges(self, items: list[dict[str, Any]], prefix: str = "") -> None:
        """Persist live provider ranges and mark missing ranges (for that prefix) inactive."""
        if not items:
            return
        now = int(time.time())
        active_codes: list[str] = []
        with self._connect() as conn:
            for it in items:
                code = str(it.get("range") or it.get("range_code") or "").strip()
                if not code:
                    continue
                active_codes.append(code)
                country = str(it.get("country") or "Unknown").strip()
                health = str(it.get("health") or it.get("status") or "unknown").strip()
                svcs = it.get("services") or it.get("platforms") or "All Platforms"
                # Provider payout rate, if the API sends one (any common field name).
                provider_rate = 0.0
                for _k in ("provider_rate", "rate_bdt", "payout_bdt", "earning_bdt",
                           "price_bdt", "bdt", "rate", "price", "payout", "earning", "amount"):
                    _v = it.get(_k)
                    if _v is not None:
                        try:
                            provider_rate = float(str(_v).replace("$", "").replace(",", "").strip() or 0)
                        except ValueError:
                            provider_rate = 0.0
                        if provider_rate > 0:
                            break
                if provider_rate <= 0:
                    for _k in ("rate_usd", "payout_usd", "earning_usd", "usd"):
                        _v = it.get(_k)
                        if _v is not None:
                            try:
                                # RANGE_RATES convention: BDT ~= USD x 100.
                                provider_rate = round(float(str(_v).replace("$", "").strip() or 0) * 100, 4)
                            except ValueError:
                                provider_rate = 0.0
                            if provider_rate > 0:
                                break
                if isinstance(svcs, list):
                    svcs_str = ",".join(str(s).strip() for s in svcs if s)
                else:
                    svcs_str = str(svcs).strip() or "All Platforms"

                conn.execute(
                    """
                    INSERT INTO dynamic_ranges (range_code, country, services, health, is_active, updated_at, provider_rate)
                    VALUES (?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(range_code) DO UPDATE SET
                        country = excluded.country,
                        services = excluded.services,
                        health = excluded.health,
                        is_active = 1,
                        updated_at = excluded.updated_at,
                        provider_rate = CASE WHEN excluded.provider_rate > 0
                                             THEN excluded.provider_rate
                                             ELSE dynamic_ranges.provider_rate END
                    """,
                    (code, country, svcs_str, health, now, provider_rate),
                )

            if active_codes:
                placeholders = ",".join("?" for _ in active_codes)
                if prefix:
                    conn.execute(
                        f"UPDATE dynamic_ranges SET is_active = 0, updated_at = ? WHERE range_code LIKE ? AND range_code NOT IN ({placeholders})",
                        [now, f"{prefix}%", *active_codes],
                    )
                else:
                    conn.execute(
                        f"UPDATE dynamic_ranges SET is_active = 0, updated_at = ? WHERE range_code NOT LIKE 'SX:%' AND range_code NOT LIKE 'MS:%' AND range_code NOT LIKE 'VX:%' AND range_code NOT IN ({placeholders})",
                        [now, *active_codes],
                    )
        self._dynamic_ranges_cache = None

    def get_dynamic_ranges(self) -> list[dict[str, Any]]:
        now_m = time.monotonic()
        if self._dynamic_ranges_cache and (now_m - self._dynamic_ranges_cache[0]) < 600.0:
            return list(self._dynamic_ranges_cache[1])
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT range_code, country, services, health, is_active, updated_at, provider_rate FROM dynamic_ranges"
            ).fetchall()
        res = [dict(r) for r in rows]
        self._dynamic_ranges_cache = (now_m, res)
        return list(res)

    def get_user_balance(self, user_id: int) -> float:
        now_m = time.monotonic()
        cached = self._balance_cache.get(user_id)
        if cached and (now_m - cached[0]) < 15.0:
            return cached[1]
        with self._connect() as conn:
            row = conn.execute("SELECT balance_bdt FROM users WHERE user_id = ?", (user_id,)).fetchone()
        val = float(row["balance_bdt"]) if row and row["balance_bdt"] is not None else 0.0
        self._balance_cache[user_id] = (now_m, val)
        return val

    def get_user_rate_multiplier(self, user_id: int) -> float:
        with self._connect() as conn:
            row = conn.execute("SELECT rate_multiplier FROM users WHERE user_id = ?", (user_id,)).fetchone()
        val = float(row["rate_multiplier"]) if row and row["rate_multiplier"] is not None else 1.0
        return val if val >= 0 else 1.0

    def set_user_rate_pct(self, user_id: int, pct: float | None) -> bool:
        mult = 1.0 if pct is None else round(float(pct) / 100.0, 4)
        with self._connect() as conn:
            cur = conn.execute("UPDATE users SET rate_multiplier = ? WHERE user_id = ?", (mult, user_id))
            return cur.rowcount > 0

    @staticmethod
    def _pin_hash(user_id: int, pin: str) -> str:
        return hashlib.sha256(f"mkprime:{user_id}:{pin}".encode()).hexdigest()

    def has_withdraw_pin(self, user_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT withdraw_pin_hash FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return bool(row and str(row["withdraw_pin_hash"] or "").strip())

    def set_withdraw_pin(self, user_id: int, pin: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET withdraw_pin_hash = ?, pin_attempts = 0, pin_locked_until = 0 WHERE user_id = ?",
                (self._pin_hash(user_id, pin), user_id),
            )

    def reset_withdraw_pin(self, user_id: int) -> bool:
        """Admin reset: clear PIN + attempts + lock. False if user not found."""
        with self._connect() as conn:
            row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE users SET withdraw_pin_hash = '', pin_attempts = 0, pin_locked_until = 0 WHERE user_id = ?",
                (user_id,),
            )
        return True

    def check_withdraw_pin(self, user_id: int, pin: str) -> tuple[bool, str]:
        """Returns (ok, reason). 3 wrong tries lock withdraw PIN for 30 min."""
        now = int(time.time())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT withdraw_pin_hash, pin_attempts, pin_locked_until FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row or not str(row["withdraw_pin_hash"] or "").strip():
                return True, "no_pin"
            locked_until = int(row["pin_locked_until"] or 0)
            if locked_until > now:
                return False, f"locked:{max(1, (locked_until - now + 59) // 60)}"
            if self._pin_hash(user_id, pin) == str(row["withdraw_pin_hash"]):
                conn.execute(
                    "UPDATE users SET pin_attempts = 0, pin_locked_until = 0 WHERE user_id = ?",
                    (user_id,),
                )
                return True, "ok"
            attempts = int(row["pin_attempts"] or 0) + 1
            if attempts >= 3:
                conn.execute(
                    "UPDATE users SET pin_attempts = 0, pin_locked_until = ? WHERE user_id = ?",
                    (now + 30 * 60, user_id),
                )
                return False, "locked:30"
            conn.execute(
                "UPDATE users SET pin_attempts = ? WHERE user_id = ?", (attempts, user_id)
            )
            return False, f"wrong:{3 - attempts}"

    def adjust_user_balance(self, user_id: int, mode: str, amount: float) -> float | None:
        """Adjust user balance. mode: 'add', 'set'. Returns new balance or None if user missing."""
        with self._connect() as conn:
            row = conn.execute("SELECT balance_bdt FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not row:
                return None
            cur = float(row["balance_bdt"] or 0.0)
            new_bal = max(0.0, round(amount if mode == "set" else cur + amount, 4))
            conn.execute("UPDATE users SET balance_bdt = ? WHERE user_id = ?", (new_bal, user_id))
            return new_bal

    def get_user_today_otp_count(self, user_id: int) -> int:
        # Today in UTC+6 (BDT)
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        start_of_day = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM messages
                WHERE created_at >= ?
                  AND (
                      user_id = ?
                      OR (user_id IS NULL AND number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?))
                  )
                """,
                (start_of_day, user_id, user_id),
            ).fetchone()
        return int(row[0]) if row else 0

    def get_user_code_details(self, user_id: int, limit: int = 10, offset: int = 0) -> dict[str, Any]:
        """Admin UserID Lookup: service-wise + number-wise counts, recent SMS."""
        where = """(user_id = ?
                   OR (user_id IS NULL AND number IN
                       (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?)))"""
        with self._connect() as conn:
            svc_rows = conn.execute(
                f"""SELECT COALESCE(NULLIF(source, ''), 'Unknown') AS service,
                           COUNT(*) AS codes, COALESCE(SUM(user_earned_bdt), 0) AS earned
                    FROM messages WHERE {where}
                    GROUP BY service ORDER BY codes DESC LIMIT 15""",
                (user_id, user_id),
            ).fetchall()
            num_rows = conn.execute(
                f"""SELECT number, COUNT(*) AS codes,
                           GROUP_CONCAT(DISTINCT COALESCE(NULLIF(source, ''), 'Unknown')) AS services,
                           MAX(created_at) AS last_at
                    FROM messages WHERE {where}
                    GROUP BY number ORDER BY codes DESC, last_at DESC LIMIT 15""",
                (user_id, user_id),
            ).fetchall()
            sms_rows = conn.execute(
                f"""SELECT id, number, source, message, otp, range_name, provider,
                           user_earned_bdt, created_at
                    FROM messages WHERE {where}
                    ORDER BY id DESC LIMIT ? OFFSET ?""",
                (user_id, user_id, int(limit), int(offset)),
            ).fetchall()
            total = conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE {where}", (user_id, user_id)
            ).fetchone()[0]
        return {
            "services": [dict(r) for r in svc_rows],
            "numbers": [dict(r) for r in num_rows],
            "sms": [dict(r) for r in sms_rows],
            "total": int(total or 0),
        }

    def get_message_by_id(self, message_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT id, number, source, message, otp, range_name, provider,
                          user_id, user_earned_bdt, created_at
                   FROM messages WHERE id = ?""",
                (int(message_id),),
            ).fetchone()
        return dict(row) if row else None

    def get_user_today_work_history(self, user_id: int) -> list[dict[str, Any]]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        start_of_day = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT number, otp, user_earned_bdt, range_name, created_at
                FROM messages
                WHERE created_at >= ?
                  AND (
                      user_id = ?
                      OR (user_id IS NULL AND number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?))
                  )
                ORDER BY id ASC
                """,
                (start_of_day, user_id, user_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_today_top_rankers(self, limit: int = 3) -> list[dict[str, Any]]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        start_of_day = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT u.full_name, u.username, COUNT(m.id) AS today_otps
                FROM messages m
                JOIN users u ON u.user_id = m.user_id
                WHERE m.created_at >= ?
                GROUP BY u.user_id
                HAVING today_otps > 0
                ORDER BY today_otps DESC, MAX(m.created_at) ASC
                LIMIT ?
                """,
                (start_of_day, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_user_earnings_breakdown(self, user_id: int) -> dict[str, Any]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        today_start = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        week_start = today_start - (6 * 86400)
        month_start = int(now_bdt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._connect() as conn:
            msg_row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS today_otps,
                    COALESCE(SUM(CASE WHEN created_at >= ? THEN user_earned_bdt ELSE 0 END), 0) AS today_tk,
                    COALESCE(SUM(CASE WHEN created_at >= ? THEN user_earned_bdt ELSE 0 END), 0) AS weekly_tk,
                    COALESCE(SUM(CASE WHEN created_at >= ? THEN user_earned_bdt ELSE 0 END), 0) AS monthly_tk,
                    COALESCE(SUM(user_earned_bdt), 0) AS lifetime_tk
                FROM messages
                WHERE user_id = ?
                   OR (user_id IS NULL AND number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?))
                """,
                (today_start, today_start, week_start, month_start, user_id, user_id),
            ).fetchone()
            wd_row = conn.execute(
                "SELECT COALESCE(SUM(amount_bdt), 0) AS paid_tk FROM withdraw_requests WHERE user_id = ? AND status = 'approved'",
                (user_id,),
            ).fetchone()
        return {
            "today_otps": int(msg_row["today_otps"] or 0) if msg_row else 0,
            "today_tk": round(float(msg_row["today_tk"] or 0.0), 2) if msg_row else 0.0,
            "weekly_tk": round(float(msg_row["weekly_tk"] or 0.0), 2) if msg_row else 0.0,
            "monthly_tk": round(float(msg_row["monthly_tk"] or 0.0), 2) if msg_row else 0.0,
            "lifetime_tk": round(float(msg_row["lifetime_tk"] or 0.0), 2) if msg_row else 0.0,
            "withdrawn_tk": round(float(wd_row["paid_tk"] or 0.0), 2) if wd_row else 0.0,
        }

    def get_user_total_otp_count(self, user_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM messages
                WHERE user_id = ?
                   OR (user_id IS NULL AND number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = ?))
                """,
                (user_id, user_id),
            ).fetchone()
        return int(row[0]) if row else 0

    def get_daily_user_otp_stats(self, limit: int = 25) -> list[dict[str, Any]]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        today_start = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        yest_start = today_start - 86400
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    u.user_id,
                    u.full_name,
                    u.username,
                    u.balance_bdt,
                    (
                        SELECT COUNT(*) FROM messages m
                        WHERE m.created_at >= ?
                          AND (m.user_id = u.user_id OR (m.user_id IS NULL AND m.number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = u.user_id)))
                    ) AS today_otps,
                    (
                        SELECT COUNT(*) FROM messages m
                        WHERE m.created_at >= ? AND m.created_at < ?
                          AND (m.user_id = u.user_id OR (m.user_id IS NULL AND m.number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = u.user_id)))
                    ) AS yesterday_otps,
                    (
                        SELECT COUNT(*) FROM messages m
                        WHERE (m.user_id = u.user_id OR (m.user_id IS NULL AND m.number IN (SELECT DISTINCT number FROM mk_requests WHERE user_id = u.user_id)))
                    ) AS total_otps
                FROM users u
                ORDER BY today_otps DESC, total_otps DESC, u.last_seen DESC
                LIMIT ?
                """,
                (today_start, yest_start, today_start, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_daily_summary_report(self, day_start: int, day_end: int) -> dict[str, Any]:
        with self._connect() as conn:
            totals = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_otps,
                    COALESCE(SUM(rate_bdt), 0) AS mk_total_bdt,
                    COALESCE(SUM(user_earned_bdt), 0) AS user_total_bdt
                FROM messages
                WHERE created_at >= ? AND created_at < ?
                """,
                (day_start, day_end),
            ).fetchone()
            user_rows = conn.execute(
                """
                SELECT
                    u.user_id,
                    u.full_name,
                    u.username,
                    u.balance_bdt,
                    COUNT(m.id) AS otps,
                    COALESCE(SUM(m.user_earned_bdt), 0) AS earned_bdt,
                    COALESCE(SUM(m.rate_bdt), 0) AS mk_bdt
                FROM messages m
                JOIN users u ON u.user_id = m.user_id
                WHERE m.created_at >= ? AND m.created_at < ?
                GROUP BY u.user_id
                ORDER BY otps DESC, earned_bdt DESC
                """,
                (day_start, day_end),
            ).fetchall()
        mk_tot = round(float(totals["mk_total_bdt"] or 0.0), 2) if totals else 0.0
        usr_tot = round(float(totals["user_total_bdt"] or 0.0), 2) if totals else 0.0
        return {
            "total_otps": int(totals["total_otps"] or 0) if totals else 0,
            "mk_total_bdt": mk_tot,
            "user_total_bdt": usr_tot,
            "profit_bdt": round(mk_tot - usr_tot, 2),
            "users": [dict(r) for r in user_rows],
        }

    def set_custom_user_rate(self, range_code: str, rate_bdt: float | None) -> None:
        code = range_code.strip().upper()
        with self._connect() as conn:
            if rate_bdt is None:
                conn.execute("DELETE FROM custom_user_rates WHERE range_code = ?", (code,))
            else:
                conn.execute(
                    "INSERT INTO custom_user_rates (range_code, rate_bdt) VALUES (?, ?) ON CONFLICT(range_code) DO UPDATE SET rate_bdt = excluded.rate_bdt",
                    (code, round(float(rate_bdt), 4)),
                )
        self._custom_rates_cache = None

    def get_custom_user_rates(self) -> dict[str, float]:
        now_m = time.monotonic()
        if self._custom_rates_cache and (now_m - self._custom_rates_cache[0]) < 600.0:
            return dict(self._custom_rates_cache[1])
        with self._connect() as conn:
            rows = conn.execute("SELECT range_code, rate_bdt FROM custom_user_rates").fetchall()
        res = {str(r["range_code"]): float(r["rate_bdt"]) for r in rows}
        self._custom_rates_cache = (now_m, res)
        return dict(res)

    def get_effective_user_rate(
        self, range_code: str, default_half_bdt: float, number: str = ""
    ) -> float:
        """Admin-set rate wins: exact range, country name, or country/range
        prefix (e.g. admin set Nigeria = 1.5 tk, stored as 234, so every
        234... number/range from any API pays 1.5 tk)."""
        rc = str(range_code or "").strip().upper()
        rates = self.get_custom_user_rates()
        if rc in rates:
            return rates[rc]
        bare = rc
        for pfx in ("MS:", "SX:", "VX:", "IV:"):
            if bare.startswith(pfx):
                bare = bare[len(pfx):]
                break
        if bare in rates:
            return rates[bare]
        # Country-name key, e.g. "NIGERIA" inside an IVAS range name.
        for key, val in rates.items():
            if key.isalpha() and len(key) >= 3 and key in rc:
                return val
        # Longest digit-prefix key matching the number or range.
        digits = "".join(ch for ch in str(number or "") if ch.isdigit())
        range_digits = "".join(ch for ch in bare if ch.isdigit())
        best_len = 0
        best_val: float | None = None
        for key, val in rates.items():
            key_digits = key.rstrip("X")
            if not key_digits.isdigit() or len(key_digits) < 2:
                continue
            if (digits.startswith(key_digits) or range_digits.startswith(key_digits)) and len(key_digits) > best_len:
                best_len = len(key_digits)
                best_val = val
        if best_val is not None:
            return best_val
        return round(default_half_bdt, 2)

    def create_withdraw_request(
        self,
        user_id: int,
        full_name: str,
        username: str | None,
        method: str,
        amount_bdt: float,
        account: str,
    ) -> int:
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO withdraw_requests (user_id, full_name, username, method, amount_bdt, account, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (user_id, full_name, username, method, round(float(amount_bdt), 2), account, now),
            )
            return int(cur.lastrowid)

    def get_withdraw_request(self, req_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM withdraw_requests WHERE id = ?", (req_id,)).fetchone()
        return dict(row) if row else None

    def resolve_withdraw_request(self, req_id: int, status: str) -> bool:
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE withdraw_requests SET status = ?, resolved_at = ? WHERE id = ? AND status = 'pending'",
                (status, now, req_id),
            )
            return cur.rowcount > 0

    def list_withdraw_requests(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM withdraw_requests WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM withdraw_requests ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_withdraw_totals(self) -> dict[str, Any]:
        bdt = datetime.timezone(datetime.timedelta(hours=6))
        now_bdt = datetime.datetime.now(bdt)
        today_start = int(now_bdt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        month_start = int(now_bdt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    COALESCE(SUM(CASE WHEN status = 'pending' THEN amount_bdt ELSE 0 END), 0) AS pending_bdt,
                    COALESCE(SUM(CASE WHEN status = 'approved' AND COALESCE(resolved_at, created_at) >= ? THEN amount_bdt ELSE 0 END), 0) AS today_paid_bdt,
                    COALESCE(SUM(CASE WHEN status = 'approved' AND COALESCE(resolved_at, created_at) >= ? THEN amount_bdt ELSE 0 END), 0) AS month_paid_bdt,
                    COALESCE(SUM(CASE WHEN status = 'approved' THEN amount_bdt ELSE 0 END), 0) AS all_paid_bdt
                FROM withdraw_requests
                """,
                (today_start, month_start),
            ).fetchone()
        return {
            "pending_count": int(row["pending_count"] or 0) if row else 0,
            "pending_bdt": round(float(row["pending_bdt"] or 0.0), 2) if row else 0.0,
            "today_paid_bdt": round(float(row["today_paid_bdt"] or 0.0), 2) if row else 0.0,
            "month_paid_bdt": round(float(row["month_paid_bdt"] or 0.0), 2) if row else 0.0,
            "all_paid_bdt": round(float(row["all_paid_bdt"] or 0.0), 2) if row else 0.0,
        }

    def get_country_success_rates(self, hours: int = 24, limit: int = 25) -> list[dict[str, Any]]:
        """Return per-range taken count, OTP success count, and conversion % for the last N hours."""
        cutoff = int(time.time()) - (hours * 3600)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT range_code,
                       MAX(country) AS country,
                       MAX(provider) AS provider,
                       COUNT(*) AS taken,
                       SUM(CASE WHEN status IN ('success', 'multiple') THEN 1 ELSE 0 END) AS otps
                FROM mk_requests
                WHERE created_at >= ? AND range_code != ''
                GROUP BY range_code
                ORDER BY taken DESC, otps DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            taken = int(r["taken"] or 0)
            otps = int(r["otps"] or 0)
            pct = round((otps * 100.0 / taken), 1) if taken > 0 else 0.0
            out.append({
                "range_code": str(r["range_code"]),
                "country": str(r["country"] or r["range_code"]),
                "provider": str(r["provider"] or "mk"),
                "taken": taken,
                "otps": otps,
                "rate_pct": pct,
            })
        return out

    def find_dead_ranges(self, min_taken: int = 35, hours: int = 12) -> list[dict[str, Any]]:
        """Return unhidden ranges that have >= min_taken numbers with 0 OTPs in the last N hours."""
        cutoff = int(time.time()) - (hours * 3600)
        hidden = self.get_hidden_ranges()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT range_code,
                       MAX(country) AS country,
                       MAX(provider) AS provider,
                       COUNT(*) AS taken,
                       SUM(CASE WHEN status IN ('success', 'multiple') THEN 1 ELSE 0 END) AS otps
                FROM mk_requests
                WHERE created_at >= ? AND range_code != ''
                GROUP BY range_code
                HAVING COUNT(*) >= ?
                   AND SUM(CASE WHEN status IN ('success', 'multiple') THEN 1 ELSE 0 END) = 0
                """,
                (cutoff, min_taken),
            ).fetchall()
        dead: list[dict[str, Any]] = []
        for r in rows:
            rc = str(r["range_code"])
            prov = str(r["provider"] or "mk")
            pref = "MS:" if prov == "miahsms" else ("SX:" if prov == "stex" else ("VX:" if prov == "voltx" else ""))
            target_code = f"{pref}{rc}" if pref and not rc.startswith(pref) else rc
            if rc in hidden or target_code in hidden:
                continue
            dead.append({
                "range_code": rc,
                "hide_code": target_code,
                "country": str(r["country"] or rc),
                "provider": prov,
                "taken": int(r["taken"] or 0),
            })
        return dead
