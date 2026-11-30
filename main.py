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
    with open("index.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_sub(request):
    with open("subscription.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_join(request):
    with open("join.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_create_giveaway(request):
    try:
        data = await request.json()
        logger.info(f"Данные: {data}")
        
        user_id = data.get("user_id")
        if not user_id:
            return web.json_response({"status": "error", "message": "❌ Не удалось получить ID пользователя."})

        if int(user_id) != ADMIN_ID and not db.check_active_sub(int(user_id)):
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

        try:
            chat = await bot.get_chat(channel)
            member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
            if member.status not in ["administrator", "creator"]:
                return web.json_response({"status": "error", "message": f"Бот не админ в канале {channel}"})
        except Exception as e:
            return web.json_response({"status": "error", "message": f"Не могу найти канал {channel}"})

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
            [InlineKeyboardButton(text="🎁 Участвовать", web_app=WebAppInfo(url=f"{BASE_URL}/join?chat_id={chat.id}&msg_id={data.get('msg_id')}&user_id={user_id}"))]
        ])
        # Примечание: msg_id мы узнаем только после отправки, поэтому используем chat.id и заглушку.
        # Для простоты сделаем так: в реальном коде нужно сначала отправить, потом обновить кнопку.
        # Но мы используем trick: отправляем сообщение, получаем ID, создаем кнопку.
        
        try:
            sent_msg = await asyncio.wait_for(bot.send_message(chat.id, text, parse_mode="HTML"), timeout=15.0)
        except asyncio.TimeoutError:
            return web.json_response({"status": "error", "message": "❌ Таймаут отправки. Проверь права бота."})
        
        # Теперь обновляем кнопку с реальным ID сообщения
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Участвовать", web_app=WebAppInfo(url=f"{BASE_URL}/join?chat_id={chat.id}&msg_id={sent_msg.message_id}&user_id={user_id}"))]
        ])
        await bot.edit_message_reply_markup(chat.id, sent_msg.message_id, reply_markup=kb)

        db.create_giveaway(
            message_id=sent_msg.message_id, chat_id=chat.id, channel_title=chat.title,
            prize=prize, winners_count=winners, end_time=end_time_iso,
            end_type=end_type, target_participants=target_part,
            required_channels=req_channels, creator_id=int(user_id), giveaway_type=g_type
        )
        return web.json_response({"status": "ok"})
    except Exception as e:
        logger.error(f"Критическая ошибка API: {e}")
        return web.json_response({"status": "error", "message": str(e)})

async def handle_buy_sub(request):
    try:
        data = await request.json()
        user_id = data.get("user_id")
        plan = data.get("plan")
        
        if not user_id:
            return web.json_response({"status": "error", "message": "ID не получен"})

        plans = {"1day": 1, "7days": 7, "30days": 30, "forever": 36500}
        days = plans.get(plan, 1)
        until = datetime.now(pytz.utc) + timedelta(days=days)
        
        db.set_subscription(int(user_id), until.isoformat())
        return web.json_response({"status": "ok", "message": f"Подписка до {until.strftime('%Y-%m-%d')}"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)})

async def handle_join_api(request):
    try:
        data = await request.json()
        chat_id = data.get("chat_id")
        msg_id = data.get("msg_id")
        user_id = data.get("user_id")

        if not chat_id or not msg_id or not user_id:
            return web.json_response({"status": "error", "message": "Ошибка данных"})

        gw = db.get_active_giveaway(int(msg_id), int(chat_id))
        if not gw:
            return web.json_response({"status": "error", "message": "Розыгрыш не найден или завершен."})

        req_channels = gw.get("required_channels") or []
        is_sub, not_sub = await check_subscription(int(user_id), req_channels)
        
        if not is_sub:
            return web.json_response({
                "status": "error", 
                "message": f"❌ Ты не подписан на: {', '.join(not_sub)}",
                "need_sub": True
            })

        added = db.add_participant(gw["id"], int(user_id), "User")
        
        if added:
            if gw.get('giveaway_type') == 'fast_click':
                db.finish_giveaway(gw["id"])
                await bot.send_message(gw['chat_id'], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: <a href='tg://user?id={user_id}'>Победитель</a>", parse_mode="HTML")
                return web.json_response({"status": "ok", "message": "⚡ ТЫ ПОБЕДИЛ! Забирай приз!"})
            else:
                return web.json_response({"status": "ok", "message": "✅ Ты успешно участвуешь! Удачи! 🍀"})
        else:
            return web.json_response({"status": "error", "message": "Ты уже участвуешь в этом розыгрыше!"})

    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)})

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', handle_index)
    app.router.add_get('/sub', handle_sub)
    app.router.add_get('/join', handle_join)
    app.router.add_post('/api/create_giveaway', handle_create_giveaway)
    app.router.add_post('/api/buy_sub', handle_buy_sub)
    app.router.add_post('/api/join_giveaway', handle_join_api)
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
                [InlineKeyboardButton(text="💎 Купить подписку", web_app=WebAppInfo(url=f"{BASE_URL}/sub?user_id={user_id}"))]
            ])
        )
        return

    status_text = "👑 Админ" if is_admin else "✅ Подписка активна"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=f"{BASE_URL}/?user_id={user_id}"))],
        [InlineKeyboardButton(text="💎 Моя подписка", web_app=WebAppInfo(url=f"{BASE_URL}/sub?user_id={user_id}"))]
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
