import asyncio
import json
import logging
import os
from datetime import datetime
import pytz
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    WebAppInfo, PreCheckoutQuery, BotCommand
)
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

import db
import scheduler
import join_api
import publisher
import channel_conditions
import giveaway_photo
from postgrest.exceptions import APIError

TOKEN = os.getenv("BOT_TOKEN")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "https://rozgirish-xpjl.onrender.com")
ADMIN_ID = int(os.getenv("ADMIN_ID", "26"))  # лучше задать свой ID в переменной ADMIN_ID на Render

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot: Bot = None
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

END_TYPES = ("time", "participants", "both", "manual")
G_TYPES = ("random", "fast_click")


# --- ВЕБ-СЕРВЕР (Mini App создания и Mini App участия) ---
async def handle_index(request):
    with open("index.html", "r", encoding="utf-8") as f:
        return web.Response(text=f.read(), content_type='text/html')


async def handle_health(request):
    return web.Response(text="ok")


async def handle_photo_preview(request):
    if not join_api.auth_strict(request):
        return web.json_response({"message": "Откройте «Создать розыгрыш» из чата с ботом"}, status=401)
    try:
        raw = await giveaway_photo.read_bounded(request.content.read, giveaway_photo.MAX_UPLOAD,
                                                "Фото должно быть не больше 15 МБ")
        photo = await giveaway_photo.normalize(raw)
    except giveaway_photo.PhotoError as exc:
        return web.json_response({"message": str(exc)}, status=400)
    return web.Response(body=photo, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def _photo_form(request):
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "data":
        raise giveaway_photo.PhotoError("Не удалось прочитать данные розыгрыша")
    raw_data = await giveaway_photo.read_bounded(field.read_chunk, 32768, "Данные розыгрыша слишком длинные")
    data = json.loads(raw_data)
    field = await reader.next()
    if not isinstance(data, dict) or field is None or field.name != "photo":
        raise giveaway_photo.PhotoError("Выберите фото заново")
    photo = await giveaway_photo.read_bounded(field.read_chunk, giveaway_photo.MAX_UPLOAD,
                                              "Фото должно быть не больше 15 МБ")
    return data, photo


async def handle_create_giveaway(request):
    def err(msg):
        return web.json_response({"status": "error", "message": msg})

    try:
        with_photo = request.content_type == "multipart/form-data"
        user = join_api.auth_strict(request) if with_photo else join_api.auth(request)
        if not user:
            return err("❌ Не удалось определить аккаунт. Откройте «Создать розыгрыш» из чата с ботом.")
        raw_photo = None
        if not with_photo:
            data = await request.json()
        else:
            if request.content_length and request.content_length > giveaway_photo.MAX_UPLOAD + 65536:
                return err("Фото должно быть не больше 15 МБ")
            try:
                data, raw_photo = await _photo_form(request)
            except (TypeError, ValueError, AssertionError) as exc:
                return err(str(exc) if isinstance(exc, giveaway_photo.PhotoError) else "Не удалось прочитать фото. Выберите его заново.")
        user_id = int(user["id"])

        channel = str(data.get("channel", "")).strip()
        if not channel:
            return err("❌ Не указан канал")

        prize = str(data.get("prize") or "").strip()[:200]
        if not prize:
            return err("Укажите, что разыгрываем")
        g_type = data.get("type", "random")
        if g_type not in G_TYPES:
            g_type = "random"
        try:
            winners = max(1, min(50, int(data.get("winners", 1))))
        except (TypeError, ValueError):
            winners = 1
        if g_type == "fast_click":
            winners = 1
        end_type = data.get("endType", "time")
        if end_type not in END_TYPES:
            return err("Неверный способ завершения")
        if g_type == "fast_click":  # фаст-клик не зависит от времени и числа участников
            end_type, winners = "manual", 1
        end_time_str = data.get("endTime", "")
        req_channels_raw = str(data.get("reqChannels", "") or "")
        post_text = str(data.get("postText") or "Участвуйте!").strip()[:1500] or "Участвуйте!"

        target_part = None
        if end_type in ("participants", "both"):
            try:
                target_part = int(data.get("targetPart"))
            except (TypeError, ValueError):
                return err("Укажите число участников, от 2")
            if target_part < 2:
                return err("Число участников должно быть от 2")

        try:
            chat = await bot.get_chat(int(channel) if channel.lstrip("-").isdigit() else channel)
            member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
            if member.status not in ["administrator", "creator"]:
                return err(f"Бот не админ в канале {channel}")
        except Exception:
            return err(f"Не могу найти канал {channel}")

        # создавать розыгрыш можно только в канале, где вы сами администратор
        try:
            cm = await bot.get_chat_member(chat_id=chat.id, user_id=user_id)
            if cm.status not in ["administrator", "creator"]:
                return err(f"Вы не администратор канала {channel}. Розыгрыш можно создать только в своём канале.")
        except Exception:
            return err("Не удалось проверить, что вы администратор канала")

        req_channels = [] if not req_channels_raw else [c.strip() for c in req_channels_raw.split(",") if c.strip()]
        if len(req_channels) > 10:
            return err("Слишком много обязательных подписок (максимум 10)")
        # Для каналов-условий админка бота не нужна. Проверяем формат, не доступ.
        try:
            req_channels = list(dict.fromkeys(channel_conditions.normalize(c) for c in req_channels))
        except ValueError as exc:
            return err(str(exc))

        # --- время публикации и итогов (по Москве); итоги всегда позже публикации ---
        now = datetime.now(pytz.utc)
        publish_at = None
        if data.get("publishMode") == "at":
            try:
                ph, pm = map(int, str(data.get("publishTime", "")).split(":"))
                publish_at = publisher.next_at(now, ph, pm)
            except Exception:
                return err("Ошибка времени публикации")
        base = publish_at or now
        end_dt = None
        if end_type in ("time", "both"):
            try:
                h, mi = map(int, str(end_time_str).split(":"))
            except Exception:
                return err("Укажите время завершения")
            end_dt = publisher.next_at(base, h, mi)
            if (end_dt - base).total_seconds() < 60:
                return err("Итоги должны быть минимум через минуту после публикации")
        end_time_iso = end_dt.isoformat() if end_dt else None

        plan = {"publish": publisher.label(publish_at, now) if publish_at else None,
                "end": publisher.label(end_dt, now) if end_dt else None}

        post = {
            "chat_id": chat.id, "channel_title": chat.title, "prize": prize, "g_type": g_type,
            "winners": winners, "end_type": end_type, "end_time": end_time_iso,
            "target_part": target_part, "req_channels": req_channels, "post_text": post_text,
            "creator_id": user_id}
        if raw_photo is not None:
            post["photo"] = await giveaway_photo.normalize(raw_photo)
            publisher.validate_caption(publisher.build_text(post))

        if publish_at:
            photo_key = None
            try:
                if with_photo:
                    photo_key = await asyncio.to_thread(giveaway_photo.put_scheduled, user_id, post["photo"])
                sid = await asyncio.to_thread(db.add_scheduled, {
                    "creator_id": user_id, "chat_id": chat.id, "channel_title": chat.title,
                    "prize": prize, "giveaway_type": g_type, "winners_count": winners,
                    "end_type": end_type, "end_time": end_time_iso, "target_participants": target_part,
                    "required_channels": req_channels, "post_text": giveaway_photo.pack_text(post_text, photo_key),
                    "publish_at": publish_at.isoformat()})
                if not sid:
                    raise RuntimeError("No scheduled row returned")
            except Exception as exc:
                # On a connection failure, the insert may have succeeded. Leave the photo
                # intact rather than break a possibly committed scheduled post.
                if photo_key and isinstance(exc, APIError):
                    await asyncio.to_thread(giveaway_photo.delete_scheduled, user_id, photo_key)
                logger.error("Не удалось запланировать: %s", type(exc).__name__)
                return err("Не удалось подтвердить расписание. Перед повтором проверьте «Мои розыгрыши».")
            return web.json_response({"status": "ok", "scheduled": True, "plan": plan})

        try:
            await publisher.publish(bot, post)
        except asyncio.TimeoutError:
            return err("❌ Таймаут отправки.")
        return web.json_response({"status": "ok", "scheduled": False, "plan": plan})
    except giveaway_photo.PhotoError as exc:
        return err(str(exc))
    except Exception as exc:
        logger.error("Ошибка создания розыгрыша: %s", type(exc).__name__)
        return err("Не удалось опубликовать розыгрыш. Проверьте права бота и канал перед повтором.")


async def start_web_server():
    app = web.Application()
    join_api.setup(app, lambda: bot, ADMIN_ID)
    app.router.add_get('/', handle_index)
    app.router.add_get('/health', handle_health)
    app.router.add_post('/api/create_giveaway', handle_create_giveaway)
    app.router.add_post('/api/create_giveaway/photo_preview', handle_photo_preview)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"Web server started on port {port}")


# --- ПОЖЕРТВОВАНИЯ (Telegram Stars) ---

@router.message(Command("donate"))
async def cmd_donate(message: Message):
    await message.answer(
        "💖 <b>Поддержать проект</b>\n\nСервис бесплатный. Если он вам полезен, можно отправить пожертвование звёздами ⭐. Это помогает развивать бота.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💖 Поддержать", web_app=WebAppInfo(url=f"{BASE_URL}/donate?{join_api.url_auth(message.from_user.id)}"))]
        ])
    )


# Старые кнопки подписки в прежних сообщениях: подписок больше нет
@router.callback_query(F.data.startswith("buy_sub_") | (F.data == "show_sub_menu"))
async def old_sub_buttons(callback: CallbackQuery):
    await callback.answer("Подписок больше нет: сервис бесплатный. Поддержать проект можно командой /donate", show_alert=True)


# Подтверждение перед оплатой (обязательно)
@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


# Успешная оплата: записываем пожертвование
@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    sp = message.successful_payment
    u = message.from_user
    await asyncio.to_thread(db.add_donation, u.id, u.username or u.full_name, sp.total_amount, sp.telegram_payment_charge_id)
    await message.answer(f"💖 Спасибо за поддержку! Получено {sp.total_amount} ⭐")
    try:
        who = f"@{u.username}" if u.username else u.full_name
        await bot.send_message(ADMIN_ID, f"💖 Пожертвование: {sp.total_amount} ⭐ от {who} (ID {u.id})")
    except Exception:
        pass


# --- УЧАСТИЕ (старая кнопка в постах, оставлена для совместимости) ---
@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    gw = db.get_active_giveaway(callback.message.message_id, callback.message.chat.id)
    if not gw:
        await callback.answer("Розыгрыш уже завершен!", show_alert=True)
        return

    if gw.get("entries_closed"):
        await callback.answer("⏸ Организатор приостановил приём участников", show_alert=True)
        return
    if db.is_banned(gw["id"], callback.from_user.id):
        await callback.answer("🚫 Вам запрещено участвовать в этом розыгрыше", show_alert=True)
        return

    req_channels = gw.get("required_channels") or []
    is_sub, not_sub = await check_subscription(callback.from_user.id, req_channels)

    if not is_sub:
        await callback.answer(f"❌ Ты не подписан на: {', '.join(not_sub)}. Подпишись и нажми снова!", show_alert=True)
        return

    name = callback.from_user.username or callback.from_user.full_name
    if gw.get('giveaway_type') == 'fast_click':
        added = db.add_participant(gw["id"], callback.from_user.id, name)
        if added and db.claim_finish(gw["id"]):  # атомарно: победить может только один
            db.save_winners(gw["id"], [{"user_id": callback.from_user.id, "username": name}])
            winner_name = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
            await callback.answer("⚡ ТЫ ПОБЕДИЛ!", show_alert=True)
            await bot.send_message(gw['chat_id'], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {winner_name}", parse_mode="HTML")
        else:
            if added:
                db.remove_participant(gw["id"], callback.from_user.id)
            await callback.answer("❌ Опоздал! Кто-то уже забрал приз.", show_alert=True)
        return

    added = db.add_participant(gw["id"], callback.from_user.id, name)
    if added:
        await callback.answer("✅ Ты участвуешь! Удачи! 🍀", show_alert=True)
    else:
        await callback.answer("Ты уже участвуешь! 😉", show_alert=True)


async def check_subscription(user_id: int, channels: list):
    res = await channel_conditions.check_all(bot, user_id, channels)
    not_sub = [ch for ch, status in res.items() if status is False or status is None]
    return not not_sub, not_sub


def main_menu(user_id: int) -> InlineKeyboardMarkup:
    auth = join_api.url_auth(user_id)
    rows = [
        [InlineKeyboardButton(text="🛠 Создать розыгрыш", web_app=WebAppInfo(url=f"{BASE_URL}/?{auth}"))],
        [InlineKeyboardButton(text="📋 Мои розыгрыши", web_app=WebAppInfo(url=f"{BASE_URL}/my?{auth}"))],
        [InlineKeyboardButton(text="🎟 Мои билеты", web_app=WebAppInfo(url=f"{BASE_URL}/tickets"))],
        [InlineKeyboardButton(text="💖 Поддержать проект", web_app=WebAppInfo(url=f"{BASE_URL}/donate?{auth}"))],
    ]
    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", web_app=WebAppInfo(url=f"{BASE_URL}/admin?{auth}"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("start"))
async def cmd_start(message: Message, command: CommandObject):
    # Участник пришёл из поста: открываем Mini App участия (подписка бота не нужна)
    arg = command.args or ""
    if arg.startswith("join_"):
        gid = arg[5:]
        if not gid.isdigit():
            await message.answer("Ссылка на розыгрыш повреждена. Откройте розыгрыш из поста ещё раз.")
            return
        label = "🎲 Участвовать"
        try:
            row = db.supabase.table("giveaways").select("status,giveaway_type").eq("id", int(gid)).execute()
            if row.data and row.data[0].get("giveaway_type") == "fast_click":
                label = "⚡ КЛИК!"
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

    await message.answer(
        "👋 Привет! Здесь можно создавать розыгрыши в своих каналах. Сервис бесплатный.",
        reply_markup=main_menu(message.from_user.id)
    )


@router.message(Command("menu", "create", "my"))
async def cmd_menu(message: Message):
    await message.answer("Выберите действие:", reply_markup=main_menu(message.from_user.id))


@router.message(Command("tickets"))
async def cmd_tickets(message: Message):
    if message.chat.type != "private":
        await message.answer("Откройте личный чат с ботом и отправьте /tickets — история участия видна только вам.")
        return
    await message.answer("🎟 Здесь ваши билеты и итоги розыгрышей.", reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Открыть мои билеты", web_app=WebAppInfo(
            url=f"{BASE_URL}/tickets"))]]))


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "ℹ️ <b>Как это работает</b>\n\n"
        "1. Добавьте бота администратором в свой канал.\n"
        "2. Нажмите «Создать розыгрыш», заполните поля и опубликуйте.\n"
        "3. В «Моих розыгрышах» можно поставить приём участников на паузу, исключить человека, "
        "завершить розыгрыш досрочно и получить список участников.\n\n"
        "Участвовали в розыгрыше? /tickets покажет ваши билеты и итоги.\n\n"
        "Команды: /start, /menu, /tickets, /donate, /help",
        parse_mode="HTML", reply_markup=main_menu(message.from_user.id)
    )


# --- АДМИН (только ADMIN_ID) ---
@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\nПожертвования, организаторы и блокировки.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⚙️ Открыть панель", web_app=WebAppInfo(url=f"{BASE_URL}/admin?{join_api.url_auth(ADMIN_ID)}"))]
        ])
    )


async def main():
    global bot
    session = AiohttpSession(api=TelegramAPIServer.from_base('https://31.76.29.36:8081'))
    bot = Bot(token=TOKEN, session=session)
    asyncio.create_task(start_web_server())
    asyncio.create_task(scheduler.check_giveaways(bot))
    asyncio.create_task(join_api.results_watcher(lambda: bot))
    asyncio.create_task(publisher.scheduler_loop(lambda: bot))
    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="menu", description="Создать розыгрыш и мои розыгрыши"),
            BotCommand(command="tickets", description="Мои билеты и итоги розыгрышей"),
            BotCommand(command="donate", description="Поддержать проект"),
            BotCommand(command="help", description="Как это работает"),
        ])
    except Exception as e:
        logger.warning("set_my_commands: %s", e)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
