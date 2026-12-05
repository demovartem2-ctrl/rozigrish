import asyncio
import logging
import os
import json
from datetime import datetime, timedelta
import pytz
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    WebAppInfo, LabeledPrice, PreCheckoutQuery
)
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

import db
import scheduler
import join_api

TOKEN = os.getenv("BOT_TOKEN")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "https://rozgirish-xpjl.onrender.com")
ADMIN_ID = 26

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot: Bot = None
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# --- ВЕБ-СЕРВЕР (Mini App создания и Mini App участия) ---
async def handle_index(request):
    with open("index.html", "r", encoding="utf-8") as f:
        return web.Response(text=f.read(), content_type='text/html')


async def handle_create_giveaway(request):
    try:
        data = await request.json()
        user = join_api.auth(request)
        user_id = user["id"] if user else None

        if not user_id:
            return web.json_response({"status": "error", "message": "❌ Не удалось определить аккаунт. Откройте «Создать розыгрыш» из чата с ботом."})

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
        except Exception:
            return web.json_response({"status": "error", "message": f"Не могу найти канал {channel}"})

        # создавать розыгрыш можно только в канале, где вы сами администратор
        try:
            cm = await bot.get_chat_member(chat_id=chat.id, user_id=int(user_id))
            if cm.status not in ["administrator", "creator"]:
                return web.json_response({"status": "error", "message": f"Вы не администратор канала {channel}. Розыгрыш можно создать только в своём канале."})
        except Exception:
            return web.json_response({"status": "error", "message": "Не удалось проверить, что вы администратор канала"})

        req_channels = [] if not req_channels_raw else [c.strip() for c in req_channels_raw.split(",") if c.strip()]
        # бот должен быть админом в каналах-условиях, иначе подписку не проверить и никто не сможет участвовать
        for rc in req_channels:
            try:
                rchat = await bot.get_chat(int(rc) if rc.lstrip("-").isdigit() else rc)
                rmem = await bot.get_chat_member(chat_id=rchat.id, user_id=bot.id)
                if rmem.status not in ["administrator", "creator"]:
                    return web.json_response({"status": "error", "message": f"Бот не админ в {rc}: без этого не проверить подписку"})
            except Exception:
                return web.json_response({"status": "error", "message": f"Не могу найти канал {rc}"})

        end_time_iso = None
        if end_type in ("time", "both") and end_time_str:
            try:
                h, m = map(int, end_time_str.split(":"))
                now = datetime.now(pytz.timezone('Europe/Moscow'))
                end_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                if end_time < now:
                    end_time += timedelta(days=1)
                end_time_iso = end_time.isoformat()
            except Exception:
                return web.json_response({"status": "error", "message": "Ошибка времени"})

        req_ch_str = f"\n📌 <b>Условия:</b> подписка на {', '.join(req_channels)}" if req_channels else ""
        mode_text = "⚡ <b>Первый нажавший забирает приз!</b>" if g_type == "fast_click" else f"👑 <b>Победителей:</b> {winners}"
        text = f"🔥 <b>РОЗЫГРЫШ</b>\n\n{post_text}\n\n🎁 <b>Приз:</b> {prize}\n{mode_text}\n{req_ch_str}\n\n👇 Жми кнопку ниже, чтобы участвовать!"

        # Временная кнопка: ссылку с id розыгрыша можно собрать только после записи в базу
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
        ])

        try:
            sent_msg = await asyncio.wait_for(bot.send_message(chat.id, text, reply_markup=kb, parse_mode="HTML"), timeout=15.0)
        except asyncio.TimeoutError:
            return web.json_response({"status": "error", "message": "❌ Таймаут отправки."})

        gid = db.create_giveaway(
            message_id=sent_msg.message_id, chat_id=chat.id, channel_title=chat.title,
            prize=prize, winners_count=winners, end_time=end_time_iso,
            end_type=end_type, target_participants=target_part,
            required_channels=req_channels, creator_id=int(user_id), giveaway_type=g_type
        )

        # Заменяем кнопку на ссылку в бота -> там открывается Mini App участия
        if gid:
            try:
                me = await bot.get_me()
                await bot.edit_message_reply_markup(
                    chat_id=chat.id, message_id=sent_msg.message_id,
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="🎁 Участвовать", url=f"https://t.me/{me.username}?start=join_{gid}")]
                    ])
                )
            except Exception as e:
                logger.error(f"Не удалось заменить кнопку: {e}")

        return web.json_response({"status": "ok"})
    except Exception as e:
        logger.error(f"Критическая ошибка API: {e}")
        return web.json_response({"status": "error", "message": str(e)})


async def start_web_server():
    app = web.Application()
    join_api.setup(app, lambda: bot, ADMIN_ID)
    app.router.add_get('/', handle_index)
    app.router.add_post('/api/create_giveaway', handle_create_giveaway)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"Web server started on port {port}")


# --- ОПЛАТА В ЧАТЕ (Telegram Stars) ---

async def send_sub(message: Message, uid: int):
    await message.answer(
        "💎 <b>Тариф для создания розыгрышей</b>\n\nВыберите срок и оплатите звёздами ⭐ прямо в приложении.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💎 Выбрать тариф", web_app=WebAppInfo(url=f"{BASE_URL}/sub?{join_api.url_auth(uid)}"))]
        ])
    )


@router.message(Command("sub"))
async def cmd_sub(message: Message):
    await send_sub(message, message.from_user.id)


@router.callback_query(F.data.startswith("buy_sub_"))
async def process_buy_sub(callback: CallbackQuery):
    plan = callback.data.replace("buy_sub_", "")

    plans = {
        "1day": {"days": 1, "stars": 150, "title": "Подписка на 1 день"},
        "7days": {"days": 7, "stars": 500, "title": "Подписка на 7 дней"},
        "30days": {"days": 30, "stars": 1500, "title": "Подписка на 30 дней"},
        "forever": {"days": 36500, "stars": 3000, "title": "Подписка навсегда"}
    }
    p = plans.get(plan)
    if not p:
        await callback.answer("Неверный тариф", show_alert=True)
        return

    try:
        await bot.send_invoice(
            chat_id=callback.from_user.id,
            title=p["title"],
            description=f"Доступ к созданию розыгрышей на {p['days']} дней",
            payload=f"sub_{callback.from_user.id}_{plan}",
            provider_token="",  # Для Stars оставляем пустым
            currency="XTR",
            prices=[LabeledPrice(label=p["title"], amount=p["stars"])],
            start_parameter="sub_payment"
        )
        await callback.answer()
    except Exception as e:
        logger.error(f"Ошибка отправки инвойса: {e}")
        await callback.answer(f"Ошибка: {e}", show_alert=True)


# Подтверждение перед оплатой (обязательно)
@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


# Успешная оплата
@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    sp = message.successful_payment
    payload = sp.invoice_payload  # "sub_USERID_PLAN"
    parts = payload.split("_")

    if len(parts) >= 3 and parts[0] == "sub":
        plan = parts[2]
        plans = {"1day": 1, "7days": 7, "30days": 30, "forever": 36500}
        days = plans.get(plan, 1)
        base = datetime.now(pytz.utc)
        try:  # продлеваем от текущего срока, если подписка ещё активна
            cur = db.get_subscription(message.from_user.id)
            if cur and cur.get("sub_until"):
                old = datetime.fromisoformat(cur["sub_until"].replace("Z", "+00:00"))
                if old > base:
                    base = old
        except Exception:
            pass
        until = base + timedelta(days=days)

        db.set_subscription(message.from_user.id, until.isoformat())
        await message.answer(f"✅ Оплата получена! Подписка активирована до {until.strftime('%Y-%m-%d')}.")
    else:
        await message.answer("✅ Оплата получена, но не удалось определить тариф.")


# --- УЧАСТИЕ (старая кнопка в постах, оставлена для совместимости) ---
@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Розыгрыш уже завершен!", show_alert=True)
        return

    req_channels = gw.get("required_channels") or []
    is_sub, not_sub = await check_subscription(callback.from_user.id, req_channels)

    if not is_sub:
        await callback.answer(f"❌ Ты не подписан на: {', '.join(not_sub)}. Подпишись и нажми снова!", show_alert=True)
        return

    if gw.get('giveaway_type') == 'fast_click':
        added = db.add_participant(gw["id"], callback.from_user.id, callback.from_user.username or callback.from_user.full_name)
        if added:
            db.finish_giveaway(gw["id"])
            db.save_winners(gw["id"], [{"user_id": callback.from_user.id, "username": callback.from_user.username or callback.from_user.full_name}])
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
    if not channels:
        return True, []
    not_sub = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status in ["left", "kicked"]:
                not_sub.append(ch)
        except Exception:
            not_sub.append(ch)
    return len(not_sub) == 0, not_sub


@router.message(Command("start"))
async def cmd_start(message: Message, command: CommandObject):
    # Участник пришёл из поста: открываем Mini App участия (подписка бота не нужна)
    arg = command.args or ""
    if arg.startswith("join_"):
        gid = arg[5:]
        label = "🎲 Участвовать"
        try:
            row = db.supabase.table("giveaways").select("status").eq("id", int(gid)).execute()
            if row.data and row.data[0].get("status") != "active":
                label = "🏆 Посмотреть итоги"
        except Exception:
            pass
        await message.answer(
            "🎁 Откройте розыгрыш:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=label, web_app=WebAppInfo(url=f"{BASE_URL}/join?g={gid}&{join_api.url_auth(message.from_user.id)}"))]
            ])
        )
        return

    user_id = message.from_user.id
    is_admin = (user_id == ADMIN_ID)
    has_sub = db.check_active_sub(user_id)

    if not has_sub and not is_admin:
        await message.answer(
            "❌ У вас нет подписки.\nКупите её: /sub",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💎 Купить подписку", web_app=WebAppInfo(url=f"{BASE_URL}/sub?{join_api.url_auth(user_id)}"))]
            ])
        )
        return

    rows = [
        [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=f"{BASE_URL}/?{join_api.url_auth(user_id)}"))],
        [InlineKeyboardButton(text="💎 Моя подписка", web_app=WebAppInfo(url=f"{BASE_URL}/sub?{join_api.url_auth(user_id)}"))],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", web_app=WebAppInfo(url=f"{BASE_URL}/admin?{join_api.url_auth(user_id)}"))])
    await message.answer(
        f"👋 Привет! Статус: {'👑 Админ' if is_admin else '✅ Подписка'}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )


# --- АДМИН-КОМАНДЫ (только ADMIN_ID) ---
@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\nКоманды:\n/give ID дни — выдать подписку (или /give ID forever)\n/revoke ID — забрать подписку",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⚙️ Открыть панель", web_app=WebAppInfo(url=f"{BASE_URL}/admin?{join_api.url_auth(ADMIN_ID)}"))]
        ])
    )


@router.message(Command("give"))
async def cmd_give(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (command.args or "").split()
    days = 0
    if len(parts) == 2 and parts[1].lower() in ("forever", "навсегда"):
        days = 36500
    elif len(parts) == 2 and parts[1].isdigit():
        days = int(parts[1])
    if len(parts) != 2 or not 1 <= days <= 36500:
        await message.answer("Формат: /give ID дни\nПример: /give 123456789 30\nНавсегда: /give 123456789 forever")
        return
    uid = await join_api.resolve_user(bot, parts[0])
    if not uid:
        await message.answer("Не нашёл пользователя. Укажите числовой ID или @username участника розыгрыша.")
        return
    until = await asyncio.to_thread(join_api.grant, uid, days)
    note = ""
    try:
        await bot.send_message(uid, f"🎁 Администратор выдал вам подписку до {until.strftime('%d.%m.%Y')}.")
    except Exception:
        note = "\n(пользователь не получил уведомление: он не запускал бота)"
    await message.answer(f"✅ Подписка для {uid} до {until.strftime('%d.%m.%Y')}{note}")


@router.message(Command("revoke"))
async def cmd_revoke(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID:
        return
    arg = (command.args or "").strip()
    uid = await join_api.resolve_user(bot, arg) if arg else None
    if not uid:
        await message.answer("Формат: /revoke ID или @username")
        return
    await asyncio.to_thread(db.set_subscription, uid, datetime.now(pytz.utc).isoformat())
    await message.answer(f"✅ Подписка у {uid} отозвана")


@router.callback_query(F.data == "show_sub_menu")
async def show_sub_menu(callback: CallbackQuery):
    await send_sub(callback.message, callback.from_user.id)
    await callback.answer()


async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)
    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    asyncio.create_task(join_api.results_watcher(lambda: bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
