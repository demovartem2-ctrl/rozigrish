import asyncio
import logging
import os
import random
import aiohttp
from aiohttp import web
from datetime import datetime, timedelta
import pytz
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ChatMemberUpdated
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest

# Для Flashgram API
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

import db
import scheduler

TOKEN = os.getenv("BOT_TOKEN")
logging.basicConfig(level=logging.INFO)

bot: Bot = None
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# --- ВЕБ-СЕРВЕР ДЛЯ RENDER ---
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
    end_type = State()
    end_value = State()
    required_channels = State()
    text = State()


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---

async def check_subscription(user_id: int, channels: list):
    if not channels:
        return True
    for channel in channels:
        try:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            if member.status in ["left", "kicked"]:
                return False
        except Exception:
            return False
    return True


# --- ХЕНДЛЕРЫ ---

@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer("Привет! Я бот для розыгрышей.\nЧтобы создать розыгрыш, напиши /newgiveaway.")


# Проверка: может ли пользователь создавать розыгрыши
@router.message(Command("newgiveaway"))
async def cmd_new_giveaway(message: Message, state: FSMContext):
    # Защита: если это не ЛС, и юзер не админ канала - отказ
    if message.chat.type != "private":
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status not in ["administrator", "creator"]:
                await message.answer("❌ Только администраторы могут запускать розыгрыши в этом чате/канале.")
                return
        except Exception:
            await message.answer("❌ Не удалось проверить права.")
            return

    await state.set_state(GiveawayForm.channel)
    await message.answer(
        "Шаг 1/6. Отправь мне **ID канала** или **@username** канала (например: @my_channel).\n\n"
        "⚠️ **Важно:** Я должен быть добавлен в этот канал как **Администратор** с правом 'Публикация сообщений'."
    )


@router.message(GiveawayForm.channel)
async def process_channel(message: Message, state: FSMContext):
    channel = message.text.strip()
    try:
        chat = await bot.get_chat(channel)
        member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
        if member.status not in ["administrator", "creator"]:
            await message.answer("❌ Я не администратор этого канала. Добавь меня в админы.")
            return
        await state.update_data(chat_id=chat.id, channel_title=chat.title)
        await state.set_state(GiveawayForm.prize)
        await message.answer(f"✅ Канал **{chat.title}** найден.\nШаг 2/6. Введи приз:")
    except Exception:
        await message.answer("❌ Ошибка: не могу найти канал.")


@router.message(GiveawayForm.prize)
async def process_prize(message: Message, state: FSMContext):
    await state.update_data(prize=message.text)
    await state.set_state(GiveawayForm.winners)
    await message.answer("Шаг 3/6. Сколько победителей будет?")


@router.message(GiveawayForm.winners)
async def process_winners(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("Введи число!")
        return
    await state.update_data(winners=int(message.text))
    await state.set_state(GiveawayForm.end_type)
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="По времени (МСК)", callback_data="end_time")],
        [InlineKeyboardButton(text="По количеству участников", callback_data="end_participants")],
        [InlineKeyboardButton(text="И по времени, и по участникам", callback_data="end_both")]
    ])
    await message.answer("Шаг 4/6. Как завершить розыгрыш?", reply_markup=kb)


@router.callback_query(F.data.startswith("end_"))
async def process_end_type(callback: CallbackQuery, state: FSMContext):
    end_type_map = {
        "end_time": "time",
        "end_participants": "participants",
        "end_both": "both"
    }
    end_type = end_type_map[callback.data]
    await state.update_data(end_type=end_type)
    await state.set_state(GiveawayForm.end_value)
    await callback.message.edit_text("Введи значение (время в формате ЧЧ:ММ по МСК или количество участников):")


@router.message(GiveawayForm.end_value)
async def process_end_value(message: Message, state: FSMContext):
    data = await state.get_data()
    end_type = data['end_type']
    val = message.text.strip()

    if end_type in ("time", "both"):
        try:
            h, m = map(int, val.split(":"))
            msk_tz = pytz.timezone('Europe/Moscow')
            now = datetime.now(msk_tz)
            end_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if end_time < now:
                end_time += timedelta(days=1)
            await state.update_data(end_time=end_time.isoformat())
        except Exception:
            await message.answer("❌ Неверный формат времени. Введи ЧЧ:ММ (например, 20:00)")
            return

    if end_type in ("participants", "both"):
        if not val.isdigit():
             await message.answer("❌ Введи число участников цифрами.")
             return
        await state.update_data(target_participants=int(val))
    else:
         await state.update_data(target_participants=None)

    await state.set_state(GiveawayForm.required_channels)
    await message.answer("Шаг 5/6. Введи через запятую @username каналов, на которые **обязательно** должны быть подписаны участники (или напиши 'нет'):")


@router.message(GiveawayForm.required_channels)
async def process_required_channels(message: Message, state: FSMContext):
    text = message.text.strip()
    if text.lower() == "нет":
        channels = []
    else:
        channels = [c.strip() for c in text.split(",") if c.strip()]
    
    await state.update_data(required_channels=channels)
    await state.set_state(GiveawayForm.text)
    await message.answer("Шаг 6/6. Введи текст поста для розыгрыша:")


@router.message(GiveawayForm.text)
async def process_text(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()

    text = (
        f"🔥 <b>РОЗЫГРЫШ</b>\n\n{message.text}\n\n"
        f"🎁 Приз: {data['prize']}\n"
        f"👑 Победителей: {data['winners']}\n"
        f"📌 Условия: подписка на {', '.join(data['required_channels']) if data['required_channels'] else 'все желающие'}\n\n"
        "Нажми кнопку ниже, чтобы участвовать!"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
    ])

    try:
        sent_msg = await bot.send_message(data["chat_id"], text, reply_markup=kb, parse_mode="HTML")
        db.create_giveaway(
            message_id=sent_msg.message_id,
            chat_id=data["chat_id"],
            channel_title=data["channel_title"],
            prize=data["prize"],
            winners_count=data["winners"],
            end_time=data.get("end_time"),
            end_type=data["end_type"],
            target_participants=data.get("target_participants"),
            required_channels=data["required_channels"],
            creator_id=message.from_user.id
        )
        await message.answer("✅ Розыгрыш успешно опубликован!")
    except Exception as e:
        await message.answer(f"❌ Ошибка при публикации: {e}")


# --- КНОПКА УЧАСТИЯ С ПРОВЕРКОЙ ПОДПИСКИ ---
@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Розыгрыш завершен или не найден!", show_alert=True)
        return

    # Проверка подписки на обязательные каналы
    req_channels = gw.get("required_channels") or []
    is_subscribed = await check_subscription(callback.from_user.id, req_channels)
    
    if not is_subscribed:
        await callback.answer(f"❌ Вы не подписаны на все обязательные каналы: {', '.join(req_channels)}", show_alert=True)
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


# --- РУЧНОЕ ЗАВЕРШЕНИЕ (для админа) ---
@router.message(Command("pickwinner"))
async def pick_winner(message: Message):
    if not message.reply_to_message:
        await message.answer("Ответь этой командой на сообщение с розыгрышем, чтобы выбрать победителя.")
        return

    target = message.reply_to_message
    gw = db.get_active_giveaway(target.message_id, target.chat.id)
    if not gw:
        await message.answer("Не найден активный розыгрыш.")
        return

    # Проверка: завершать может только создатель розыгрыша или админ канала
    if message.from_user.id != gw.get("creator_id"):
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status not in ["administrator", "creator"]:
                await message.answer("❌ Только создатель розыгрыша или админ канала может завершить его.")
                return
        except Exception:
            await message.answer("❌ Не удалось проверить права.")
            return

    # Здесь можно вызвать функцию из scheduler (или продублировать логику)
    import scheduler
    await scheduler.finish_giveaway(bot, gw)


async def main():
    global bot
    
    session = AiohttpSession(
        api=TelegramAPIServer.from_base('https://31.76.29.36:8081')
    )
    bot = Bot(token=TOKEN, session=session)
    dp.include_router(router)

    asyncio.create_task(start_web_server())
    
    # Запуск фонового процесса для автозавершения
    asyncio.create_task(scheduler.check_giveaways(bot))
    
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
