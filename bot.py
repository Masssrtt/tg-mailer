"""TG-Mailer бот: рассылка сообщений из личного аккаунта Telegram.

Меню: 4 кнопки (аккаунт, чаты, сообщение, интервал) + запуск/остановка.
Доступ выдаёт админ через /grant <user_id>.
"""
import asyncio
import logging
import os
import threading

from flask import Flask, jsonify
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telethon import TelegramClient
from telethon.errors import (
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

import database as db
from sender import manager as sender_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("telethon").setLevel(logging.WARNING)
log = logging.getLogger("bot")

ADMIN_ID = int(os.environ.get("ADMIN_ID", "1483826275"))

PAGE_SIZE = 15

# состояния диалогов
(API_ID, API_HASH, PHONE, CODE, PASSWORD, MSG_TEXT, INTERVAL) = range(7)

# ------------------------------------------------------------------

CANCEL_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Отмена", callback_data="menu")]])


def check_access(user_id):
    return db.is_allowed(user_id, ADMIN_ID)


def main_menu(uid):
    user = db.get_user(uid)
    acc = "✅ " + (user.get("me_name") or "подключен") if user.get("session") else "❌ не подключен"
    chats = db.get_chats(uid)
    n_sel = sum(1 for c in chats if c["selected"])
    msg = (user.get("message") or "—")[:30]
    interval = user.get("interval") or 10
    running = sender_manager.is_running(uid)
    rows = [
        [InlineKeyboardButton(f"👤 Аккаунт: {acc}", callback_data="acc_menu")],
        [InlineKeyboardButton(f"💬 Чаты для рассылки ({n_sel} выбр.)", callback_data="chats")],
        [InlineKeyboardButton(f"📝 Сообщение: «{msg}»", callback_data="msg")],
        [InlineKeyboardButton(f"⏱ Интервал: {interval} сек", callback_data="interval")],
    ]
    if running:
        rows.append([InlineKeyboardButton("⏹ Остановить рассылку", callback_data="stop")])
        rows.append([InlineKeyboardButton("📊 Статистика", callback_data="status")])
    else:
        rows.append([InlineKeyboardButton("▶️ Запустить рассылку", callback_data="run")])
    return InlineKeyboardMarkup(rows)


async def show_menu(update, context):
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text("🏠 Главное меню", reply_markup=main_menu(update.effective_user.id))
    else:
        await update.effective_message.reply_text("🏠 Главное меню", reply_markup=main_menu(update.effective_user.id))


# ---------- базовые команды ----------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not check_access(uid):
        await update.effective_message.reply_text(
            "⛔ У вас нет доступа к боту.\n"
            f"Попросите администратора выдать доступ командой: /grant {uid}")
        return
    await update.effective_message.reply_text(
        "🏠 Главное меню", reply_markup=main_menu(uid))


async def cmd_grant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Только для администратора")
        return
    if not context.args:
        await update.effective_message.reply_text("Использование: /grant <user_id>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("ID должен быть числом")
        return
    db.grant(target)
    await update.effective_message.reply_text(f"✅ Доступ выдан пользователю {target}")


async def cmd_revoke(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Только для администратора")
        return
    if not context.args:
        await update.effective_message.reply_text("Использование: /revoke <user_id>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("ID должен быть числом")
        return
    if target == ADMIN_ID:
        await update.effective_message.reply_text("⛔ Нельзя забрать доступ у админа")
        return
    with db._lock:
        conn = db._conn()
        conn.execute("DELETE FROM users WHERE user_id=?", (target,))
        conn.commit()
        conn.close()
    sender_manager.stop(target)
    await update.effective_message.reply_text(f"✅ Доступ отозван у {target}")


# ---------- аккаунт: диалог входа ----------

async def acc_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    user = db.get_user(uid)
    if user.get("session"):
        text = (f"👤 Аккаунт подключен: {user['me_name']} ({user['phone']})\n\n"
                "Что сделать?")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Добавить другой аккаунт", callback_data="acc_start")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="menu")],
        ])
    else:
        text = ("👤 Аккаунт не подключен.\n\n"
                "Добавьте ваш личный Telegram-аккаунт: понадобится "
                "api_id и api_hash с https://my.telegram.org (API development tools) "
                "и номер телефона.")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Добавить аккаунт", callback_data="acc_start")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="menu")],
        ])
    await q.edit_message_text(text, reply_markup=kb)


async def acc_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.callback_query.edit_message_text(
        "Введите <b>api_id</b> (число с my.telegram.org):",
        parse_mode="HTML", reply_markup=CANCEL_MARKUP)
    return API_ID


async def acc_api_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        int(update.effective_message.text.strip())
    except ValueError:
        await update.effective_message.reply_text(
            "api_id должен быть числом. Попробуйте ещё раз:", reply_markup=CANCEL_MARKUP)
        return API_ID
    context.user_data["api_id"] = update.effective_message.text.strip()
    await update.effective_message.reply_text(
        "Введите <b>api_hash</b> (строка с my.telegram.org):",
        parse_mode="HTML", reply_markup=CANCEL_MARKUP)
    return API_HASH


async def acc_api_hash(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["api_hash"] = update.effective_message.text.strip()
    await update.effective_message.reply_text(
        "Введите номер телефона в международном формате\n(например <code>+79001234567</code>):",
        parse_mode="HTML", reply_markup=CANCEL_MARKUP)
    return PHONE


async def acc_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    phone = update.effective_message.text.strip()
    if not phone.startswith("+"):
        phone = "+" + phone
    context.user_data["phone"] = phone
    client = TelegramClient(StringSession(), int(context.user_data["api_id"]),
                            context.user_data["api_hash"])
    await client.connect()
    try:
        await client.send_code_request(phone)
    except Exception as e:
        await client.disconnect()
        await update.effective_message.reply_text(
            f"⚠️ Ошибка отправки кода: {e}\nПроверьте данные и начните заново.",
            reply_markup=main_menu(update.effective_user.id))
        return ConversationHandler.END
    context.user_data["login_client"] = client
    await update.effective_message.reply_text(
        "Код отправлен в Telegram. Введите код (все цифры, например <code>12345</code>):",
        parse_mode="HTML", reply_markup=CANCEL_MARKUP)
    return CODE


async def acc_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    client = context.user_data.get("login_client")
    phone = context.user_data["phone"]
    try:
        await client.sign_in(phone=phone, code=update.effective_message.text.strip().replace(" ", ""))
    except SessionPasswordNeededError:
        await update.effective_message.reply_text(
            "🔒 Включена двухфакторная защита. Введите пароль 2FA:",
            reply_markup=CANCEL_MARKUP)
        return PASSWORD
    except (PhoneCodeInvalidError, PhoneCodeExpiredError):
        await update.effective_message.reply_text(
            "❌ Неверный или просроченный код. Введите ещё раз:",
            reply_markup=CANCEL_MARKUP)
        return CODE
    except Exception as e:
        await _finish_login_error(update, context, e)
        return ConversationHandler.END
    return await _finish_login(update, context, client)


async def acc_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    client = context.user_data.get("login_client")
    try:
        await client.sign_in(password=update.effective_message.text)
    except Exception as e:
        await _finish_login_error(update, context, e)
        return ConversationHandler.END
    return await _finish_login(update, context, client)


async def _finish_login_error(update, context, e):
    client = context.user_data.pop("login_client", None)
    if client:
        await client.disconnect()
    log.warning("login error: %s", e)
    await update.effective_message.reply_text(
        f"⚠️ Ошибка входа: {e}",
        reply_markup=main_menu(update.effective_user.id))


async def _finish_login(update, context, client):
    me = await client.get_me()
    session_str = client.session.save()
    name = " ".join(x for x in [me.first_name, me.last_name] if x) or str(me.id)
    db.save_account(update.effective_user.id,
                    context.user_data["api_id"], context.user_data["api_hash"],
                    context.user_data["phone"], session_str, name)
    await client.disconnect()
    context.user_data.pop("login_client", None)
    await update.effective_message.reply_text(
        f"✅ Аккаунт {name} подключен!",
        reply_markup=main_menu(update.effective_user.id))
    return ConversationHandler.END


async def acc_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    client = context.user_data.pop("login_client", None)
    if client:
        await client.disconnect()
    await update.callback_query.answer()
    await update.callback_query.edit_message_text(
        "🏠 Главное меню", reply_markup=main_menu(update.effective_user.id))
    return ConversationHandler.END


# ---------- чаты ----------

def chats_keyboard(uid, page=0):
    chats = db.get_chats(uid)
    total = len(chats)
    chunk = chats[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    rows = []
    for c in chunk:
        mark = "☑" if c["selected"] else "☐"
        rows.append([InlineKeyboardButton(
            f"{mark} {c['title'][:35]}", callback_data=f"chat:{c['chat_id']}:{page}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"page:{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{max(1, -(-total // PAGE_SIZE))}", callback_data="noop"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"page:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🔄 Обновить список", callback_data="chats"),
                 InlineKeyboardButton("✅ Готово", callback_data="menu")])
    return InlineKeyboardMarkup(rows), total


async def show_chats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
        uid = update.effective_user.id
        kb, total = chats_keyboard(uid, 0)
        if total == 0:
            await q.edit_message_text(
                "💬 Список чатов пуст. Загрузите чаты из вашего аккаунта.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Загрузить чаты", callback_data="chats")],
                                                   [InlineKeyboardButton("🏠 Главное меню", callback_data="menu")]]))
        else:
            await q.edit_message_text(
                f"💬 Ваши чаты ({total}). Нажмите на чат, чтобы выбрать/снять выбор:",
                reply_markup=kb)
    else:
        uid = update.effective_user.id
        kb, total = chats_keyboard(uid, 0)
        await update.effective_message.reply_text(
            f"💬 Ваши чаты ({total}). Нажмите на чат, чтобы выбрать/снять выбор:", reply_markup=kb)


async def chats_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    data = q.data
    if data == "chats":
        user = db.get_user(uid)
        if not user.get("session"):
            await q.edit_message_text("⚠️ Сначала добавьте аккаунт.",
                                      reply_markup=main_menu(uid))
            return
        client = TelegramClient(StringSession(user["session"]),
                                int(user["api_id"]), user["api_hash"])
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            await q.edit_message_text("⚠️ Сессия недействительна, добавьте аккаунт заново.",
                                      reply_markup=main_menu(uid))
            return
        chats = []
        async for d in client.iter_dialogs(limit=200):
            chats.append((d.id, d.name or str(d.id)))
        await client.disconnect()
        db.replace_chats(uid, chats)
        kb, total = chats_keyboard(uid, 0)
        await q.edit_message_text(f"💬 Загружено чатов: {total}. Выберите нужные:", reply_markup=kb)
    elif data.startswith("page:"):
        page = int(data.split(":")[1])
        kb, total = chats_keyboard(uid, page)
        await q.edit_message_text(
            f"💬 Ваши чаты ({total}). Нажмите на чат, чтобы выбрать/снять выбор:", reply_markup=kb)
    elif data.startswith("chat:"):
        _, chat_id, page = data.split(":")
        db.toggle_chat(uid, chat_id)
        kb, total = chats_keyboard(uid, int(page))
        await q.edit_message_text(
            f"💬 Ваши чаты ({total}). Нажмите на чат, чтобы выбрать/снять выбор:", reply_markup=kb)


# ---------- сообщение ----------

async def msg_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    cur = db.get_user(update.effective_user.id).get("message") or ""
    await update.callback_query.edit_message_text(
        f"📝 Текущее сообщение:\n\n{cur or '— не задано —'}\n\n"
        "Отправьте новый текст сообщения, которое будет рассылаться:",
        reply_markup=CANCEL_MARKUP)
    return MSG_TEXT


async def msg_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.set_message(update.effective_user.id, update.effective_message.text)
    await update.effective_message.reply_text("✅ Сообщение сохранено!",
                                              reply_markup=main_menu(update.effective_user.id))
    return ConversationHandler.END


# ---------- интервал ----------

async def interval_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    cur = db.get_user(update.effective_user.id).get("interval") or 10
    await update.callback_query.edit_message_text(
        f"⏱ Текущий интервал: {cur} сек между сообщениями.\n\n"
        "Отправьте новый интервал в секундах (минимум 1, рекомендуется 5–60):",
        reply_markup=CANCEL_MARKUP)
    return INTERVAL


async def interval_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        v = max(float(update.effective_message.text.strip().replace(",", ".")), 1.0)
    except ValueError:
        await update.effective_message.reply_text("Введите число секунд, например 10:",
                                                  reply_markup=CANCEL_MARKUP)
        return INTERVAL
    db.set_interval(update.effective_user.id, v)
    await update.effective_message.reply_text(f"✅ Интервал: {v} сек",
                                              reply_markup=main_menu(update.effective_user.id))
    return ConversationHandler.END


# ---------- запуск / остановка ----------

async def run_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = update.effective_user.id
    ok, msg = sender_manager.start(uid)
    await q.answer(msg, show_alert=not ok)
    await q.edit_message_text("🏠 Главное меню", reply_markup=main_menu(uid))


async def stop_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    sender_manager.stop(update.effective_user.id)
    await q.answer("Остановлено")
    await q.edit_message_text("🏠 Главное меню", reply_markup=main_menu(update.effective_user.id))


async def status_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    user = db.get_user(uid)
    sel = db.get_selected_chats(uid)
    await q.edit_message_text(
        f"📊 Статистика\n\nОтправлено сообщений: {user.get('sent', 0)}\n"
        f"Выбрано чатов: {len(sel)}\nИнтервал: {user.get('interval')} сек\n"
        f"Статус: {'🟢 работает' if sender_manager.is_running(uid) else '🔴 остановлена'}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Главное меню", callback_data="menu")]]))


async def noop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()


# ---------- keepalive-сервер для Render ----------

def run_keepalive():
    app = Flask(__name__)

    @app.route("/")
    def index():
        return jsonify({"status": "ok", "bot": "tg-mailer"})

    @app.route("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ---------- main ----------

def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN не задан")

    threading.Thread(target=run_keepalive, daemon=True).start()

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("grant", cmd_grant))
    app.add_handler(CommandHandler("revoke", cmd_revoke))

    acc_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(acc_start, pattern="^acc_start$")],
        states={
            API_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, acc_api_id)],
            API_HASH: [MessageHandler(filters.TEXT & ~filters.COMMAND, acc_api_hash)],
            PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, acc_phone)],
            CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, acc_code)],
            PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, acc_password)],
        },
        fallbacks=[CallbackQueryHandler(acc_cancel, pattern="^menu$")],
        per_user=True, per_chat=True)
    msg_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(msg_btn, pattern="^msg$")],
        states={MSG_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_text)]},
        fallbacks=[CallbackQueryHandler(acc_cancel, pattern="^menu$")],
        per_user=True, per_chat=True)
    int_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(interval_btn, pattern="^interval$")],
        states={INTERVAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, interval_text)]},
        fallbacks=[CallbackQueryHandler(acc_cancel, pattern="^menu$")],
        per_user=True, per_chat=True)

    app.add_handler(acc_conv)
    app.add_handler(msg_conv)
    app.add_handler(int_conv)
    app.add_handler(CallbackQueryHandler(acc_menu, pattern="^acc_menu$"))
    app.add_handler(CallbackQueryHandler(chats_btn, pattern="^(chats|page:|chat:)"))
    app.add_handler(CallbackQueryHandler(run_btn, pattern="^run$"))
    app.add_handler(CallbackQueryHandler(stop_btn, pattern="^stop$"))
    app.add_handler(CallbackQueryHandler(status_btn, pattern="^status$"))
    app.add_handler(CallbackQueryHandler(noop, pattern="^noop$"))
    app.add_handler(CallbackQueryHandler(show_menu, pattern="^menu$"))

    log.info("Бот запущен, админ: %s", ADMIN_ID)
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
