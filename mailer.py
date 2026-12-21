"""Telethon user accounts + per-user mailing loops (async)."""
import asyncio
import logging

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (SessionPasswordNeededError, PhoneCodeInvalidError,
                              CodeInvalidError, FloodWaitError)

import database as db

log = logging.getLogger("mailer")


class UserMailer:
    """One instance per bot user: owns a Telethon client and a mailing loop."""

    def __init__(self, user_id: int):
        self.user_id = user_id
        self.client = None          # authorized client (from stored session)
        self.login_client = None    # temporary client during login flow
        self.login_phone = None
        self.running = False
        self.sent_count = 0
        self.last_error = ""
        self._stop = asyncio.Event()
        self._task = None

    # ---------- login flow ----------

    async def start_login(self, api_id: int, api_hash: str, phone: str):
        """Begin login: send the confirmation code to the user's phone."""
        if self.login_client:
            try:
                await self.login_client.disconnect()
            except Exception:
                pass
            self.login_client = None
        self.login_client = TelegramClient(
            StringSession(), api_id=api_id, api_hash=api_hash,
            device_model="tg-mailer", system_version="1.0", lang_code="ru")
        await self.login_client.connect()
        await self.login_client.send_code_request(phone)
        self.login_phone = phone
        db.save_account(self.user_id, str(api_id), api_hash, phone, "", "")
        return True

    async def confirm_login(self, code: str = None, password: str = None) -> dict:
        """Finish login. Returns {"ok": True} / {"need_password": True} / {"error": ...}."""
        if not self.login_client:
            return {"error": "Сначала запросите код (кнопка «Добавить аккаунт»)"}
        try:
            if password:
                await self.login_client.sign_in(phone=self.login_phone,
                                                password=password)
            else:
                await self.login_client.sign_in(phone=self.login_phone, code=code)
        except SessionPasswordNeededError:
            return {"need_password": True}
        except (PhoneCodeInvalidError, CodeInvalidError):
            return {"error": "❌ Неверный код. Попробуйте ещё раз."}
        except Exception as e:
            return {"error": f"❌ {e}"}

        me = await self.login_client.get_me()
        name = (f"{me.first_name or ''} {me.last_name or ''}").strip() or str(me.id)
        session_str = self.login_client.session.save()
        acc = db.get_account(self.user_id) or {}
        db.save_account(self.user_id, acc.get("api_id", ""), acc.get("api_hash", ""),
                        self.login_phone or "", session_str, name)
        try:
            await self.login_client.disconnect()
        except Exception:
            pass
        self.login_client = None
        await self._load_client()
        return {"ok": True, "name": name}

    # ---------- client management ----------

    async def _load_client(self):
        self.client = None
        acc = db.get_account(self.user_id)
        if not acc or not acc.get("session") or not acc.get("api_id"):
            return None
        try:
            client = TelegramClient(
                StringSession(acc["session"]),
                api_id=int(acc["api_id"]), api_hash=acc["api_hash"],
                device_model="tg-mailer", system_version="1.0", lang_code="ru")
            client.parse_mode = None  # send user text as-is, no markdown
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                return None
            self.client = client
            return client
        except Exception as e:
            log.error("user %s: client load error: %s", self.user_id, e)
            return None

    async def get_client(self):
        if self.client and self.client.is_connected():
            return self.client
        return await self._load_client()

    async def is_logged_in(self) -> bool:
        return bool(await self.get_client())

    async def logout(self):
        await self.stop()
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass
        self.client = None
        # wait for the loop to finish before it touches a dead client
        if self._task and not self._task.done():
            self._stop.set()
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=5)
            except Exception:
                pass
        db.save_account(self.user_id, "", "", "", "", "")
        db.replace_chats(self.user_id, [])

    # ---------- chats ----------

    async def refresh_chats(self) -> dict:
        client = await self.get_client()
        if not client:
            return {"error": "Сначала подключите аккаунт (кнопка «Добавить аккаунт»)."}
        chats = []
        try:
            async for d in client.iter_dialogs(limit=300):
                if d.is_group or d.is_channel or d.is_user:
                    chats.append((str(d.id), d.name or str(d.id)))
        except Exception as e:
            return {"error": f"Не удалось получить список чатов: {e}"}
        db.replace_chats(self.user_id, chats)
        return {"ok": True, "count": len(chats)}

    # ---------- mailing ----------

    async def start(self) -> dict:
        if self.running:
            return {"error": "Рассылка уже запущена"}
        client = await self.get_client()
        if not client:
            return {"error": "Сначала подключите аккаунт."}
        if not db.get_selected_chats(self.user_id):
            return {"error": "Не выбран ни один чат для рассылки."}
        if not db.get_setting(self.user_id, "message"):
            return {"error": "Не задано сообщение для рассылки."}
        self._stop = asyncio.Event()
        self.running = True
        self.sent_count = 0
        self.last_error = ""
        self._task = asyncio.create_task(self._loop())
        return {"ok": True}

    async def stop(self) -> dict:
        self._stop.set()
        self.running = False
        return {"ok": True}

    async def _interruptible_sleep(self, seconds: float):
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _loop(self):
        try:
            while not self._stop.is_set():
                try:
                    interval_min = float(db.get_setting(self.user_id, "interval", "5") or 5)
                except ValueError:
                    interval_min = 5.0
                interval_sec = max(interval_min, 0.1) * 60
                message = db.get_setting(self.user_id, "message")
                for chat_id, title in db.get_selected_chats(self.user_id):
                    if self._stop.is_set():
                        break
                    try:
                        await self.client.send_message(int(chat_id), message)
                        self.sent_count += 1
                    except FloodWaitError as e:
                        self.last_error = f"Telegram просит подождать {e.seconds} сек."
                        await self._interruptible_sleep(e.seconds)
                    except Exception as e:
                        self.last_error = str(e)
                        log.error("user %s: send to %s failed: %s",
                                  self.user_id, title, e)
                    # pause between messages (also between rounds)
                    await self._interruptible_sleep(interval_sec)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.last_error = str(e)
            log.exception("user %s: mailing loop crashed", self.user_id)
        finally:
            self.running = False


class MailerManager:
    """Holds one UserMailer per bot user."""

    def __init__(self):
        self.users = {}

    def get(self, user_id: int) -> UserMailer:
        if user_id not in self.users:
            self.users[user_id] = UserMailer(user_id)
        return self.users[user_id]


manager = MailerManager()
