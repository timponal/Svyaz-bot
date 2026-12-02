"""
Бот для приёма заявок от людей со спам-блоком.
Человек нажимает кнопку -> тебе приходит его имя, @username, ID и кнопка "Написать".

Работает в двух режимах (переключается само):
  - на хостинге Render  -> через "вебхук" (бот просыпается, когда ему пишут);
  - на твоём компьютере -> обычный режим (для проверки перед загрузкой).
"""

import asyncio
import hashlib
import html
import logging
import math
import os
import time

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

# ======================= НАСТРОЙКИ =======================
# На хостинге токен и ID берутся из "переменных окружения" (безопаснее).
# Если запускаешь на своём компьютере — можно вписать прямо сюда, между кавычками.
BOT_TOKEN = os.getenv("BOT_TOKEN") or "ВСТАВЬТЕ_ТОКЕН_СЮДА"
ADMIN_ID = os.getenv("ADMIN_ID") or "ВСТАВЬТЕ_СВОЙ_ID_СЮДА"

COOLDOWN_SECONDS = 10 * 60  # как часто можно подавать заявку: раз в 10 минут
# =========================================================

# Render сам сообщает адрес твоего сайта в этой переменной.
# Если её нет — значит бот запущен на компьютере.
WEBHOOK_BASE_URL = os.getenv("RENDER_EXTERNAL_URL")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = "/webhook"

router = Router()

# Здесь бот помнит, когда каждый человек подавал заявку в последний раз.
# (Если бот перезапустится, память сбросится — для этой задачи это нормально.)
last_request_time: dict[int, float] = {}


def apply_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Оставить заявку", callback_data="apply")]
        ]
    )


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Если у тебя спам-блок и ты не можешь написать мне первым, "
        "нажми кнопку ниже",
        reply_markup=apply_keyboard(),
    )


@router.callback_query(F.data == "apply")
async def on_apply(call: CallbackQuery, bot: Bot) -> None:
    user = call.from_user
    now = time.monotonic()

    # --- Защита от флуда: не чаще 1 раза в 10 минут ---
    last = last_request_time.get(user.id)
    if last is not None and now - last < COOLDOWN_SECONDS:
        minutes_left = math.ceil((COOLDOWN_SECONDS - (now - last)) / 60)
        await call.answer(
            f"Заявка уже отправлена. Подожди ещё примерно {minutes_left} мин.",
            show_alert=True,
        )
        return
    last_request_time[user.id] = now

    # --- Собираем данные о человеке ---
    name = html.escape(user.full_name)
    username = f"@{html.escape(user.username)}" if user.username else "Не указан"
    if user.username:
        link = f"https://t.me/{user.username}"
    else:
        link = f"tg://user?id={user.id}"

    text = (
        "📩 <b>Новая заявка</b>\n\n"
        f"Имя: {name}\n"
        f"Username: {username}\n"
        f"ID: <code>{user.id}</code>"
    )
    button = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Написать пользователю", url=link)]]
    )

    # --- Отправляем тебе (админу) ---
    try:
        await bot.send_message(int(ADMIN_ID), text, reply_markup=button)
    except TelegramAPIError as error:
        # Самая частая причина: ты не нажал /start в своём боте.
        logging.error("Не удалось отправить заявку админу: %s", error)
        last_request_time.pop(user.id, None)  # чтобы человек мог попробовать снова
        await call.answer("Что-то пошло не так. Попробуй чуть позже.", show_alert=True)
        return

    # --- Отвечаем человеку ---
    await call.answer()
    await call.message.answer("Заявка принята! Скоро я свяжусь с тобой")


# ---------- Запуск ----------

async def health(request: web.Request) -> web.Response:
    """Страница-«пульс»: по ней сервис-будильник проверяет, что бот жив."""
    return web.Response(text="Бот работает")


async def on_startup(bot: Bot) -> None:
    secret = make_secret()
    await bot.set_webhook(f"{WEBHOOK_BASE_URL}{WEBHOOK_PATH}", secret_token=secret)
    logging.info("Вебхук установлен: %s%s", WEBHOOK_BASE_URL, WEBHOOK_PATH)


def make_secret() -> str:
    # Секретная строка, чтобы посторонние не могли слать боту фейковые данные.
    return hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:32]


def check_settings() -> None:
    if ":" not in BOT_TOKEN:
        raise SystemExit("Ошибка: не указан BOT_TOKEN (токен от @BotFather).")
    if not ADMIN_ID.strip().lstrip("-").isdigit():
        raise SystemExit("Ошибка: ADMIN_ID должен быть числом (твой ID из @userinfobot).")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    check_settings()

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if WEBHOOK_BASE_URL:
        # Режим для хостинга Render
        dp.startup.register(on_startup)
        app = web.Application()
        app.router.add_get("/", health)
        SimpleRequestHandler(
            dispatcher=dp, bot=bot, secret_token=make_secret()
        ).register(app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)
        web.run_app(app, host="0.0.0.0", port=PORT)
    else:
        # Режим для компьютера
        async def run_polling() -> None:
            await bot.delete_webhook()
            await dp.start_polling(bot)

        asyncio.run(run_polling())


if __name__ == "__main__":
    main()
