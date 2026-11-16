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
import json
import os
import sqlite3
import threading
import time
from typing import Any, Callable

from zola_config import DATABASE_URL

_pg_pool = None


def pg_pool():
    """Shared psycopg connection pool (also used by the LangGraph checkpointer)."""
    global _pg_pool
    if _pg_pool is None and DATABASE_URL:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        _pg_pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=1,
            max_size=int(os.getenv("ZOLA_DB_POOL_SIZE", "8")),
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            check=ConnectionPool.check_connection,
            open=True,
        )
    return _pg_pool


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
        with self.pool.connection() as conn:
            row = conn.execute("SELECT value FROM zola_kv WHERE key = %s", (key,)).fetchone()
        return row["value"] if row else copy.deepcopy(default)

    def set(self, key, value):
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO zola_kv (key, value, updated_at) VALUES (%s, %s, now()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (key, self._Jsonb(value)),
            )

    def delete(self, key):
        with self.pool.connection() as conn:
            conn.execute("DELETE FROM zola_kv WHERE key = %s", (key,))

    def keys(self, prefix):
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT key FROM zola_kv WHERE key LIKE %s ORDER BY key",
                (prefix.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%",),
            ).fetchall()
        return [r["key"] for r in rows]

    def update(self, key, default, fn):
        """Atomically load -> fn(value) mutates it -> save. Returns fn's result."""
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


def touch_chat(email: str, chat_id: str, title: str) -> dict:
    """Create the chat entry if new (with this title), or bump its updated time."""
    import re

    now = time.time()

    def _upd(chats):
        for c in chats:
            if c["id"] == chat_id:
                c["updated_at"] = now
                return c
        clean = re.sub(r"\s+", " ", title or "New chat").strip()
        c = {"id": chat_id, "title": (clean[:60] + "…") if len(clean) > 60 else clean, "created_at": now, "updated_at": now}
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
