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
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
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

# --- ВЕБ-СЕРВЕР (только для отдачи HTML для создания) ---
async def handle_index(request):
    with open("index.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_sub(request):
    with open("subscription.html", "r", encoding="utf-8") as f: 
        return web.Response(text=f.read(), content_type='text/html')

async def handle_create_giveaway(request):
    try:
        data = await request.json()
        user_id = data.get("user_id")
        
        # Если user_id None - берем из заголовка или ставим дефолт
        if not user_id:
            return web.json_response({"status": "error", "message": "❌ Ошибка ID пользователя."})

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

        # ОБЫЧНАЯ CALLBACK КНОПКА (не WebApp)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
        ])

        try:
            sent_msg = await asyncio.wait_for(bot.send_message(chat.id, text, reply_markup=kb, parse_mode="HTML"), timeout=15.0)
        except asyncio.TimeoutError:
            return web.json_response({"status": "error", "message": "❌ Таймаут отправки."})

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

# --- ОБРАБОТКА ПОДПИСКИ (ВНУТРИ БОТА) ---
class SubForm(StatesGroup):
    choosing_plan = State()

@router.message(Command("sub"))
async def cmd_sub(message: Message):
    await message.answer(
        "💎 <b>Выберите тариф подписки:</b>\n\n"
        "1 день — 150 ⭐\n"
        "7 дней — 500 ⭐\n"
        "30 дней — 1500 ⭐\n"
        "Навсегда — 3000 ⭐",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="1 день (150 ⭐)", callback_data="buy_1day")],
            [InlineKeyboardButton(text="7 дней (500 ⭐)", callback_data="buy_7days")],
            [InlineKeyboardButton(text="30 дней (1500 ⭐)", callback_data="buy_30days")],
            [InlineKeyboardButton(text="Навсегда (3000 ⭐)", callback_data="buy_forever")]
        ])
    )

@router.callback_query(F.data.startswith("buy_"))
async def process_buy(callback: CallbackQuery):
    plan = callback.data.replace("buy_", "")
    user_id = callback.from_user.id
    
    plans = {"1day": 1, "7days": 7, "30days": 30, "forever": 36500}
    days = plans.get(plan, 1)
    until = datetime.now(pytz.utc) + timedelta(days=days)
    
    db.set_subscription(user_id, until.isoformat())
    
    await callback.message.edit_text(f"✅ Подписка активирована до {until.strftime('%Y-%m-%d')}!")
    await callback.answer("Успешно!")

# --- УЧАСТИЕ (ЧЕРЕЗ КНОПКУ В КАНАЛЕ) ---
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

async def check_subscription(user_id: int, channels: list):
    if not channels: return True, []
    not_sub = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status in ["left", "kicked"]: not_sub.append(ch)
        except Exception: not_sub.append(ch)
    return len(not_sub) == 0, not_sub

@router.message(Command("start"))
async def cmd_start(message: Message):
    user_id = message.from_user.id
    is_admin = (user_id == ADMIN_ID)
    has_sub = db.check_active_sub(user_id)
    
    if not has_sub and not is_admin:
        await message.answer(
            "❌ У вас нет подписки.\nКупите её: /sub",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💎 Купить", callback_data="show_sub_menu")]
            ])
        )
        return

    await message.answer(f"👋 Привет! Статус: {'👑 Админ' if is_admin else '✅ Подписка'}", 
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                             [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=f"{BASE_URL}/?user_id={user_id}"))],
                             [InlineKeyboardButton(text="💎 Моя подписка", callback_data="show_sub_menu")]
                         ]))

@router.callback_query(F.data == "show_sub_menu")
async def show_sub_menu(callback: CallbackQuery):
    await callback.message.answer(
        "💎 Выберите тариф:\n1 день — 150 ⭐\n7 дней — 500 ⭐\n30 дней — 1500 ⭐\nНавсегда — 3000 ⭐",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="1 день (150 ⭐)", callback_data="buy_1day")],
            [InlineKeyboardButton(text="7 дней (500 ⭐)", callback_data="buy_7days")],
            [InlineKeyboardButton(text="30 дней (1500 ⭐)", callback_data="buy_30days")],
            [InlineKeyboardButton(text="Навсегда (3000 ⭐)", callback_data="buy_forever")]
        ])
    )
    await callback.answer()

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', handle_index)
    app.router.add_get('/sub', handle_sub)
    app.router.add_post('/api/create_giveaway', handle_create_giveaway)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"Web server started on port {port}")

async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)
    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
