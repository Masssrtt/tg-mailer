"""Telegram bot interface: main menu with 4 buttons, account login FSM,
chat selection, message and interval settings, admin access control."""
import math
import os

from aiogram import BaseMiddleware, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           Message)

import database as db
from mailer import manager

router = Router()

ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",")
             if x}
PAGE_SIZE = 8


# ---------------- access control ----------------

class AccessMiddleware(BaseMiddleware):
    """Without access (granted by admin) the bot is unusable."""

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        if user.id in ADMIN_IDS or db.has_access(user.id):
            return await handler(event, data)
        if isinstance(event, Message):
            await event.answer(
                "⛔ У вас нет доступа к этому боту.\n\n"
                "Попросите администратора выдать вам доступ.")
        elif isinstance(event, CallbackQuery):
            await event.answer("⛔ Нет доступа", show_alert=True)
        return None


# ---------------- FSM states ----------------

class LoginSG(StatesGroup):
    api_id = State()
    api_hash = State()
    phone = State()
    code = State()
    password = State()


class MessageSG(StatesGroup):
    text = State()


class IntervalSG(StatesGroup):
    value = State()


class GrantSG(StatesGroup):
    user_id = State()


class RevokeSG(StatesGroup):
    user_id = State()


# ---------------- keyboards / texts ----------------

def cancel_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data="fsm:cancel")]])


async def main_menu(user_id: int):
    m = manager.get(user_id)
    acc = db.get_account(user_id)
    logged = await m.is_logged_in()

    msg = db.get_setting(user_id, "message")
    msg_preview = msg if len(msg) <= 80 else msg[:80] + "…"
    interval = db.get_setting(user_id, "interval", "5")

    parts = ["🤖 Бот для рассылки", ""]
    if logged and acc:
        parts.append(f"👤 Аккаунт: {acc.get('me_name') or 'подключён'}")
    else:
        parts.append("👤 Аккаунт: не подключён")
    parts.append(f"💬 Выбрано чатов: {len(db.get_selected_chats(user_id))}")
    parts.append(f"✉️ Сообщение: {msg_preview or 'не задано'}")
    parts.append(f"⏱ Интервал: {interval} мин.")
    if m.running:
        parts.append("")
        parts.append(f"▶️ Рассылка запущена. Отправлено: {m.sent_count}")
    if m.last_error:
        parts.append(f"⚠️ Последняя ошибка: {m.last_error[:200]}")

    rows = [
        [InlineKeyboardButton(text="➕ Добавить аккаунт", callback_data="acc")],
        [InlineKeyboardButton(text="💬 Чаты для рассылки", callback_data="chats:0")],
        [InlineKeyboardButton(text="✉️ Сообщение для рассылки", callback_data="msg:set")],
        [InlineKeyboardButton(text="⏱ Интервал между сообщениями",
                              callback_data="interval:set")],
    ]
    if m.running:
        rows.append([InlineKeyboardButton(text="⏹ Остановить рассылку",
                                          callback_data="run:stop")])
    else:
        rows.append([InlineKeyboardButton(text="▶️ Запустить рассылку",
                                          callback_data="run:start")])
    if user_id in ADMIN_IDS:
        rows.append([InlineKeyboardButton(text="👑 Доступ", callback_data="adm")])

    return "\n".join(parts), InlineKeyboardMarkup(inline_keyboard=rows)


async def edit_menu(cb: CallbackQuery, state: FSMContext = None):
    if state:
        await state.clear()
    text, kb = await main_menu(cb.from_user.id)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass  # message not modified
    await cb.answer()


# ---------------- common ----------------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user = message.from_user
    if db.has_access(user.id):
        db.update_access_name(user.id, user.full_name or "")
    text, kb = await main_menu(user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery, state: FSMContext):
    await edit_menu(cb, state)


@router.callback_query(F.data == "fsm:cancel")
async def cb_fsm_cancel(cb: CallbackQuery, state: FSMContext):
    await edit_menu(cb, state)


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()


# ---------------- 1. Добавить аккаунт ----------------

@router.callback_query(F.data == "acc")
async def cb_account(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = cb.from_user.id
    acc = db.get_account(user_id)
    logged = await manager.get(user_id).is_logged_in()
    if logged and acc:
        text = (f"👤 Аккаунт: {acc.get('me_name') or 'подключён'}\n"
                f"📱 Телефон: {acc.get('phone')}\n\nСессия активна.")
        rows = [[InlineKeyboardButton(text="🚪 Отключить аккаунт",
                                       callback_data="acc:logout")]]
    else:
        text = ("👤 Аккаунт не подключён.\n\n"
                "Для подключения нужны api_id и api_hash:\n"
                "1. Зайдите на https://my.telegram.org\n"
                "2. API development tools → создайте приложение\n"
                "3. Скопируйте api_id и api_hash")
        rows = []
    rows.append([InlineKeyboardButton(text="🔑 Подключить аккаунт",
                                       callback_data="acc:login")])
    rows.append([InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")])
    await cb.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()


@router.callback_query(F.data == "acc:login")
async def cb_login(cb: CallbackQuery, state: FSMContext):
    await state.set_state(LoginSG.api_id)
    await cb.message.edit_text(
        "🔑 Подключение аккаунта, шаг 1 из 4.\n\n"
        "Отправьте api_id (число с my.telegram.org):",
        reply_markup=cancel_kb())
    await cb.answer()


@router.message(StateFilter(LoginSG.api_id))
async def st_api_id(message: Message, state: FSMContext):
    t = (message.text or "").strip()
    if not t.isdigit():
        return await message.answer("api_id — это число. Попробуйте ещё раз:")
    await state.update_data(api_id=t)
    await state.set_state(LoginSG.api_hash)
    await message.answer("🔑 Шаг 2 из 4.\n\nОтправьте api_hash:",
                         reply_markup=cancel_kb())


@router.message(StateFilter(LoginSG.api_hash))
async def st_api_hash(message: Message, state: FSMContext):
    t = (message.text or "").strip()
    if not t or len(t) < 8:
        return await message.answer("Похоже, это не api_hash. Отправьте строку вида "
                                    "a1b2c3… :")
    await state.update_data(api_hash=t)
    await state.set_state(LoginSG.phone)
    await message.answer("📱 Шаг 3 из 4.\n\nОтправьте номер телефона в формате +380…:",
                         reply_markup=cancel_kb())


@router.message(StateFilter(LoginSG.phone))
async def st_phone(message: Message, state: FSMContext):
    phone = (message.text or "").strip()
    digits = "".join(c for c in phone if c.isdigit())
    if len(digits) < 7 or not phone.startswith("+"):
        return await message.answer("Нужен номер в формате +380… Попробуйте ещё раз:")
    data = await state.get_data()
    try:
        await manager.get(message.from_user.id).start_login(
            int(data["api_id"]), data["api_hash"], phone)
    except Exception as e:
        await state.clear()
        text, kb = await main_menu(message.from_user.id)
        return await message.answer(f"❌ Не получилось: {e}", reply_markup=kb)
    await state.update_data(phone=phone)
    await state.set_state(LoginSG.code)
    await message.answer(
        f"📩 Шаг 4 из 4.\n\nКод отправлен в Telegram на {phone}. "
        "Отправьте его сюда:", reply_markup=cancel_kb())


@router.message(StateFilter(LoginSG.code))
async def st_code(message: Message, state: FSMContext):
    code = "".join(c for c in (message.text or "") if c.isdigit())
    if not code:
        return await message.answer("Код состоит из цифр. Отправьте код:")
    m = manager.get(message.from_user.id)
    res = await m.confirm_login(code=code)
    if res.get("need_password"):
        await state.set_state(LoginSG.password)
        return await message.answer(
            "🔒 У аккаунта включена двухэтапная аутентификация.\n"
            "Отправьте облачный пароль:", reply_markup=cancel_kb())
    if res.get("error"):
        return await message.answer(res["error"])
    await state.clear()
    text, kb = await main_menu(message.from_user.id)
    await message.answer(f"✅ Аккаунт подключён: {res.get('name', '')}\n\n{text}",
                         reply_markup=kb)


@router.message(StateFilter(LoginSG.password))
async def st_password(message: Message, state: FSMContext):
    password = (message.text or "").strip()
    if not password:
        return await message.answer("Отправьте пароль (не пустой):")
    m = manager.get(message.from_user.id)
    res = await m.confirm_login(password=password)
    if res.get("error"):
        return await message.answer(res["error"])
    await state.clear()
    text, kb = await main_menu(message.from_user.id)
    await message.answer(f"✅ Аккаунт подключён: {res.get('name', '')}\n\n{text}",
                         reply_markup=kb)


@router.callback_query(F.data == "acc:logout")
async def cb_logout(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await manager.get(cb.from_user.id).logout()
    await edit_menu(cb)
    await cb.message.answer("🚪 Аккаунт отключён.")


# ---------------- 2. Чаты для рассылки ----------------

async def chats_page(user_id: int, page: int):
    chats = db.get_chats(user_id)
    if not chats:
        text = ("💬 Чаты для рассылки.\n\nСписок пуст. Нажмите «Обновить список» — "
                "бот загрузит чаты из вашего аккаунта.")
        return text, InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Обновить список", callback_data="chats:refresh")],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")]])

    pages = math.ceil(len(chats) / PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = chats[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]

    rows = []
    for c in chunk:
        mark = "✅" if c["selected"] else "▫️"
        title = (c["title"] or c["chat_id"])[:40]
        rows.append([InlineKeyboardButton(
            text=f"{mark} {title}",
            callback_data=f"chat:{c['chat_id']}:{page}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"chats:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"chats:{page + 1}"))
    rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔄 Обновить список",
                                      callback_data="chats:refresh")])
    rows.append([InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")])

    selected = sum(1 for c in chats if c["selected"])
    text = ("💬 Чаты для рассылки.\n"
            f"Отмечено: {selected} из {len(chats)}.\n\n"
            "Нажмите на чат, чтобы отметить его или снять отметку.")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("chats:"))
async def cb_chats(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    payload = cb.data.split(":", 1)[1]
    if payload == "refresh":
        await cb.answer("⏳ Загружаю список чатов…")
        res = await manager.get(cb.from_user.id).refresh_chats()
        if res.get("error"):
            await cb.message.answer(res["error"])
            return
        page = 0
    else:
        page = int(payload) if payload.isdigit() else 0
        await cb.answer()
    text, kb = await chats_page(cb.from_user.id, page)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("chat:"))
async def cb_chat_toggle(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, chat_id, page = cb.data.split(":", 2)
    db.toggle_chat(cb.from_user.id, chat_id)
    chats = {c["chat_id"]: c for c in db.get_chats(cb.from_user.id)}
    selected = bool(chats.get(chat_id, {}).get("selected"))
    await cb.answer("✅ Отмечено" if selected else "Отметка снята")
    text, kb = await chats_page(cb.from_user.id, int(page) if page.isdigit() else 0)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass


# ---------------- 3. Сообщение ----------------

@router.callback_query(F.data == "msg:set")
async def cb_msg_set(cb: CallbackQuery, state: FSMContext):
    await state.set_state(MessageSG.text)
    cur = db.get_setting(cb.from_user.id, "message")
    cur_text = f"\n\nТекущее сообщение:\n{cur[:500]}" if cur else ""
    await cb.message.edit_text(
        "✉️ Отправьте текст сообщения для рассылки "
        "(только текст, без фото и файлов):" + cur_text,
        reply_markup=cancel_kb())
    await cb.answer()


@router.message(StateFilter(MessageSG.text))
async def st_msg_text(message: Message, state: FSMContext):
    if not message.text:
        return await message.answer("Отправьте именно текст (без фото и файлов):")
    if len(message.text) > 4000:
        return await message.answer("Сообщение слишком длинное (макс. 4000 символов). "
                                    "Отправьте короче:")
    db.set_setting(message.from_user.id, "message", message.text)
    await state.clear()
    await message.answer("✅ Сообщение сохранено.")
    text, kb = await main_menu(message.from_user.id)
    await message.answer(text, reply_markup=kb)


# ---------------- 4. Интервал ----------------

@router.callback_query(F.data == "interval:set")
async def cb_interval_set(cb: CallbackQuery, state: FSMContext):
    await state.set_state(IntervalSG.value)
    cur = db.get_setting(cb.from_user.id, "interval", "5")
    await cb.message.edit_text(
        f"⏱ Текущий интервал: {cur} мин.\n\n"
        "Отправьте новый интервал в минутах (например 5 или 2.5).\n"
        "Это пауза между отправками сообщений.",
        reply_markup=cancel_kb())
    await cb.answer()


@router.message(StateFilter(IntervalSG.value))
async def st_interval(message: Message, state: FSMContext):
    t = (message.text or "").strip().replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return await message.answer("Нужно число, например 5 или 2.5. Попробуйте ещё раз:")
    if not 0.1 <= v <= 1440:
        return await message.answer("Интервал — от 0.1 до 1440 минут. Попробуйте ещё раз:")
    db.set_setting(message.from_user.id, "interval", str(v))
    await state.clear()
    await message.answer(f"✅ Интервал сохранён: {v} мин.")
    text, kb = await main_menu(message.from_user.id)
    await message.answer(text, reply_markup=kb)


# ---------------- запуск / остановка ----------------

@router.callback_query(F.data == "run:start")
async def cb_run_start(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    res = await manager.get(cb.from_user.id).start()
    if res.get("error"):
        return await cb.answer(res["error"], show_alert=True)
    await edit_menu(cb)


@router.callback_query(F.data == "run:stop")
async def cb_run_stop(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await manager.get(cb.from_user.id).stop()
    await edit_menu(cb)


# ---------------- админ: доступ ----------------

async def admin_panel(cb: CallbackQuery):
    users = db.list_access()
    lines = ["👑 Управление доступом", ""]
    if users:
        for u in users:
            lines.append(f"• {u['user_id']} — {u['name'] or 'имя неизвестно'}")
    else:
        lines.append("Пока никто, кроме администраторов.")
    lines.append("")
    lines.append(f"Администраторы (из настроек): "
                 f"{', '.join(map(str, sorted(ADMIN_IDS)))}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Выдать доступ", callback_data="adm:grant")],
        [InlineKeyboardButton(text="➖ Забрать доступ", callback_data="adm:revoke")],
        [InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")]])
    try:
        await cb.message.edit_text("\n".join(lines), reply_markup=kb)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data == "adm")
async def cb_admin(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if cb.from_user.id not in ADMIN_IDS:
        return await cb.answer("Недоступно", show_alert=True)
    await admin_panel(cb)
    await cb.answer()


@router.callback_query(F.data == "adm:grant")
async def cb_adm_grant(cb: CallbackQuery, state: FSMContext):
    await state.set_state(GrantSG.user_id)
    await cb.message.edit_text(
        "➕ Выдать доступ.\n\nОтправьте ID пользователя (число).\n"
        "Пользователь может узнать свой ID у @userinfobot.",
        reply_markup=cancel_kb())
    await cb.answer()


@router.message(StateFilter(GrantSG.user_id))
async def st_grant(message: Message, state: FSMContext):
    t = (message.text or "").strip()
    if not t.isdigit():
        return await message.answer("ID — это число. Попробуйте ещё раз:")
    uid = int(t)
    db.grant_access(uid, "")
    await state.clear()
    await message.answer(f"✅ Доступ выдан: {uid}.\n"
                        "Пользователь может нажать /start и пользоваться ботом.")
    text, kb = await main_menu(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "adm:revoke")
async def cb_adm_revoke(cb: CallbackQuery, state: FSMContext):
    await state.set_state(RevokeSG.user_id)
    await cb.message.edit_text(
        "➖ Забрать доступ.\n\nОтправьте ID пользователя, у которого нужно забрать доступ:",
        reply_markup=cancel_kb())
    await cb.answer()


@router.message(StateFilter(RevokeSG.user_id))
async def st_revoke(message: Message, state: FSMContext):
    t = (message.text or "").strip()
    if not t.isdigit():
        return await message.answer("ID — это число. Попробуйте ещё раз:")
    uid = int(t)
    if uid in ADMIN_IDS:
        await state.clear()
        return await message.answer("Это администратор — его доступ убрать нельзя.")
    removed = db.revoke_access(uid)
    await state.clear()
    if removed:
        await message.answer(f"✅ Доступ забран: {uid}.")
    else:
        await message.answer(f"У пользователя {uid} и так нет доступа.")
    text, kb = await main_menu(message.from_user.id)
    await message.answer(text, reply_markup=kb)


# ---------------- fallback ----------------

@router.message(StateFilter(None), F.text)
async def fallback(message: Message):
    await message.answer("Откройте меню: /start")
