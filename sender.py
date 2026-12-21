"""Рабочие потоки рассылки: один Telethon-клиент на аккаунт пользователя."""
import threading
import logging
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError

import database as db

log = logging.getLogger("sender")


class SenderManager:
    def __init__(self):
        self.workers = {}  # user_id -> _Worker
        self.lock = threading.Lock()

    def start(self, user_id):
        user = db.get_user(user_id)
        if not user or not user.get("session"):
            return False, "Аккаунт не добавлен"
        if not db.get_selected_chats(user_id):
            return False, "Не выбран ни один чат"
        if not user.get("message"):
            return False, "Не задан текст сообщения"
        with self.lock:
            if user_id in self.workers and self.workers[user_id].is_alive():
                return False, "Рассылка уже запущена"
            w = _Worker(user_id)
            self.workers[user_id] = w
            w.start()
        db.set_running(user_id, True)
        return True, "Запущено"

    def stop(self, user_id):
        with self.lock:
            w = self.workers.get(user_id)
        if w:
            w.stop()
        db.set_running(user_id, False)
        return True, "Остановлено"

    def stop_all(self):
        with self.lock:
            ws = list(self.workers.values())
        for w in ws:
            w.stop()

    def is_running(self, user_id):
        with self.lock:
            w = self.workers.get(user_id)
        return bool(w and w.is_alive() and not w.stopped)


class _Worker(threading.Thread):
    def __init__(self, user_id):
        super().__init__(daemon=True)
        self.user_id = user_id
        self.stopped = False
        self._stop_event = threading.Event()

    def stop(self):
        self.stopped = True
        self._stop_event.set()

    def run(self):
        user = db.get_user(self.user_id)
        client = TelegramClient(
            StringSession(user["session"]),
            api_id=int(user["api_id"]),
            api_hash=user["api_hash"])
        try:
            client.connect()
            while not self._stop_event.is_set():
                user = db.get_user(self.user_id)
                msg = user.get("message")
                interval = max(float(user.get("interval") or 10), 1.0)
                if not msg:
                    break
                for chat_id, title in db.get_selected_chats(self.user_id):
                    if self._stop_event.is_set():
                        break
                    try:
                        client.send_message(int(chat_id), msg)
                        db.add_sent(self.user_id)
                        log.info("user %s -> %s", self.user_id, title)
                    except FloodWaitError as e:
                        log.warning("FloodWait %s sec (user %s)", e.seconds, self.user_id)
                        self._stop_event.wait(e.seconds + 1)
                    except Exception as e:
                        log.error("send error user %s: %s", self.user_id, e)
                        self._stop_event.wait(2)
                    else:
                        self._stop_event.wait(interval)
        except Exception as e:
            log.error("worker user %s: %s", self.user_id, e)
        finally:
            try:
                client.disconnect()
            except Exception:
                pass
            self.stopped = True
            db.set_running(self.user_id, False)


manager = SenderManager()
