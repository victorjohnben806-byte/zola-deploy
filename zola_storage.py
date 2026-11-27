"""Persistent storage.

On Render, set DATABASE_URL (Render Postgres) and everything - users, Google
tokens, reminders, chats, notifications - survives redeploys and restarts.
Without DATABASE_URL (local dev) it falls back to a SQLite file.

Data is kept as JSON documents under string keys:
    user:<email>          profile, timezone, device tokens
    token:<email>         Google OAuth credentials
    reminders:<email>     list of reminders
    watches:<email>       inbox watch rules
    chats:<email>         list of chat summaries (id, title, timestamps)
    notifs:<email>        notifications waiting to be shown in the app
    pending:<email>       actions waiting for the user's confirmation
    seen:<email>          Gmail message ids already alerted on
"""
import copy
import sys
from contextlib import contextmanager
import json
import os
import sqlite3
import threading
import time
from typing import Any, Callable

from zola_config import DATABASE_URL

_pg_pool = None

# Every connection Zola opens gets these limits, so a stuck query or lock can
# never hold a connection forever (the cause of earlier "PoolTimeout" errors).
_SESSION_SETUP = (
    "SET statement_timeout = '30s'",
    "SET lock_timeout = '10s'",
    "SET idle_in_transaction_session_timeout = '60s'",
)


def _make_pool_class():
    from psycopg_pool import ConnectionPool

    class SimplePool(ConnectionPool):
        """A small, see-through connection pool.

        It never waits: it reuses an idle connection if one is healthy, and
        otherwise opens a new one. Connections idle for too long, broken, or
        left mid-transaction are thrown away. It subclasses ConnectionPool only
        so LangGraph's checkpointer accepts it; psycopg_pool's own machinery
        (background threads, waiting queue) is never started.
        """

        def __init__(self, conninfo: str, kwargs: dict, keep: int = 4, max_idle: float = 240):
            super().__init__(conninfo, kwargs=kwargs, min_size=1, max_size=max(1, keep), open=False)
            self._idle: list = []  # (connection, last used)
            self._lock = threading.Lock()
            self._keep, self._max_idle = keep, max_idle
            self.counts = {"opened": 0, "reused": 0, "discarded": 0, "in_use": 0, "errors": 0}

        def _new(self):
            import psycopg

            try:
                conn = psycopg.connect(self.conninfo, **self.kwargs)
                for stmt in _SESSION_SETUP:
                    conn.execute(stmt)
            except Exception:
                self.counts["errors"] += 1
                raise
            self.counts["opened"] += 1
            return conn

        def _discard(self, conn):
            self.counts["discarded"] += 1
            try:
                conn.close()
            except Exception:
                pass

        def _take(self):
            now = time.monotonic()
            while True:
                with self._lock:
                    item = self._idle.pop() if self._idle else None
                if item is None:
                    return self._new()
                conn, last = item
                if conn.closed or getattr(conn, "broken", False) or now - last > self._max_idle:
                    self._discard(conn)
                    continue
                if now - last > 15:  # quiet for a while: make sure it still works (Supabase drops idle links)
                    try:
                        conn.execute("SELECT 1")
                    except Exception:
                        self._discard(conn)
                        continue
                self.counts["reused"] += 1
                return conn

        def _give_back(self, conn):
            from psycopg.pq import TransactionStatus

            if conn.closed or getattr(conn, "broken", False):
                self._discard(conn)
                return
            if conn.info.transaction_status != TransactionStatus.IDLE:
                try:
                    conn.rollback()
                except Exception:
                    self._discard(conn)
                    return
            with self._lock:
                if len(self._idle) < self._keep:
                    self._idle.append((conn, time.monotonic()))
                    return
            self._discard(conn)

        @contextmanager
        def connection(self, timeout=None):
            conn = self._take()
            self.counts["in_use"] += 1
            try:
                yield conn
            finally:
                self.counts["in_use"] -= 1
                self._give_back(conn)

        def flush(self):
            """Throw away every idle connection (after one turned out to be dead, the others likely are too)."""
            with self._lock:
                idle, self._idle = self._idle, []
            for conn, _ in idle:
                self._discard(conn)

        def get_stats(self) -> dict:
            with self._lock:
                idle = len(self._idle)
            return {**self.counts, "idle": idle}

        def close(self, timeout: float = 5.0):
            with self._lock:
                idle, self._idle = self._idle, []
            for conn, _ in idle:
                self._discard(conn)

    return SimplePool


def pg_pool():
    """Shared connection pool (also used by the LangGraph checkpointer)."""
    global _pg_pool
    if _pg_pool is None and DATABASE_URL:
        from psycopg.rows import dict_row

        _pg_pool = _make_pool_class()(
            DATABASE_URL,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "connect_timeout": 10,
                    # keep quiet connections alive and notice dead ones quickly
                    "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3},
            keep=int(os.getenv("ZOLA_DB_POOL_SIZE", "4")),
        )
        threading.Thread(target=_janitor, daemon=True, name="db-janitor").start()
    return _pg_pool


def end_stuck_sessions() -> list[str]:
    """Ends Zola's own database sessions that are stuck (open transaction left
    hanging, or a query running for minutes). They hold row locks that make
    every later save on the same rows wait. Returns a description of each."""
    if not DATABASE_URL:
        return []
    import psycopg

    ended = []
    with psycopg.connect(DATABASE_URL, autocommit=True, prepare_threshold=0, connect_timeout=10) as conn:
        rows = conn.execute(
            "SELECT pid, state, extract(epoch FROM now() - coalesce(state_change, query_start))::int AS secs "
            "FROM pg_stat_activity WHERE usename = current_user AND pid <> pg_backend_pid() "
            "AND datname = current_database() AND ("
            " (state LIKE 'idle in transaction%%' AND now() - state_change > interval '2 minutes')"
            " OR (state = 'active' AND now() - query_start > interval '3 minutes'))"
        ).fetchall()
        for pid, state, secs in rows:
            try:
                conn.execute("SELECT pg_terminate_backend(%s)", (pid,))
                ended.append(f"{state} for {secs // 60} min")
            except Exception as e:
                print(f"[Storage] Couldn't end stuck session {pid}: {e!r}")
    if ended:
        print(f"[Storage] Ended {len(ended)} stuck database session(s): {ended}")
    return ended


def _janitor():
    while True:
        try:
            end_stuck_sessions()
        except Exception as e:
            print(f"[Storage] Stuck-session check failed: {e!r}")
        time.sleep(600)


def db_diagnose() -> list[tuple[bool, str, str]]:
    """Plain-language database checks for /setup-check. Never shows the password."""
    from urllib.parse import urlparse

    rows = []
    u = urlparse(DATABASE_URL)
    host, port, user = u.hostname or "?", u.port or 5432, u.username or "?"
    kind = ("Session pooler" if port == 5432 else "Transaction pooler") if "pooler.supabase.com" in host else \
        "Direct connection" if host.endswith(".supabase.co") else "other"
    note = f"{host}, port {port}, user {user} ({kind})"
    if kind == "Direct connection":
        rows.append((False, "Database address", note + ". Render can't reach Supabase's direct address. "
                     "In Supabase, click Connect and copy the Session pooler string instead."))
    elif "pooler.supabase.com" in host and "." not in user:
        rows.append((False, "Database address", note + ". The pooler needs the user written as postgres.<project-ref>, "
                     "exactly as Supabase shows it."))
    else:
        rows.append((True, "Database address", note))

    import psycopg

    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=10, autocommit=True, prepare_threshold=0) as conn:
            conn.execute("SELECT 1")
        rows.append((True, "Fresh connection", "Supabase accepts new connections"))
    except Exception as e:
        text = str(e)
        if u.password:
            text = text.replace(u.password, "***")
        low = text.lower()
        if "circuit" in low or "too many authentication" in low:
            hint = ("Supabase is blocking logins after too many wrong-password attempts. Something still has the OLD "
                    "password, often an older Render service. Fix or suspend it, then wait 15-30 minutes.")
        elif "max client" in low or "maxclients" in low or "too many clients" in low or "remaining connection slots" in low:
            hint = ("Supabase's connection limit is full. Suspend other services that use this database "
                    "(old Render services), or switch to the Transaction pooler string (port 6543).")
        elif "password authentication failed" in low or "authentication" in low:
            hint = "Supabase rejected the password. Reset it in Supabase and update DATABASE_URL on Render."
        elif "timeout" in low or "unreachable" in low or "could not translate" in low:
            hint = "Render couldn't reach Supabase at all. Use the Session pooler string from Supabase's Connect button."
        elif "tenant" in low or "not found" in low:
            hint = "Supabase doesn't recognise the project. Copy the connection string again from Supabase's Connect button."
        else:
            hint = "Supabase refused the connection."
        rows.append((False, "Fresh connection", f"{hint} Supabase said: {text[:240]}"))

    if _pg_pool is not None:
        t0 = time.monotonic()
        try:
            with _pg_pool.connection() as conn:
                conn.execute("SELECT 1")
            rows.append((True, "Pool hand-off", f"works ({(time.monotonic() - t0) * 1000:.0f} ms)"))
        except Exception as e:
            rows.append((False, "Pool hand-off", f"fails ({type(e).__name__}: {str(e)[:160]})"))
        st = _pg_pool.get_stats()
        rows.append((st["errors"] == 0, "Connection pool",
                     f"{st['idle']} idle, {st['in_use']} in use, {st['opened']} opened, {st['reused']} reused, "
                     f"{st['discarded']} recycled, {st['errors']} failed since start"))
        try:
            ended = end_stuck_sessions()
            rows.append((True, "Stuck sessions", f"ended {len(ended)}: {', '.join(ended)}" if ended else "none"))
        except Exception as e:
            rows.append((False, "Stuck sessions", f"couldn't check ({type(e).__name__}: {str(e)[:120]})"))
    return rows


def is_connection_drop(e: Exception) -> bool:
    """The database link died under us (server closed it, SSL EOF, network blip) - safe to retry."""
    name = type(e).__name__
    text = str(e).lower()
    return name in ("OperationalError", "InterfaceError") and any(w in text for w in (
        "ssl", "eof", "connection", "server closed", "terminating", "consuming input failed", "broken pipe",
        "timeout", "could not receive", "the connection is lost"))


def retry_db(fn, *args, **kwargs):
    """Run fn once more on a fresh connection if the database link dropped."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        if not is_connection_drop(e):
            raise
        print(f"[Storage] Database connection dropped ({str(e)[:120]}); retrying on a fresh one")
        if _pg_pool is not None and hasattr(_pg_pool, "flush"):
            _pg_pool.flush()
        return fn(*args, **kwargs)


class _PostgresStore:
    def __init__(self, pool):
        from psycopg.types.json import Jsonb

        self._Jsonb = Jsonb
        self.pool = pool
        with self.pool.connection() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS zola_kv ("
                " key TEXT PRIMARY KEY, value JSONB NOT NULL,"
                " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )

    def get(self, key, default=None):
        return retry_db(self._get, key, default)

    def _get(self, key, default=None):
        with self.pool.connection() as conn:
            row = conn.execute("SELECT value FROM zola_kv WHERE key = %s", (key,)).fetchone()
        return row["value"] if row else copy.deepcopy(default)

    def set(self, key, value):
        return retry_db(self._set, key, value)

    def _set(self, key, value):
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO zola_kv (key, value, updated_at) VALUES (%s, %s, now()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (key, self._Jsonb(value)),
            )

    def delete(self, key):
        return retry_db(self._delete, key)

    def _delete(self, key):
        with self.pool.connection() as conn:
            conn.execute("DELETE FROM zola_kv WHERE key = %s", (key,))

    def keys(self, prefix):
        return retry_db(self._keys, prefix)

    def _keys(self, prefix):
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT key FROM zola_kv WHERE key LIKE %s ORDER BY key",
                (prefix.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%",),
            ).fetchall()
        return [r["key"] for r in rows]

    def update(self, key, default, fn):
        """Atomically load -> fn(value) mutates it -> save. Returns fn's result.
        If the link drops, the transaction never committed, so it's safe to run again on fresh data."""
        return retry_db(self._update, key, default, fn)

    def _update(self, key, default, fn):
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO zola_kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                    (key, self._Jsonb(default)),
                )
                row = conn.execute("SELECT value FROM zola_kv WHERE key = %s FOR UPDATE", (key,)).fetchone()
                value = row["value"]
                result = fn(value)
                conn.execute(
                    "UPDATE zola_kv SET value = %s, updated_at = now() WHERE key = %s",
                    (self._Jsonb(value), key),
                )
        return result


class _SqliteStore:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS zola_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL)"
        )
        self.conn.commit()

    def get(self, key, default=None):
        with self.lock:
            row = self.conn.execute("SELECT value FROM zola_kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else copy.deepcopy(default)

    def set(self, key, value):
        with self.lock:
            self.conn.execute(
                "INSERT INTO zola_kv (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, json.dumps(value), time.time()),
            )
            self.conn.commit()

    def delete(self, key):
        with self.lock:
            self.conn.execute("DELETE FROM zola_kv WHERE key = ?", (key,))
            self.conn.commit()

    def keys(self, prefix):
        with self.lock:
            rows = self.conn.execute(
                "SELECT key FROM zola_kv WHERE substr(key, 1, ?) = ? ORDER BY key", (len(prefix), prefix)
            ).fetchall()
        return [r[0] for r in rows]

    def update(self, key, default, fn):
        with self.lock:
            value = self.get(key, default)
            result = fn(value)
            self.set(key, value)
        return result


def _make_store():
    if DATABASE_URL:
        print("[Storage] Using Postgres.")
        return _PostgresStore(pg_pool())
    path = os.getenv("ZOLA_SQLITE_PATH", "zola_local.sqlite")
    print(f"[Storage] DATABASE_URL not set - using local SQLite file {path}.")
    return _SqliteStore(path)


store = _make_store()


# ------------------------------------------------------------------ helpers
def get_user(email: str) -> dict:
    return store.get(f"user:{email}", {}) or {}


def update_user(email: str, fn: Callable[[dict], Any]):
    return store.update(f"user:{email}", {"email": email, "created_at": time.time()}, fn)


def user_settings(email: str, user: dict | None = None) -> dict:
    from zola_config import DEFAULT_SETTINGS

    saved = (user if user is not None else get_user(email)).get("settings") or {}
    return {**DEFAULT_SETTINGS, **saved}


def save_settings(email: str, changes: dict) -> dict:
    def _upd(u):
        u["settings"] = {**(u.get("settings") or {}), **changes}

    update_user(email, _upd)
    return user_settings(email)


def all_user_emails() -> list[str]:
    return [k.split(":", 1)[1] for k in store.keys("user:")]


def get_token(email: str) -> dict | None:
    return store.get(f"token:{email}")


def save_token(email: str, token: dict):
    old = get_token(email) or {}
    # Google only returns a refresh_token on first consent - never lose it.
    if not token.get("refresh_token") and old.get("refresh_token"):
        token["refresh_token"] = old["refresh_token"]
    store.set(f"token:{email}", token)


MAIN_CHAT_TITLE = "Zola"


def main_chat_id(email: str) -> str:
    """The one continuous chat with Zola - like a contact you message. Everything lands here unless
    the user starts a separate chat on purpose. Same id every time for the same user."""
    import hashlib

    return "c" + hashlib.sha1(f"main:{email}".encode()).hexdigest()[:16]


def touch_chat(email: str, chat_id: str, title: str) -> dict:
    """Create the chat entry if new (with this title), or bump its updated time."""
    import re

    now = time.time()
    main = chat_id == main_chat_id(email)
    if main:
        title = MAIN_CHAT_TITLE

    def _upd(chats):
        for c in chats:
            if c["id"] == chat_id:
                c["updated_at"] = now
                if main:
                    c["title"], c["main"] = MAIN_CHAT_TITLE, True
                return c
        clean = re.sub(r"\s+", " ", title or "New chat").strip()
        c = {"id": chat_id, "title": (clean[:60] + "…") if len(clean) > 60 else clean, "created_at": now, "updated_at": now}
        if main:
            c["main"] = True
        chats.append(c)
        return c

    return store.update(f"chats:{email}", [], _upd)


def add_notification(email: str, title: str, body: str, kind: str = "info", link: str = ""):
    note = {
        "id": f"n{time.time_ns()}",
        "title": title,
        "body": body,
        "kind": kind,
        "link": link,
        "created_at": time.time(),
        "read": False,
    }

    def _add(items):
        items.append(note)
        del items[:-100]  # keep the newest 100

    store.update(f"notifs:{email}", [], _add)
    return note


def get_notification(email: str, note_id: str) -> dict | None:
    return next((n for n in (store.get(f"notifs:{email}", []) or []) if n.get("id") == note_id), None)


def migrate_legacy_files():
    """One-time import of the old database.json + tokens/ folder (local copies only)."""
    if store.get("meta:legacy_migrated"):
        return
    imported = 0
    try:
        legacy = {}
        if os.path.exists("database.json"):
            with open("database.json") as f:
                legacy = json.load(f)
        if os.path.isdir("tokens"):
            for name in os.listdir("tokens"):
                if not name.endswith(".json"):
                    continue
                email = name[:-5]
                with open(os.path.join("tokens", name)) as f:
                    save_token(email, json.load(f))
                info = (legacy.get("users") or {}).get(email, {})
                update_user(email, lambda u: u.update({"name": info.get("name", u.get("name", ""))}))
                rems = (legacy.get("reminders") or {}).get(email)
                if rems:
                    store.set(f"reminders:{email}", rems)
                imported += 1
    except Exception as e:
        print(f"[Storage] Legacy import skipped: {e}")
    store.set("meta:legacy_migrated", {"at": time.time(), "users": imported})
    if imported:
        print(f"[Storage] Imported {imported} user(s) from the old tokens/ folder.")


# ---------------------------------------------------------------- memory use (Render restarts a service that runs out)
def memory_mb() -> tuple[int, int]:
    """(now, peak) memory this server process is using, in MB. (0, 0) where it can't be read."""
    try:
        with open("/proc/self/status") as fh:
            vals = dict(line.split(":", 1) for line in fh if line.startswith(("VmRSS", "VmHWM")))
        return int(vals["VmRSS"].split()[0]) // 1024, int(vals["VmHWM"].split()[0]) // 1024
    except Exception:
        return 0, 0
