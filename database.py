"""SQLite storage: per-user accounts, chats, settings and access list."""
import os
import sqlite3
import threading

DB_PATH = os.environ.get("MAILER_DB_PATH",
                         os.path.join(os.path.dirname(__file__), "mailer.db"))
_lock = threading.RLock()


def _conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock:
        conn = _conn()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS access (
            user_id INTEGER PRIMARY KEY,
            name TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS accounts (
            user_id INTEGER PRIMARY KEY,
            api_id TEXT,
            api_hash TEXT,
            phone TEXT,
            session TEXT,
            me_name TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (
            user_id INTEGER,
            key TEXT,
            value TEXT,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE IF NOT EXISTS chats (
            user_id INTEGER,
            chat_id TEXT,
            title TEXT,
            selected INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, chat_id)
        );
        """)
        conn.commit()
        conn.close()


# ---------- access ----------

def has_access(user_id: int) -> bool:
    conn = _conn()
    row = conn.execute("SELECT 1 FROM access WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return row is not None


def grant_access(user_id: int, name: str = ""):
    with _lock:
        conn = _conn()
        conn.execute(
            "INSERT OR IGNORE INTO access (user_id, name) VALUES (?,?)",
            (user_id, name))
        conn.commit()
        conn.close()


def revoke_access(user_id: int) -> bool:
    with _lock:
        conn = _conn()
        cur = conn.execute("DELETE FROM access WHERE user_id=?", (user_id,))
        conn.commit()
        conn.close()
    return cur.rowcount > 0


def list_access() -> list:
    conn = _conn()
    rows = conn.execute("SELECT * FROM access ORDER BY user_id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_access_name(user_id: int, name: str):
    with _lock:
        conn = _conn()
        conn.execute("UPDATE access SET name=? WHERE user_id=?", (name, user_id))
        conn.commit()
        conn.close()


# ---------- account ----------

def get_account(user_id: int):
    conn = _conn()
    row = conn.execute("SELECT * FROM accounts WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def save_account(user_id: int, api_id: str, api_hash: str, phone: str,
                 session: str = "", me_name: str = ""):
    with _lock:
        conn = _conn()
        conn.execute(
            """INSERT INTO accounts (user_id, api_id, api_hash, phone, session, me_name)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET api_id=?, api_hash=?, phone=?,
                   session=?, me_name=?""",
            (user_id, api_id, api_hash, phone, session, me_name,
             api_id, api_hash, phone, session, me_name))
        conn.commit()
        conn.close()


# ---------- settings ----------

def get_setting(user_id: int, key: str, default: str = "") -> str:
    conn = _conn()
    row = conn.execute("SELECT value FROM settings WHERE user_id=? AND key=?",
                       (user_id, key)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(user_id: int, key: str, value: str):
    with _lock:
        conn = _conn()
        conn.execute(
            """INSERT INTO settings (user_id, key, value) VALUES (?,?,?)
               ON CONFLICT(user_id, key) DO UPDATE SET value=?""",
            (user_id, key, value, value))
        conn.commit()
        conn.close()


# ---------- chats ----------

def replace_chats(user_id: int, chats: list):
    """chats: list of (chat_id, title). Wipes previous selection."""
    with _lock:
        conn = _conn()
        conn.execute("DELETE FROM chats WHERE user_id=?", (user_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO chats (user_id, chat_id, title, selected) VALUES (?,?,?,0)",
            [(user_id, str(cid), title) for cid, title in chats])
        conn.commit()
        conn.close()


def get_chats(user_id: int) -> list:
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM chats WHERE user_id=? ORDER BY title", (user_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def toggle_chat(user_id: int, chat_id: str):
    with _lock:
        conn = _conn()
        conn.execute(
            "UPDATE chats SET selected = 1 - selected WHERE user_id=? AND chat_id=?",
            (user_id, str(chat_id)))
        conn.commit()
        conn.close()


def get_selected_chats(user_id: int) -> list:
    conn = _conn()
    rows = conn.execute(
        "SELECT chat_id, title FROM chats WHERE user_id=? AND selected=1 ORDER BY title",
        (user_id,)).fetchall()
    conn.close()
    return [(r["chat_id"], r["title"]) for r in rows]


init_db()
