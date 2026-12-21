import os
import sqlite3
import threading

DB_PATH = os.path.join(os.path.dirname(__file__), "data.db")
_lock = threading.Lock()


def _conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock:
        conn = _conn()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            api_id TEXT DEFAULT '',
            api_hash TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            session TEXT DEFAULT '',
            me_name TEXT DEFAULT '',
            message TEXT DEFAULT '',
            interval REAL DEFAULT 10,
            running INTEGER DEFAULT 0,
            sent INTEGER DEFAULT 0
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


def _ensure_row(user_id):
    with _lock:
        conn = _conn()
        conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        conn.commit()
        conn.close()


# ---------- доступ ----------

def is_allowed(user_id, admin_id):
    if int(user_id) == int(admin_id):
        return True
    conn = _conn()
    row = conn.execute("SELECT 1 FROM users WHERE user_id=?", (int(user_id),)).fetchone()
    conn.close()
    return row is not None


def grant(user_id):
    _ensure_row(int(user_id))


def revoke(user_id):
    with _lock:
        conn = _conn()
        conn.execute("DELETE FROM users WHERE user_id=? AND user_id!=?", (int(user_id), int(user_id)))
        conn.commit()
        conn.close()


# ---------- аккаунт / настройки ----------

def get_user(user_id):
    _ensure_row(user_id)
    conn = _conn()
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (int(user_id),)).fetchone()
    conn.close()
    return dict(row) if row else None


def save_account(user_id, api_id="", api_hash="", phone="", session="", me_name=None):
    _ensure_row(user_id)
    with _lock:
        conn = _conn()
        conn.execute(
            """UPDATE users SET api_id=?, api_hash=?, phone=?,
               session=CASE WHEN ?='' THEN session ELSE ? END,
               me_name=CASE WHEN ?='' THEN me_name ELSE ? END
               WHERE user_id=?""",
            (api_id, api_hash, phone,
             session, session,
             "" if me_name is None else me_name, "" if me_name is None else me_name,
             int(user_id)))
        conn.commit()
        conn.close()


def set_message(user_id, text):
    _ensure_row(user_id)
    with _lock:
        conn = _conn()
        conn.execute("UPDATE users SET message=? WHERE user_id=?", (text, int(user_id)))
        conn.commit()
        conn.close()


def set_interval(user_id, value):
    _ensure_row(user_id)
    with _lock:
        conn = _conn()
        conn.execute("UPDATE users SET interval=? WHERE user_id=?", (value, int(user_id)))
        conn.commit()
        conn.close()


def set_running(user_id, running):
    _ensure_row(user_id)
    with _lock:
        conn = _conn()
        conn.execute("UPDATE users SET running=?, sent=sent WHERE user_id=?",
                     (1 if running else 0, int(user_id)))
        conn.commit()
        conn.close()


def add_sent(user_id, n=1):
    with _lock:
        conn = _conn()
        conn.execute("UPDATE users SET sent=sent+? WHERE user_id=?", (n, int(user_id)))
        conn.commit()
        conn.close()


def reset_sent(user_id):
    with _lock:
        conn = _conn()
        conn.execute("UPDATE users SET sent=0 WHERE user_id=?", (int(user_id),))
        conn.commit()
        conn.close()


# ---------- чаты ----------

def replace_chats(user_id, chats):
    """chats: список (chat_id, title); старое выделение не сохраняем."""
    with _lock:
        conn = _conn()
        conn.execute("DELETE FROM chats WHERE user_id=?", (int(user_id),))
        conn.executemany(
            "INSERT OR REPLACE INTO chats (user_id, chat_id, title, selected) VALUES (?,?,?,0)",
            [(int(user_id), str(cid), t) for cid, t in chats])
        conn.commit()
        conn.close()


def get_chats(user_id):
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM chats WHERE user_id=? ORDER BY selected DESC, title LIMIT 200",
        (int(user_id),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def toggle_chat(user_id, chat_id):
    with _lock:
        conn = _conn()
        conn.execute(
            "UPDATE chats SET selected=1-selected WHERE user_id=? AND chat_id=?",
            (int(user_id), str(chat_id)))
        conn.commit()
        conn.close()


def clear_selection(user_id):
    with _lock:
        conn = _conn()
        conn.execute("UPDATE chats SET selected=0 WHERE user_id=?", (int(user_id),))
        conn.commit()
        conn.close()


def get_selected_chats(user_id):
    conn = _conn()
    rows = conn.execute(
        "SELECT chat_id, title FROM chats WHERE user_id=? AND selected=1",
        (int(user_id),)).fetchall()
    conn.close()
    return [(r["chat_id"], r["title"]) for r in rows]


init_db()
