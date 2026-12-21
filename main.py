#!/usr/bin/env python3
"""Entry point: mailer bot (aiogram polling + Render health server)."""
import asyncio
import logging
import os

from aiohttp import web
from aiogram import Bot, Dispatcher

import handlers
from database import init_db

logger = logging.getLogger("tg-mailer")
_background_tasks = []


async def _start_health_server(port: int):
    """Small HTTP server for platform health checks (Render, etc.)."""
    async def health(_request):
        return web.json_response({"status": "ok"})

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server listening on port %s", port)


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN env variable is not set")

    init_db()

    dp = Dispatcher()
    dp.include_router(handlers.router)
    dp.message.middleware(handlers.AccessMiddleware())
    dp.callback_query.middleware(handlers.AccessMiddleware())

    bot = Bot(token=token)

    # Render sets PORT for web services; the health server keeps the
    # platform happy and lets uptime pings prevent spin-down.
    if os.environ.get("PORT"):
        _background_tasks.append(
            asyncio.create_task(_start_health_server(int(os.environ["PORT"]))))

    logger.info("Starting polling")
    try:
        await dp.start_polling(bot)
    finally:
        for t in _background_tasks:
            t.cancel()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
