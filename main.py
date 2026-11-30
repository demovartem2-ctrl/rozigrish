import asyncio
import logging
import os
import json
import aiohttp
from aiohttp import web
from datetime import datetime, timedelta
import pytz
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.fsm.storage.memory import MemoryStorage

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

import db
import scheduler

TOKEN = os.getenv("BOT_TOKEN")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "https://rozgirish-xpjl.onrender.com")

logging.basicConfig(level=logging.INFO)
bot: Bot = None
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# --- ВЕБ-СЕРВЕР ---
async def handle(request):
    with open("index.html", "r", encoding="utf-8") as f:
        html = f.read()
    return web.Response(text=html, content_type='text/html')

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', handle)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logging.info(f"Web server started on port {port}")

# --- ПРОВЕРКА ПОДПИСКИ ---
async def check_subscription(user_id: int, channels: list):
    if not channels: return True, []
    not_sub = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status in ["left", "kicked"]: not_sub.append(ch)
        except Exception: not_sub.append(ch)
    return len(not_sub) == 0, not_sub

# --- ХЕНДЛЕРЫ ---

@router.message(Command("start"))
async def cmd_start(message: Message):
    web_app_url = f"{BASE_URL}/"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=web_app_url))]
    ])
    await message.answer("👋 Привет! Открой мини-приложение, чтобы создать розыгрыш.", reply_markup=kb)

@router.message(F.web_app_data)
async def process_web_app(message: Message):
    try:
        data = json.loads(message.web_app_data.data)
        if data.get("action") != "create_giveaway": return
            
        channel = data.get("channel", "").strip()
        prize = data.get("prize", "Не указан")
        g_type = data.get("type", "random")
        winners = int(data.get("winners", 1))
        end_type = data.get("endType", "time")
        end_time_str = data.get("endTime", "")
        target_part = data.get("targetPart")
        req_channels_raw = data.get("reqChannels", "")
        post_text = data.get("postText", "Участвуйте!")

        # 1. ПРОВЕРКА КАНАЛА
        try:
            chat = await bot.get_chat(channel)
            member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
            if member.status not in ["administrator", "creator"]:
                await message.answer(f"❌ Ошибка: бот не админ в канале {channel}. Добавь бота в админы!")
                return
        except Exception as e:
            logging.error(f"Ошибка доступа к каналу: {e}")
            await message.answer(f"❌ Ошибка: не могу найти канал {channel}. Проверь username или права бота.")
            return

        # 2. ПАРСИНГ УСЛОВИЙ
        req_channels = [] if not req_channels_raw else [c.strip() for c in req_channels_raw.split(",") if c.strip()]

        # 3. ВРЕМЯ
        end_time_iso = None
        if end_type in ("time", "both") and end_time_str:
            try:
                h, m = map(int, end_time_str.split(":"))
                now = datetime.now(pytz.timezone('Europe/Moscow'))
                end_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                if end_time < now: end_time += timedelta(days=1)
                end_time_iso = end_time.isoformat()
            except Exception:
                await message.answer("❌ Ошибка формата времени в приложении.")
                return

        # 4. ПОСТ
        req_ch_str = f"\n📌 <b>Условия:</b> подписка на {', '.join(req_channels)}" if req_channels else ""
        mode_text = "⚡ <b>Первый нажавший забирает приз!</b>" if g_type == "fast_click" else f"👑 <b>Победителей:</b> {winners}"
        
        text = (
            f"🔥 <b>РОЗЫГРЫШ</b>\n\n{post_text}\n\n"
            f"🎁 <b>Приз:</b> {prize}\n"
            f"{mode_text}\n"
            f"{req_ch_str}\n\n"
            "👇 Жми кнопку ниже, чтобы участвовать!"
        )

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
        ])

        # 5. ПУБЛИКАЦИЯ
        try:
            sent_msg = await bot.send_message(chat.id, text, reply_markup=kb, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка отправки поста: {e}")
            await message.answer(f"❌ Ошибка при публикации: бот не может писать в канал. Проверь права 'Публикация сообщений'. Детали: {e}")
            return

        # 6. СОХРАНЕНИЕ В БД
        try:
            db.create_giveaway(
                message_id=sent_msg.message_id, chat_id=chat.id, channel_title=chat.title,
                prize=prize, winners_count=winners, end_time=end_time_iso,
                end_type=end_type if end_type else "none", target_participants=target_part,
                required_channels=req_channels, creator_id=message.from_user.id,
                giveaway_type=g_type
            )
        except Exception as e:
            logging.error(f"Ошибка БД: {e}")
            await message.answer(f"❌ Ошибка базы данных при создании розыгрыша. Проверь Supabase.")
            return
        
        # 7. УСПЕХ
        await message.answer(f"✅ Розыгрыш успешно создан и опубликован в канале {chat.title}!")

    except json.JSONDecodeError:
        await message.answer("❌ Ошибка: бот получил некорректные данные.")
    except Exception as e:
        logging.error(f"Критическая ошибка WebApp: {e}")
        await message.answer(f"❌ Произошла ошибка: {e}")

@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Розыгрыш уже завершен!", show_alert=True); return

    req_channels = gw.get("required_channels") or []
    is_sub, not_sub = await check_subscription(callback.from_user.id, req_channels)
    
    if not is_sub:
        await callback.answer(f"❌ Ты не подписан на: {', '.join(not_sub)}. Подпишись и нажми снова!", show_alert=True)
        return

    if gw.get('giveaway_type') == 'fast_click':
        added = db.add_participant(gw["id"], callback.from_user.id, callback.from_user.username or callback.from_user.full_name)
        if added:
            db.finish_giveaway(gw["id"])
            winner_name = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
            await callback.answer("⚡ ТЫ ПОБЕДИЛ!", show_alert=True)
            await bot.send_message(gw['chat_id'], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {winner_name}", parse_mode="HTML")
        else:
            await callback.answer("❌ Опоздал! Кто-то уже забрал приз.", show_alert=True)
        return

    added = db.add_participant(gw["id"], callback.from_user.id, callback.from_user.username or callback.from_user.full_name)
    if added:
        await callback.answer("✅ Ты участвуешь! Удачи! 🍀", show_alert=True)
    else:
        await callback.answer("Ты уже участвуешь! 😉", show_alert=True)

async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)

    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
