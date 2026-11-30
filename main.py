import asyncio
import logging
import os
import json
from datetime import datetime, timedelta
import pytz
from aiohttp import web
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
ADMIN_ID = 26

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot: Bot = None
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# --- ВЕБ-СЕРВЕР ---
async def handle_index(request):
    logger.info("Запрошен index.html")
    with open("index.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_sub(request):
    logger.info("Запрошен subscription.html")
    with open("subscription.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

# API для создания розыгрыша
async def handle_create_giveaway(request):
    logger.info("Получен запрос на создание розыгрыша")
    try:
        data = await request.json()
        logger.info(f"Данные: {data}")
        
        user_id = data.get("user_id")
        
        # ПРОВЕРКА ПОДПИСКИ
        if user_id != ADMIN_ID and not db.check_active_sub(user_id):
            return web.json_response({"status": "error", "message": "❌ У вас нет активной подписки!"})

        channel = data.get("channel", "").strip()
        if not channel:
            return web.json_response({"status": "error", "message": "❌ Не указан канал"})

        prize = data.get("prize", "Не указан")
        g_type = data.get("type", "random")
        winners = int(data.get("winners", 1))
        end_type = data.get("endType", "time")
        end_time_str = data.get("endTime", "")
        target_part = data.get("targetPart")
        req_channels_raw = data.get("reqChannels", "")
        post_text = data.get("postText", "Участвуйте!")

        # Проверка канала
        try:
            chat = await bot.get_chat(channel)
            member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
            if member.status not in ["administrator", "creator"]:
                return web.json_response({"status": "error", "message": f"Бот не админ в канале {channel}"})
        except Exception as e:
            logger.error(f"Ошибка канала: {e}")
            return web.json_response({"status": "error", "message": f"Не могу найти канал {channel}"})

        # Подготовка данных
        req_channels = [] if not req_channels_raw else [c.strip() for c in req_channels_raw.split(",") if c.strip()]
        end_time_iso = None
        if end_type in ("time", "both") and end_time_str:
            try:
                h, m = map(int, end_time_str.split(":"))
                now = datetime.now(pytz.timezone('Europe/Moscow'))
                end_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                if end_time < now: end_time += timedelta(days=1)
                end_time_iso = end_time.isoformat()
            except: return web.json_response({"status": "error", "message": "Ошибка времени"})

        req_ch_str = f"\n📌 <b>Условия:</b> подписка на {', '.join(req_channels)}" if req_channels else ""
        mode_text = "⚡ <b>Первый нажавший забирает приз!</b>" if g_type == "fast_click" else f"👑 <b>Победителей:</b> {winners}"
        text = f"🔥 <b>РОЗЫГРЫШ</b>\n\n{post_text}\n\n🎁 <b>Приз:</b> {prize}\n{mode_text}\n{req_ch_str}\n\n👇 Жми кнопку ниже, чтобы участвовать!"

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Участвовать", web_app=WebAppInfo(url=f"{BASE_URL}/?join_id={data.get('channel')}"))]
        ])

        # Отправка в канал
        try:
            logger.info(f"Пытаюсь отправить в канал {chat.id}")
            sent_msg = await asyncio.wait_for(bot.send_message(chat.id, text, reply_markup=kb, parse_mode="HTML"), timeout=15.0)
            logger.info(f"Сообщение отправлено, ID: {sent_msg.message_id}")
        except asyncio.TimeoutError:
            return web.json_response({"status": "error", "message": "❌ Таймаут отправки. Проверь права бота."})
        except Exception as e:
            logger.error(f"Ошибка отправки: {e}")
            return web.json_response({"status": "error", "message": f"❌ Ошибка отправки: {e}"})

        # Сохранение в БД
        try:
            db.create_giveaway(
                message_id=sent_msg.message_id, chat_id=chat.id, channel_title=chat.title,
                prize=prize, winners_count=winners, end_time=end_time_iso,
                end_type=end_type, target_participants=target_part,
                required_channels=req_channels, creator_id=user_id, giveaway_type=g_type
            )
            logger.info("Розыгрыш сохранен в БД")
        except Exception as e:
            logger.error(f"Ошибка БД: {e}")
            # Не возвращаем ошибку, так как сообщение уже отправлено

        return web.json_response({"status": "ok"})
    except Exception as e:
        logger.error(f"Критическая ошибка API: {e}")
        return web.json_response({"status": "error", "message": f"❌ Внутренняя ошибка: {e}"})

# API для покупки подписки
async def handle_buy_sub(request):
    try:
        data = await request.json()
        user_id = data.get("user_id")
        plan = data.get("plan")
        logger.info(f"Покупка подписки: user_id={user_id}, plan={plan}")
        
        plans = {"1day": 1, "7days": 7, "30days": 30, "forever": 36500}
        days = plans.get(plan, 1)
        until = datetime.now(pytz.utc) + timedelta(days=days)
        
        db.set_subscription(user_id, until.isoformat())
        return web.json_response({"status": "ok", "message": f"Подписка до {until.strftime('%Y-%m-%d')}"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)})

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', handle_index)
    app.router.add_get('/sub', handle_sub)
    app.router.add_post('/api/create_giveaway', handle_create_giveaway)
    app.router.add_post('/api/buy_sub', handle_buy_sub)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"Web server started on port {port}")

# --- ХЕНДЛЕРЫ БОТА ---
@router.message(Command("start"))
async def cmd_start(message: Message):
    user_id = message.from_user.id
    is_admin = (user_id == ADMIN_ID)
    has_sub = db.check_active_sub(user_id)
    
    if not has_sub and not is_admin:
        await message.answer(
            "❌ У вас нет активной подписки.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💎 Купить подписку", web_app=WebAppInfo(url=f"{BASE_URL}/sub"))]
            ])
        )
        return

    status_text = "👑 Админ" if is_admin else "✅ Подписка активна"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=f"{BASE_URL}/"))],
        [InlineKeyboardButton(text="💎 Моя подписка", web_app=WebAppInfo(url=f"{BASE_URL}/sub"))]
    ])
    await message.answer(f"👋 Привет!\nСтатус: {status_text}", reply_markup=kb)

async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)
    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
