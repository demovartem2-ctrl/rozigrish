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
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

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

# --- ВЕБ-СЕРВЕР ---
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

# --- СОСТОЯНИЯ ---
class GiveawayForm(StatesGroup):
    channel = State()
    giveaway_type = State()
    prize = State()
    winners = State()
    end_type = State()
    end_time = State()
    end_participants = State()
    required_channels = State()
    text = State()

# --- ПРОВЕРКА ПОДПИСКИ ---
async def check_subscription(user_id: int, channels: list):
    if not channels:
        return True, []
    not_subscribed = []
    for channel in channels:
        try:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            if member.status in ["left", "kicked"]:
                not_subscribed.append(channel)
        except Exception:
            not_subscribed.append(channel)
    return len(not_subscribed) == 0, not_subscribed

# --- ХЕНДЛЕРЫ ---

@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer("👋 Привет! Я бот для крутых розыгрышей.\n\nСоздать розыгрыш: /newgiveaway")

@router.message(Command("newgiveaway"))
async def cmd_new_giveaway(message: Message, state: FSMContext):
    if message.chat.type != "private":
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status not in ["administrator", "creator"]:
                await message.answer("❌ Только администраторы могут запускать розыгрыши здесь.")
                return
        except Exception:
            await message.answer("❌ Ошибка проверки прав.")
            return

    await state.set_state(GiveawayForm.channel)
    await message.answer("Шаг 1/8. Отправь мне **ID канала** или **@username** (например: @my_channel).\n⚠️ Я должен быть админом этого канала!")

@router.message(GiveawayForm.channel)
async def process_channel(message: Message, state: FSMContext):
    channel = message.text.strip()
    try:
        chat = await bot.get_chat(channel)
        member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
        if member.status not in ["administrator", "creator"]:
            await message.answer("❌ Я не админ этого канала.")
            return
        await state.update_data(chat_id=chat.id, channel_title=chat.title)
        await state.set_state(GiveawayForm.giveaway_type)
        
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Случайный выбор", callback_data="type_random")],
            [InlineKeyboardButton(text="⚡ Кто первый (Фаст-клик)", callback_data="type_fast")]
        ])
        await message.answer(f"✅ Канал **{chat.title}** найден.\nШаг 2/8. Выбери тип розыгрыша:", reply_markup=kb)
    except Exception:
        await message.answer("❌ Не могу найти канал.")

@router.callback_query(F.data.startswith("type_"))
async def process_type(callback: CallbackQuery, state: FSMContext):
    g_type = "fast_click" if callback.data == "type_fast" else "random"
    await state.update_data(giveaway_type=g_type)
    await callback.message.edit_text("Тип выбран.")
    
    if g_type == "fast_click":
        await state.update_data(winners=1) # Для фаст-клика всегда 1 победитель
        await state.set_state(GiveawayForm.prize)
        await callback.message.answer("Шаг 3/8. Введи приз:")
    else:
        await state.set_state(GiveawayForm.prize)
        await callback.message.answer("Шаг 3/8. Введи приз:")

@router.message(GiveawayForm.prize)
async def process_prize(message: Message, state: FSMContext):
    await state.update_data(prize=message.text)
    data = await state.get_data()
    
    if data['giveaway_type'] == 'fast_click':
        # Пропускаем выбор победителей и времени
        await state.set_state(GiveawayForm.required_channels)
        await message.answer("Шаг 6/8. Введи @username каналов для обязательной подписки (или 'нет'):")
    else:
        await state.set_state(GiveawayForm.winners)
        await message.answer("Шаг 4/8. Сколько будет победителей?")

@router.message(GiveawayForm.winners)
async def process_winners(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("❌ Введи число!")
        return
    await state.update_data(winners=int(message.text))
    await state.set_state(GiveawayForm.end_type)
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🕒 По времени (МСК)", callback_data="end_type_time")],
        [InlineKeyboardButton(text="👥 По участникам", callback_data="end_type_participants")],
        [InlineKeyboardButton(text="🔥 И время, и участники", callback_data="end_type_both")]
    ])
    await message.answer("Шаг 5/8. Как завершить розыгрыш?", reply_markup=kb)

@router.callback_query(F.data.startswith("end_type_"))
async def process_end_type(callback: CallbackQuery, state: FSMContext):
    end_type = callback.data.replace("end_type_", "")
    await state.update_data(end_type=end_type)
    
    if end_type in ("time", "both"):
        await state.set_state(GiveawayForm.end_time)
        await callback.message.answer("Введи время окончания по МСК (ЧЧ:ММ):")
    elif end_type == "participants":
        await state.set_state(GiveawayForm.end_participants)
        await callback.message.answer("Введи количество участников:")

@router.message(GiveawayForm.end_time)
async def process_end_time(message: Message, state: FSMContext):
    try:
        h, m = map(int, message.text.split(":"))
        now = datetime.now(pytz.timezone('Europe/Moscow'))
        end_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if end_time < now:
            end_time += timedelta(days=1)
        await state.update_data(end_time=end_time.isoformat())
        
        data = await state.get_data()
        if data['end_type'] == 'both':
            await state.set_state(GiveawayForm.end_participants)
            await message.answer("Теперь введи количество участников:")
        else:
            await state.set_state(GiveawayForm.required_channels)
            await message.answer("Шаг 6/8. Введи @username каналов для подписки (или 'нет'):")
    except:
        await message.answer("❌ Формат: ЧЧ:ММ")

@router.message(GiveawayForm.end_participants)
async def process_end_participants(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("❌ Введи число!")
        return
    await state.update_data(target_participants=int(message.text))
    await state.set_state(GiveawayForm.required_channels)
    await message.answer("Шаг 6/8. Введи @username каналов для подписки (или 'нет'):")

@router.message(GiveawayForm.required_channels)
async def process_required_channels(message: Message, state: FSMContext):
    text = message.text.strip()
    channels = [] if text.lower() == "нет" else [c.strip() for c in text.split(",") if c.strip()]
    await state.update_data(required_channels=channels)
    await state.set_state(GiveawayForm.text)
    await message.answer("Шаг 7/8. Введи текст поста для розыгрыша:")

@router.message(GiveawayForm.text)
async def process_text(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()

    req_ch = "\n📌 <b>Условия:</b> подписка на " + ", ".join(data['required_channels']) if data['required_channels'] else ""
    mode_text = "⚡ <b>Первый нажавший забирает приз!</b>" if data['giveaway_type'] == 'fast_click' else f"👑 <b>Победителей:</b> {data['winners']}"
    
    text = (
        f"🔥 <b>РОЗЫГРЫШ</b>\n\n{message.text}\n\n"
        f"🎁 <b>Приз:</b> {data['prize']}\n"
        f"{mode_text}\n"
        f"{req_ch}\n\n"
        "👇 Жми кнопку!"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
    ])

    try:
        sent_msg = await bot.send_message(data["chat_id"], text, reply_markup=kb, parse_mode="HTML")
        db.create_giveaway(
            message_id=sent_msg.message_id, chat_id=data["chat_id"], channel_title=data["channel_title"],
            prize=data["prize"], winners_count=data.get("winners", 1), end_time=data.get("end_time"),
            end_type=data.get("end_type", "none"), target_participants=data.get("target_participants"),
            required_channels=data["required_channels"], creator_id=message.from_user.id,
            giveaway_type=data['giveaway_type']
        )
        await message.answer("✅ Розыгрыш опубликован!")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}")

# --- КНОПКА УЧАСТИЯ (С ФАСТ-КЛИКОМ) ---
@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Розыгрыш уже завершен!", show_alert=True)
        return

    req_channels = gw.get("required_channels") or []
    is_sub, not_sub = await check_subscription(callback.from_user.id, req_channels)
    
    if not is_sub:
        kb = []
        for ch in not_sub:
            kb.append([InlineKeyboardButton(text=f"Подписаться на {ch}", url=f"https://t.me/{ch.replace('@','')}")])
        kb.append([InlineKeyboardButton(text="🔄 Я подписался", callback_data="join_giveaway")])
        await callback.message.answer(f"❌ Подпишись на: {', '.join(not_sub)}", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
        return

    # ЛОГИКА ФАСТ-КЛИКА
    if gw.get('giveaway_type') == 'fast_click':
        # Пытаемся добавить и сразу завершить
        added = db.add_participant(gw["id"], callback.from_user.id, callback.from_user.username or callback.from_user.full_name)
        if added:
            db.finish_giveaway(gw["id"])
            winner = callback.from_user
            winner_name = f"@{winner.username}" if winner.username else winner.full_name
            
            await callback.answer("⚡ ТЫ ПОБЕДИЛ! Забирай приз!", show_alert=True)
            await bot.send_message(
                chat_id=gw['chat_id'], 
                text=f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\n\nПобедитель: {winner_name}\nПриз: {gw['prize']}", 
                parse_mode="HTML"
            )
        else:
            await callback.answer("❌ Опоздал! Кто-то уже забрал приз.", show_alert=True)
        return

    # ОБЫЧНЫЙ РОЗЫГРЫШ
    added = db.add_participant(gw["id"], callback.from_user.id, callback.from_user.username or callback.from_user.full_name)
    if added:
        await callback.answer("✅ Ты участвуешь! Удачи! 🍀", show_alert=True)
    else:
        await callback.answer("Ты уже участвуешь! 😉", show_alert=True)

@router.message(Command("pickwinner"))
async def pick_winner(message: Message):
    if not message.reply_to_message:
        return await message.answer("Ответь на сообщение с розыгрышем.")
    target = message.reply_to_message
    gw = db.get_active_giveaway(target.message_id, target.chat.id)
    if not gw:
        return await message.answer("Не найден активный розыгрыш.")
    
    if message.from_user.id != gw.get("creator_id"):
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status not in ["administrator", "creator"]:
                return await message.answer("❌ Нет прав.")
        except: return await message.answer("❌ Ошибка.")
            
    await scheduler.finish_giveaway(bot, gw)

async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)

    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
