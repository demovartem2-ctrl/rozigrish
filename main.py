import asyncio
import logging
import os
import random
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest

# Импорты для работы с кастомным сервером Flashgram
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

import db

# --- НАСТРОЙКИ ---
TOKEN = os.getenv("BOT_TOKEN")

logging.basicConfig(level=logging.INFO)

# --- НАСТРОЙКА БОТА ДЛЯ FLASHGRAM ---
# Создаем сессию, которая будет стучаться на твой сервер Flashgram
# Отключаем проверку SSL (ssl=False), так как сертификат сервера, скорее всего, самоподписанный
session = AiohttpSession(
    api=TelegramAPIServer.from_base('https://31.76.29.36:8081'),
    connector=aiohttp.TCPConnector(ssl=False)
)

bot = Bot(token=TOKEN, session=session)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# --- ВЕБ-СЕРВЕР ДЛЯ RENDER (чтобы не было ошибки No open ports) ---
async def handle(request):
    return web.Response(text="Bot is running!")

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', handle)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logging.info(f"Web server started on port {port}")


# --- СОСТОЯНИЯ ---
class GiveawayForm(StatesGroup):
    channel = State()
    prize = State()
    winners = State()
    text = State()


# --- ХЕНДЛЕРЫ ---

@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я бот для розыгрышей.\n\n"
        "Чтобы провести розыгрыш в **своем канале**, сделай меня администратором канала "
        "(с правом публикации сообщений) и напиши команду /newgiveaway.\n\n"
        "Если ты участник — просто нажми кнопку в посте с розыгрышем."
    )


@router.message(Command("newgiveaway"))
async def cmd_new_giveaway(message: Message, state: FSMContext):
    await state.set_state(GiveawayForm.channel)
    await message.answer(
        "Шаг 1/4. Отправь мне **ID канала** или **@username** канала (например: @my_channel).\n\n"
        "⚠️ **Важно:** Я должен быть добавлен в этот канал как **Администратор** "
        "с правом 'Публикация сообщений'."
    )


@router.message(GiveawayForm.channel)
async def process_channel(message: Message, state: FSMContext):
    channel = message.text.strip()
    await state.update_data(channel=channel)

    try:
        chat = await bot.get_chat(channel)
        member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)

        if member.status not in ["administrator", "creator"]:
            await message.answer(
                "❌ Я не администратор этого канала. "
                "Пожалуйста, добавь меня в админы канала и попробуй снова."
            )
            return

        await state.update_data(chat_id=chat.id, channel_title=chat.title)
        await state.set_state(GiveawayForm.prize)
        await message.answer(
            f"✅ Канал **{chat.title}** найден. Я в нем админ.\n\n"
            "Шаг 2/4. Введи название приза (например: 3 Редо за 50 звезд):"
        )

    except Exception as e:
        await message.answer(
            "❌ Ошибка: не могу найти канал. Проверь правильность написания и что я добавлен в админы."
        )
        logging.error(e)


@router.message(GiveawayForm.prize)
async def process_prize(message: Message, state: FSMContext):
    await state.update_data(prize=message.text)
    await state.set_state(GiveawayForm.winners)
    await message.answer("Шаг 3/4. Сколько победителей будет?")


@router.message(GiveawayForm.winners)
async def process_winners(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("Введи число!")
        return
    await state.update_data(winners=int(message.text))
    await state.set_state(GiveawayForm.text)
    await message.answer("Шаг 4/4. Введи текст сообщения для розыгрыша (можно с HTML разметкой):")


@router.message(GiveawayForm.text)
async def process_text(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()

    chat_id = data["chat_id"]
    channel_title = data["channel_title"]
    prize = data["prize"]
    winners_count = data["winners"]

    text = (
        f"🔥 <b>РОЗЫГРЫШ</b>\n\n{message.text}\n\n"
        f"🎁 Приз: {prize}\n"
        f"👑 Победителей: {winners_count}\n\n"
        "Нажми кнопку ниже, чтобы участвовать!"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
    ])

    try:
        sent_msg = await bot.send_message(
            chat_id=chat_id, text=text, reply_markup=kb, parse_mode="HTML"
        )

        db.create_giveaway(
            message_id=sent_msg.message_id,
            chat_id=chat_id,
            channel_title=channel_title,
            prize=prize,
            winners_count=winners_count,
        )

        await message.answer(f"✅ Розыгрыш успешно опубликован в канале **{channel_title}**!")

    except TelegramBadRequest as e:
        await message.answer(
            f"❌ Ошибка при публикации: {e}\n\nУбедись, что я админ с правом публикации."
        )


@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Этот розыгрыш уже завершен или не найден!", show_alert=True)
        return

    added = db.add_participant(
        giveaway_id=gw["id"],
        user_id=callback.from_user.id,
        username=callback.from_user.username or callback.from_user.full_name,
    )

    if added:
        await callback.answer("Ты успешно участвуешь! Удачи! 🍀", show_alert=True)
    else:
        await callback.answer("Ты уже участвуешь в этом розыгрыше! 😉", show_alert=True)


@router.message(Command("pickwinner"))
async def pick_winner(message: Message):
    if not message.reply_to_message:
        await message.answer(
            "Ответь этой командой на сообщение с розыгрышем, чтобы выбрать победителя."
        )
        return

    target = message.reply_to_message
    gw = db.get_active_giveaway(target.message_id, target.chat.id)
    if not gw:
        await message.answer("Не найден активный розыгрыш для этого сообщения.")
        return

    winners = db.get_random_winners(gw["id"], gw["winners_count"])
    if not winners:
        await message.answer("Никто не участвовал 😢")
        return

    db.finish_giveaway(gw["id"])

    text = "🎉 <b>ИТОГИ РОЗЫГРЫША!</b> 🎉\n\n"
    text += f"Приз: {gw['prize']}\n\n<b>Победители:</b>\n"
    for i, w in enumerate(winners, 1):
        if w["username"]:
            text += f"Выбор #{i}: @{w['username']}\n"
        else:
            text += f"Выбор #{i}: <a href='tg://user?id={w['user_id']}'>Пользователь</a>\n"

    await message.answer(text, parse_mode="HTML")


async def main():
    asyncio.create_task(start_web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
