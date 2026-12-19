import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone, time as dtime

import pytz
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

import db
import channel_conditions

logger = logging.getLogger(__name__)
MSK = pytz.timezone("Europe/Moscow")
DAYS = ["сегодня", "завтра", "послезавтра"]


def next_at(after: datetime, h: int, m: int) -> datetime:
    """Ближайший момент h:m по Москве, строго позже after."""
    after = after.astimezone(MSK)
    t = MSK.localize(datetime.combine(after.date(), dtime(h, m)))
    if t <= after:
        t = MSK.localize(datetime.combine(after.date() + timedelta(days=1), dtime(h, m)))
    return t


def label(dt: datetime, now: datetime | None = None) -> str:
    """'сегодня в 21:30' / 'завтра в 09:00' (по Москве)."""
    now = (now or datetime.now(timezone.utc)).astimezone(MSK)
    dt = dt.astimezone(MSK)
    d = (dt.date() - now.date()).days
    day = DAYS[d] if 0 <= d < len(DAYS) else dt.strftime("%d.%m")
    return f"{day} в {dt:%H:%M}"


def btn_text(g_type: str) -> str:
    return "⚡ КЛИК!" if g_type == "fast_click" else "🎁 Участвовать"


def build_text(p: dict) -> str:
    # всё, что ввёл пользователь, экранируем: иначе символы < > & ломают HTML-разметку и пост не уходит
    e = lambda v: html.escape(str(v if v is not None else ""))
    links = []
    for ch in p["req_channels"]:
        url = channel_conditions.url(ch)
        links.append(f'<a href="{html.escape(url, quote=True)}">{e(ch)}</a>' if url else e(ch))
    req = ("\n📌 <b>Условия:</b> подписка на " + ", ".join(links)
           + "\n<i>Подписки проверяются там, где это доступно боту.</i>") if links else ""
    mode = "⚡ <b>Первый нажавший забирает приз!</b>" if p["g_type"] == "fast_click" else f"👑 <b>Победителей:</b> {int(p['winners'])}"
    head = "⚡ <b>ФАСТ-КЛИК</b>" if p["g_type"] == "fast_click" else "🔥 <b>РОЗЫГРЫШ</b>"
    foot = "👇 Жми кнопку! Кто нажмёт первым, тот и победил" if p["g_type"] == "fast_click" else "👇 Жми кнопку ниже, чтобы участвовать!"
    return (f"{head}\n\n{e(p['post_text'])}\n\n🎁 <b>Приз:</b> {e(p['prize'])}\n{mode}\n{req}"
            f"\n\n{foot}")


async def publish(bot, p: dict):
    """Отправляет пост в канал и создаёт розыгрыш в базе. Возвращает id розыгрыша."""
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=btn_text(p["g_type"]), callback_data="join_giveaway")]])
    msg = await asyncio.wait_for(
        bot.send_message(p["chat_id"], build_text(p), reply_markup=kb, parse_mode="HTML"), timeout=15.0)
    gid = None
    try:
        gid = await asyncio.to_thread(
            db.create_giveaway,
            message_id=msg.message_id, chat_id=p["chat_id"], channel_title=p["channel_title"],
            prize=p["prize"], winners_count=p["winners"], end_time=p["end_time"],
            end_type=p["end_type"], target_participants=p["target_part"],
            required_channels=p["req_channels"], creator_id=p["creator_id"], giveaway_type=p["g_type"])
    except Exception as e:
        logger.error("Не удалось сохранить розыгрыш: %s", e)
    if not gid:  # поста без записи в базе быть не должно: убираем его из канала
        try:
            await bot.delete_message(p["chat_id"], msg.message_id)
        except Exception:
            pass
        raise RuntimeError("Не удалось сохранить розыгрыш в базе. Пост удалён, попробуйте ещё раз")
    try:  # кнопка-ссылка в бота: там открывается мини-апп участия
        me = await bot.get_me()
        await bot.edit_message_reply_markup(
            chat_id=p["chat_id"], message_id=msg.message_id,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=btn_text(p["g_type"]), url=f"https://t.me/{me.username}?start=join_{gid}")]]))
    except Exception as e:
        logger.error("Не удалось заменить кнопку: %s", e)
    return gid


def _mention(w: dict) -> str:
    name = str(w.get("username") or "Участник")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", name):
        return "@" + name
    return f'<a href="tg://user?id={w["user_id"]}">{html.escape(name)}</a>'


async def finish_now(bot, gw: dict):
    """Подводит итоги вручную: выбирает победителей, закрывает розыгрыш и публикует итоги в канале.
    Возвращает список победителей или None, если розыгрыш уже завершён кем-то другим."""
    gid = gw["id"]
    if not await asyncio.to_thread(db.claim_finish, gid):
        return None
    try:
        if gw.get("giveaway_type") == "fast_click":
            winners = await asyncio.to_thread(db.get_saved_winners, gid) or []
        else:
            winners = await asyncio.to_thread(db.get_random_winners, gid, gw.get("winners_count") or 1)
    except Exception:
        await asyncio.to_thread(db.reopen, gid)  # не оставляем розыгрыш закрытым без итогов
        raise
    prize = html.escape(str(gw.get("prize") or ""))
    if winners:
        lines = "\n".join(f"{i}. {_mention(w)}" for i, w in enumerate(winners, 1))
        title = "Победитель" if len(winners) == 1 else "Победители"
        text = f"🏆 <b>Итоги розыгрыша</b>\n\n🎁 Приз: {prize}\n\n<b>{title}:</b>\n{lines}\n\nПоздравляем!"
    else:
        text = f"🏁 <b>Розыгрыш завершён</b>\n\n🎁 Приз: {prize}\n\nУчастников не было, победителей нет."
    try:
        await bot.send_message(gw["chat_id"], text, parse_mode="HTML", reply_to_message_id=gw.get("message_id"))
    except Exception:
        try:  # пост могли удалить: отправляем без ответа
            await bot.send_message(gw["chat_id"], text, parse_mode="HTML")
        except Exception as e:
            logger.warning("итоги не отправлены: %s", e)
    return winners


async def _run_scheduled(bot, row: dict):
    sid, uid = row["id"], row["creator_id"]
    if not await asyncio.to_thread(db.update_scheduled, sid, {"status": "publishing"}, "pending"):
        return  # уже взят в работу или отменён

    async def fail(reason: str):
        await asyncio.to_thread(db.update_scheduled, sid, {"status": "failed", "error": reason[:300]})
        try:
            await bot.send_message(uid, f"❌ Не удалось опубликовать запланированный розыгрыш «{row.get('prize')}»: {reason}")
        except Exception:
            pass

    try:
        end_iso = row.get("end_time")
        if end_iso:
            end_dt = datetime.fromisoformat(str(end_iso).replace("Z", "+00:00"))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)
            if end_dt <= datetime.now(timezone.utc) + timedelta(seconds=30):
                return await fail("время итогов уже прошло")
        chat = await bot.get_chat(row["chat_id"])
        if (await bot.get_chat_member(chat.id, bot.id)).status not in ("administrator", "creator"):
            return await fail("бот больше не администратор канала")
        if (await bot.get_chat_member(chat.id, uid)).status not in ("administrator", "creator"):
            return await fail("вы больше не администратор канала")
        gid = await publish(bot, {
            "chat_id": chat.id, "channel_title": chat.title or row.get("channel_title"),
            "prize": row.get("prize"), "g_type": row.get("giveaway_type") or "random",
            "winners": row.get("winners_count") or 1, "end_type": row.get("end_type") or "time",
            "end_time": end_iso, "target_part": row.get("target_participants"),
            "req_channels": row.get("required_channels") or [], "post_text": row.get("post_text") or "Участвуйте!",
            "creator_id": uid})
        await asyncio.to_thread(db.update_scheduled, sid, {"status": "published", "giveaway_id": gid})
        try:
            await bot.send_message(uid, f"✅ Розыгрыш «{row.get('prize')}» опубликован в канале {chat.title}.")
        except Exception:
            pass
    except Exception as e:
        logger.exception("scheduled %s failed", sid)
        await fail(str(e))


async def scheduler_loop(get_bot):
    """Каждые 15 секунд публикует запланированные розыгрыши, у которых наступило время."""
    while True:
        try:
            bot = get_bot()
            if bot:
                now = datetime.now(timezone.utc).isoformat()
                for row in await asyncio.to_thread(db.get_due_scheduled, now):
                    await _run_scheduled(bot, row)
        except Exception as e:
            logger.warning("publisher loop: %s", e)
        await asyncio.sleep(15)
