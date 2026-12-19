import os
import json
import time
import hmac
import hashlib
import random
import asyncio
import csv
import io
import logging
import re
from datetime import datetime, timezone, timedelta
import pytz
from urllib.parse import parse_qsl
from aiohttp import web
import db
import publisher
import giveaway_photo
import channel_conditions
from aiogram.types import LabeledPrice, InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile

TOKEN = os.getenv("BOT_TOKEN")
logger = logging.getLogger(__name__)


def verify(init_data: str):
    """Проверяет подпись Telegram initData, возвращает dict пользователя или None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if time.time() - int(pairs.get("auth_date", 0)) > 86400:
            return None
        return json.loads(pairs["user"])
    except Exception:
        return None


def _iso(v):
    """end_time из базы -> ISO в UTC. Если пояс не указан, считаем время московским."""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = pytz.timezone("Europe/Moscow").localize(d)
        return d.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def sign(uid) -> str:
    return hmac.new(b"rozigrish:" + TOKEN.encode(), str(uid).encode(), hashlib.sha256).hexdigest()[:32]


def url_auth(uid) -> str:
    """Подписанные параметры для ссылок на Mini App (работают даже если клиент не отдаёт initData)."""
    return f"u={uid}&s={sign(uid)}"


STRICT = os.getenv("STRICT_AUTH") == "1"  # STRICT_AUTH=1 в Render: пускать только по подписи


def auth(request):
    user = verify(request.headers.get("X-Init-Data", ""))
    if user:
        return user
    u, s = request.query.get("u", ""), request.query.get("s", "")
    if u.isdigit():
        try:
            if s and hmac.compare_digest(sign(u), s):
                return {"id": int(u)}
        except Exception:
            pass
        if not STRICT:  # старые кнопки в чате и клиенты без initData
            return {"id": int(u)}
    logger.warning("auth failed: initData=%s u=%s s=%s", bool(request.headers.get("X-Init-Data")), bool(u), bool(s))
    return None


def ch_url(ch) -> str:
    return channel_conditions.url(ch)


def _giveaway(gid):
    r = db.supabase.table("giveaways").select("*").eq("id", gid).execute()
    return r.data[0] if r.data else None


def _ticket(gid, uid):
    r = (db.supabase.table("participants").select("id")
         .eq("giveaway_id", gid).eq("user_id", uid).execute())
    return r.data[0]["id"] if r.data else None


def _count(gid) -> int:
    """Реальное число участников прямо из базы."""
    try:
        r = db.supabase.table("participants").select("id", count="exact", head=True).eq("giveaway_id", gid).execute()
        if r.count is not None:
            return r.count
    except Exception:
        pass
    r = db.supabase.table("participants").select("id").eq("giveaway_id", gid).execute()
    return len(r.data or [])


async def _ctx(request):
    user = auth(request)
    if not user:
        raise web.HTTPUnauthorized()
    try:
        gid = int(request.query.get("g", ""))
    except ValueError:
        raise web.HTTPBadRequest()
    gw = await asyncio.to_thread(_giveaway, gid)
    if not gw:
        raise web.HTTPNotFound()
    return user, gw


async def _subscribed(bot, uid, channels):
    """True/False — результат проверки, unverified — нет доступа, None — сбой."""
    return await channel_conditions.check_all(bot, uid, channels)


def _add(gid, uid, name):
    """'ok' — записан (или уже был), 'closed' — розыгрыш завершён, 'error' — сбой базы."""
    if _ticket(gid, uid):
        return "ok"
    cur = _giveaway(gid)
    if not cur or cur.get("status") != "active":
        return "closed"
    try:
        db.supabase.table("participants").insert({"giveaway_id": gid, "user_id": uid, "username": name}).execute()
        return "ok"
    except Exception as e:
        logger.error("participants insert failed: %s", e)
        return "ok" if _ticket(gid, uid) else "error"  # дубль = уже участвует


def _name(u):
    u = str(u or "").strip()
    return "@" + u if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", u) else (u or "Участник")


def _winners_of(gw):
    """Сохранённые победители; для «кто первый» без записи берём единственного участника."""
    winners = gw.get("winners")
    if winners is None and gw.get("giveaway_type") == "fast_click":
        r = (db.supabase.table("participants").select("user_id,username")
             .eq("giveaway_id", gw["id"]).order("id").limit(1).execute())
        winners = r.data or None
    return winners


def _results(gw, uid):
    winners = _winners_of(gw)
    out = {"results_ready": winners is not None, "winners": [], "me_won": False}
    for i, w in enumerate(winners or []):
        me = w.get("user_id") == uid
        out["me_won"] = out["me_won"] or me
        out["winners"].append({"place": i + 1, "name": _name(w.get("username")), "me": me})
    cid = str(gw.get("chat_id", ""))
    if cid.startswith("-100"):
        out["post_url"] = f"https://t.me/c/{cid[4:]}/{gw.get('message_id')}"
    return out


async def api_giveaway(request):
    user, gw = await _ctx(request)
    count = await asyncio.to_thread(_count, gw["id"])
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    out = {
        "title": gw.get("channel_title") or "Розыгрыш",
        "type": gw.get("giveaway_type"),
        "prize": gw.get("prize"),
        "ends_at": _iso(gw.get("end_time")),
        "now": datetime.now(timezone.utc).isoformat(),
        "end_type": gw.get("end_type"),
        "target": gw.get("target_participants"),
        "participants": count or 0,
        "status": gw.get("status"),
        "closed": bool(gw.get("entries_closed")),
        "banned": await asyncio.to_thread(db.is_banned, gw["id"], user["id"]),
        "joined": ticket is not None,
        "ticket": ticket,
        "channels": [{"id": str(c), "title": str(c), "url": ch_url(c)}
                     for c in (gw.get("required_channels") or [])],
    }
    if gw.get("status") != "active":
        out.update(await asyncio.to_thread(_results, gw, user["id"]))
    return web.json_response(out)


async def api_check(request):
    user, gw = await _ctx(request)
    res = await _subscribed(request.app["get_bot"](), user["id"], gw.get("required_channels") or [])
    return web.json_response({"subscribed": res})


async def api_join(request):
    user, gw = await _ctx(request)
    bot = request.app["get_bot"]()
    fail = lambda m: web.json_response({"ok": False, "message": m})
    fast = gw.get("giveaway_type") == "fast_click"

    if gw.get("status") != "active":
        return fail("Опоздали: приз уже забрали" if fast else "Розыгрыш уже завершён")

    if gw.get("entries_closed"):
        return fail("Организатор приостановил приём участников")
    if await asyncio.to_thread(db.is_banned, gw["id"], user["id"]):
        return fail("Вам запрещено участвовать в этом розыгрыше")

    res = await _subscribed(bot, user["id"], gw.get("required_channels") or [])
    if any(v is False for v in res.values()):
        return fail("Подписка не подтверждена")
    if any(v is None for v in res.values()):
        return fail("Не удалось проверить подписку. Попробуйте ещё раз")

    dice = random.randint(1, 6)  # только для анимации, победителя он не определяет
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    if ticket:
        n = await asyncio.to_thread(_count, gw["id"])
        return web.json_response({"ok": True, "ticket": ticket, "dice": dice, "participants": n})

    if not user.get("username") and not user.get("first_name"):
        try:
            chat = await bot.get_chat(user["id"])
            user["username"], user["first_name"] = chat.username, chat.first_name
        except Exception:
            pass
    name = user.get("username") or user.get("first_name") or str(user["id"])
    st = await asyncio.to_thread(_add, gw["id"], user["id"], name)
    if st == "closed":
        return fail("Опоздали: приз уже забрали" if fast else "Розыгрыш уже завершён")
    if st == "error":
        return fail("Не удалось записать участие. Попробуйте ещё раз")

    if fast:
        # атомарно: закрыть розыгрыш может только один человек, остальные опоздали
        if not await asyncio.to_thread(db.claim_finish, gw["id"]):
            await asyncio.to_thread(db.remove_participant, gw["id"], user["id"])
            return fail("Опоздали: приз уже забрали")
        await asyncio.to_thread(db.save_winners, gw["id"], [{"user_id": user["id"], "username": name}])
        who = f"@{user['username']}" if user.get("username") else name
        try:
            await bot.send_message(gw["chat_id"], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {who}", parse_mode="HTML")
        except Exception:
            pass
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    n = await asyncio.to_thread(_count, gw["id"])
    return web.json_response({"ok": True, "ticket": ticket, "dice": dice, "participants": n})


def _user(request):
    user = auth(request)
    if not user:
        raise web.HTTPUnauthorized()
    return user


async def _notify_results(bot, gw):
    """Личные сообщения победителям и организатору, когда итоги подведены."""
    winners = await asyncio.to_thread(_winners_of, gw) or []
    prize = gw.get("prize") or "розыгрыш"
    creator = gw.get("creator_id")
    contact = None
    if creator:
        n = await _uname(bot, creator)
        contact = n if n and n.startswith("@") else None
    for w in winners:
        try:
            tail = f"\nЗа призом обратитесь к организатору: {contact}" if contact else "\nОрганизатор свяжется с вами."
            await bot.send_message(w["user_id"], f"🏆 Поздравляем! Вы победили в розыгрыше «{prize}».{tail}")
        except Exception:
            pass
        await asyncio.sleep(0.05)
    if creator:
        lst = ", ".join(f"{_name(w.get('username'))} (ID {w['user_id']})" for w in winners) or "победителей нет"
        try:
            await bot.send_message(creator, f"🏁 Розыгрыш «{prize}» завершён.\nПобедители: {lst}")
        except Exception:
            pass


def _pending_buttons():
    r = (db.supabase.table("giveaways").select("*").eq("status", "finished")
         .or_("result_btn.is.null,result_btn.eq.false").order("id", desc=True).limit(50).execute())
    return r.data or []


def _mark_button(gid):
    db.supabase.table("giveaways").update({"result_btn": True}).eq("id", gid).execute()


async def results_watcher(get_bot):
    """Когда итоги подведены, заменяет кнопку под постом на «Проверить результат»."""
    seen = {}
    me = None
    while True:
        try:
            bot = get_bot()
            if bot:
                for gw in await asyncio.to_thread(_pending_buttons):
                    gid = gw["id"]
                    if gw.get("winners") is None and gw.get("giveaway_type") != "fast_click":
                        continue  # итоги ещё не сохранены
                    first = seen.setdefault(gid, time.time())
                    if time.time() - first < 25:  # даём планировщику закончить свои правки поста
                        continue
                    me = me or await bot.get_me()
                    try:
                        await bot.edit_message_reply_markup(
                            chat_id=gw["chat_id"], message_id=gw["message_id"],
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                [InlineKeyboardButton(text="🏆 Проверить результат",
                                                      url=f"https://t.me/{me.username}?start=join_{gid}")]
                            ]))
                    except Exception as e:
                        if "not modified" not in str(e).lower():
                            logger.warning("result button %s: %s", gid, e)
                    await asyncio.to_thread(_mark_button, gid)
                    seen.pop(gid, None)
                    if gw.get("winners") is not None:  # старые розыгрыши без сохранённых итогов не трогаем
                        try:
                            await _notify_results(bot, gw)
                        except Exception as e:
                            logger.warning("notify results %s: %s", gid, e)
        except Exception as e:
            logger.warning("results_watcher: %s", e)
        await asyncio.sleep(20)


def auth_strict(request):
    """Только подпись Telegram или подпись бота, без запасного входа: для админ-панели."""
    user = verify(request.headers.get("X-Init-Data", ""))
    if user:
        return user
    u, s = request.query.get("u", ""), request.query.get("s", "")
    try:
        if u.isdigit() and s and hmac.compare_digest(sign(u), s):
            return {"id": int(u)}
    except Exception:
        pass
    return None


def _admin(request):
    user = auth_strict(request)
    if not user or user["id"] != request.app["admin_id"]:
        raise web.HTTPForbidden()
    return user


async def resolve_user(bot, v):
    """Любой положительный числовой ID как есть; @username ищем среди участников розыгрышей."""
    v = re.sub(r"^(https?://)?t\.me/", "", str(v or "").strip()).lstrip("@")
    if re.fullmatch(r"\d{1,19}", v):
        return int(v) or None
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", v):
        def q():
            for name in (v, v.lower()):
                r = db.supabase.table("participants").select("user_id").eq("username", name).limit(1).execute()
                if r.data:
                    return r.data[0]["user_id"]
            return None
        uid = await asyncio.to_thread(q)
        if uid:
            return uid
        try:
            return (await bot.get_chat("@" + v)).id
        except Exception:
            return None
    return None


NOT_FOUND = "Не нашёл пользователя. Введите числовой ID. По @username находятся только участники розыгрышей этого бота."


# ---------- организатор: «Мои розыгрыши» ----------
def _strict(request):
    user = auth_strict(request)
    if not user:
        raise web.HTTPUnauthorized()
    return user


async def _uname(bot, uid):
    try:
        c = await asyncio.wait_for(bot.get_chat(uid), 3)
        return ("@" + c.username) if c.username else (c.full_name or None)
    except Exception:
        return None


def _post_url(gw):
    cid = str(gw.get("chat_id", ""))
    return f"https://t.me/c/{cid[4:]}/{gw.get('message_id')}" if cid.startswith("-100") else None


async def _owned(request, gid):
    """Розыгрыш доступен его организатору и админу."""
    user = _strict(request)
    gw = await asyncio.to_thread(_giveaway, gid)
    if not gw or (gw.get("creator_id") != user["id"] and user["id"] != request.app["admin_id"]):
        raise web.HTTPNotFound()
    return user, gw


async def _json(request):
    try:
        return await request.json()
    except Exception:
        return {}


async def api_my(request):
    uid = _strict(request)["id"]

    def q():
        gs = (db.supabase.table("giveaways").select("*").eq("creator_id", uid)
              .order("id", desc=True).limit(40).execute().data or [])
        total = (db.supabase.table("giveaways").select("id", count="exact", head=True)
                 .eq("creator_id", uid).execute().count)
        return gs, (total if total is not None else len(gs)), db.list_scheduled(uid)

    gs, total, sched = await asyncio.to_thread(q)
    counts = await asyncio.gather(*[asyncio.to_thread(_count, g["id"]) for g in gs])
    items = [{"id": g["id"], "title": g.get("channel_title") or "Канал", "prize": g.get("prize"),
              "status": g.get("status"), "participants": counts[i], "closed": bool(g.get("entries_closed")),
              "ends_at": _iso(g.get("end_time")), "post_url": _post_url(g), "type": g.get("giveaway_type"), "end_type": g.get("end_type")} for i, g in enumerate(gs)]
    return web.json_response({
        "total": total, "active": sum(1 for g in gs if g.get("status") == "active"), "items": items,
        "scheduled": [{"id": s["id"], "title": s.get("channel_title"), "prize": s.get("prize"),
                       "publish_at": _iso(s.get("publish_at")), "end_at": _iso(s.get("end_time"))} for s in sched]})


def _positive_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value or ""):
        raise web.HTTPBadRequest()
    result = int(value)
    if result > 2**63 - 1:
        raise web.HTTPBadRequest()
    return result


def _repeat_fields(gw):
    channels = []
    for value in (gw.get("required_channels") or []):
        try:
            channel = channel_conditions.normalize(value)
        except ValueError:
            continue
        if channel not in channels:
            channels.append(channel)
    return {
        "channel": str(gw.get("chat_id") or ""),
        "prize": gw.get("prize") or "",
        "type": gw.get("giveaway_type") or "random",
        "winners": gw.get("winners_count") or 1,
        "endType": gw.get("end_type") or "time",
        "target": gw.get("target_participants"),
        "channels": channels[:10],
    }


def _personal_user(request):
    # Personal data must use fresh Telegram identity, not legacy signed URL parameters.
    user = verify(request.headers.get("X-Init-Data", ""))
    if not user:
        raise web.HTTPUnauthorized()
    return user


async def api_my_repeat(request):
    uid = _personal_user(request)["id"]
    gid = _positive_id(request.query.get("g"))
    gw = await asyncio.to_thread(_giveaway, gid)
    if not gw or gw.get("creator_id") != uid:
        raise web.HTTPNotFound()
    return web.json_response(_repeat_fields(gw), headers={"Cache-Control": "no-store"})


TICKET_PAGE_SIZE = 20


def _my_tickets(uid, before):
    query = (db.supabase.table("participants").select("id,giveaway_id").eq("user_id", uid)
             .order("id", desc=True).limit(TICKET_PAGE_SIZE + 1))
    tickets = (query.lt("id", before) if before else query).execute().data or []
    page = tickets[:TICKET_PAGE_SIZE]
    if not page:
        return {"items": [], "next": None}
    ids = list({row["giveaway_id"] for row in page})
    giveaways = (db.supabase.table("giveaways").select(
        "id,prize,channel_title,status,entries_closed,end_time,winners").in_("id", ids).execute().data or [])
    by_id = {row["id"]: row for row in giveaways}
    items = []
    for row in page:
        gw = by_id.get(row["giveaway_id"])
        if not gw:
            continue
        winners = gw.get("winners")
        if gw.get("status") == "active":
            status = "paused" if gw.get("entries_closed") else "active"
        elif winners is None:
            status = "pending"
        elif any(w.get("user_id") == uid for w in winners):
            status = "won"
        else:
            status = "finished"
        items.append({"ticket": str(row["id"]), "id": str(gw["id"]), "prize": gw.get("prize") or "Розыгрыш",
                      "channel": gw.get("channel_title") or "Канал", "status": status,
                      "ends_at": _iso(gw.get("end_time")) if status in ("active", "paused") else None})
    return {"items": items, "next": str(page[-1]["id"]) if len(tickets) > TICKET_PAGE_SIZE else None}


async def api_tickets(request):
    uid = _personal_user(request)["id"]
    before = request.query.get("before")
    data = await asyncio.to_thread(_my_tickets, uid, _positive_id(before) if before is not None else None)
    return web.json_response(data, headers={"Cache-Control": "no-store"})


async def api_my_participants(request):
    try:
        gid = int(request.query.get("g", ""))
    except ValueError:
        raise web.HTTPBadRequest()
    user, gw = await _owned(request, gid)

    def q():
        rows = (db.supabase.table("participants").select("id,user_id,username").eq("giveaway_id", gid)
                .order("id", desc=True).limit(300).execute().data or [])
        return rows, db.list_bans(gid)

    rows, banned = await asyncio.to_thread(q)
    bot = request.app["get_bot"]()
    names = await asyncio.gather(*[_uname(bot, b) for b in banned[:10]])
    return web.json_response({
        "status": gw.get("status"), "closed": bool(gw.get("entries_closed")),
        "items": [{"user_id": r["user_id"], "name": _name(r.get("username")), "ticket": r["id"]} for r in rows],
        "banned": [{"user_id": b, "name": names[i] if i < len(names) else None} for i, b in enumerate(banned)]})


async def api_my_ban(request):
    d = await _json(request)
    try:
        gid = int(d.get("g"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "message": "Неверные данные"})
    await _owned(request, gid)
    uid = await resolve_user(request.app["get_bot"](), d.get("user_id"))
    if not uid:
        return web.json_response({"ok": False, "message": NOT_FOUND})
    if d.get("ban"):
        ok = await asyncio.to_thread(db.ban_user, uid, gid)
        if ok:
            await asyncio.to_thread(db.remove_participant, gid, uid)
    else:
        ok = await asyncio.to_thread(db.unban_user, uid, gid)
    return web.json_response({"ok": ok, "message": None if ok else "Не удалось сохранить: нужна таблица bans (выполните setup.sql в Supabase)"})


async def api_my_close(request):
    d = await _json(request)
    try:
        gid = int(d.get("g"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "message": "Неверные данные"})
    await _owned(request, gid)
    try:
        await asyncio.to_thread(db.set_closed, gid, bool(d.get("closed")))
    except Exception:
        return web.json_response({"ok": False, "message": "Не удалось: нужна колонка entries_closed (выполните setup.sql в Supabase)"})
    return web.json_response({"ok": True})


async def api_my_cancel(request):
    user = _strict(request)
    d = await _json(request)
    try:
        sid = int(d.get("id"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False})

    def q():
        r = db.supabase.table("scheduled_giveaways").select("creator_id,post_text").eq("id", sid).execute().data
        if not r or (r[0]["creator_id"] != user["id"] and user["id"] != request.app["admin_id"]):
            return False
        cancelled = db.update_scheduled(sid, {"status": "cancelled"}, "pending")
        if cancelled:
            _, key = giveaway_photo.unpack_text(r[0].get("post_text"))
            giveaway_photo.delete_scheduled(r[0]["creator_id"], key)
        return cancelled

    return web.json_response({"ok": await asyncio.to_thread(q)})


async def api_my_finish(request):
    d = await _json(request)
    try:
        gid = int(d.get("g"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "message": "Неверные данные"})
    user, gw = await _owned(request, gid)
    if gw.get("status") != "active":
        return web.json_response({"ok": False, "message": "Розыгрыш уже завершён"})
    try:
        winners = await publisher.finish_now(request.app["get_bot"](), gw)
    except Exception as e:
        logger.exception("finish_now failed")
        return web.json_response({"ok": False, "message": f"Не удалось завершить: {e}"})
    if winners is None:
        return web.json_response({"ok": False, "message": "Розыгрыш уже завершён"})
    return web.json_response({"ok": True, "winners": len(winners)})


async def api_my_export(request):
    d = await _json(request)
    try:
        gid = int(d.get("g"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "message": "Неверные данные"})
    user, gw = await _owned(request, gid)

    def q():
        return (db.supabase.table("participants").select("id,user_id,username").eq("giveaway_id", gid)
                .order("id").limit(10000).execute().data or [])

    rows = await asyncio.to_thread(q)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ticket", "user_id", "username"])
    for r in rows:
        w.writerow([r["id"], r["user_id"], r.get("username") or ""])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM, чтобы Excel не ломал кириллицу
    try:
        await request.app["get_bot"]().send_document(
            user["id"], BufferedInputFile(data, filename=f"participants_{gid}.csv"),
            caption=f"Участники розыгрыша «{gw.get('prize')}»: {len(rows)}")
    except Exception as e:
        return web.json_response({"ok": False, "message": f"Не удалось отправить файл. Откройте чат с ботом и нажмите /start, затем повторите ({e})"})
    return web.json_response({"ok": True, "count": len(rows)})


# ---------- админ: статистика и блокировки ----------
async def api_admin_stats(request):
    _admin(request)
    bot = request.app["get_bot"]()

    def q():
        rows = db.supabase.table("giveaways").select("creator_id,status").limit(10000).execute().data or []
        parts = db.supabase.table("participants").select("id", count="exact", head=True).execute().count or 0
        try:
            sch = (db.supabase.table("scheduled_giveaways").select("id", count="exact", head=True)
                   .eq("status", "pending").execute().count or 0)
        except Exception:
            sch = 0
        return rows, parts, sch

    rows, parts, sch = await asyncio.to_thread(q)
    agg = {}
    for r in rows:
        a = agg.setdefault(r.get("creator_id"), {"count": 0, "active": 0})
        a["count"] += 1
        a["active"] += 1 if r.get("status") == "active" else 0
    top = sorted(((k, v) for k, v in agg.items() if k), key=lambda kv: -kv[1]["count"])[:40]
    names = await asyncio.gather(*[_uname(bot, k) for k, _ in top[:15]])
    return web.json_response({
        "totals": {"giveaways": len(rows), "active": sum(v["active"] for v in agg.values()),
                   "participants": parts, "scheduled": sch},
        "creators": [{"id": k, "name": names[i] if i < len(names) else None, "count": v["count"],
                      "active": v["active"]} for i, (k, v) in enumerate(top)]})


async def api_admin_bans(request):
    _admin(request)
    ids = await asyncio.to_thread(db.list_bans, None)
    bot = request.app["get_bot"]()
    names = await asyncio.gather(*[_uname(bot, i) for i in ids[:15]])
    return web.json_response({"items": [{"id": i, "name": names[k] if k < len(names) else None}
                                        for k, i in enumerate(ids)]})


async def api_admin_ban(request):
    _admin(request)
    d = await _json(request)
    uid = await resolve_user(request.app["get_bot"](), d.get("user_id"))
    if not uid:
        return web.json_response({"ok": False, "message": NOT_FOUND})
    if d.get("ban"):
        ok = await asyncio.to_thread(db.ban_user, uid, None)
        if ok:
            await asyncio.to_thread(db.remove_participant_everywhere, uid)
    else:
        ok = await asyncio.to_thread(db.unban_user, uid, None)
    return web.json_response({"ok": ok, "user_id": uid,
                              "message": None if ok else "Не удалось сохранить: нужна таблица bans (выполните setup.sql в Supabase)"})


# ---------- пожертвования (Telegram Stars) ----------
DONATE_MIN, DONATE_MAX = 1, 10000


def _amount(d):
    try:
        n = int(d.get("amount"))
    except Exception:
        return None
    return n if DONATE_MIN <= n <= DONATE_MAX else None


async def api_donate_invoice(request):
    user = _user(request)
    n = _amount(await _json(request))
    if not n:
        return web.json_response({"ok": False, "message": "Сумма от 1 до 10000 ⭐"})
    try:
        link = await request.app["get_bot"]().create_invoice_link(
            title="Поддержка проекта", description="Спасибо, что поддерживаете бота ❤️",
            payload=f"don_{user['id']}_{n}", provider_token="", currency="XTR",
            prices=[LabeledPrice(label="Пожертвование", amount=n)])
        return web.json_response({"ok": True, "link": link})
    except Exception as e:
        logger.error("donate create_invoice_link failed: %s", e)
        return web.json_response({"ok": False, "message": str(e)})


async def api_donate_chat(request):
    """Запасной вариант: счёт приходит в чат с ботом."""
    user = _user(request)
    n = _amount(await _json(request))
    if not n:
        return web.json_response({"ok": False, "message": "Сумма от 1 до 10000 ⭐"})
    try:
        await request.app["get_bot"]().send_invoice(
            chat_id=user["id"], title="Поддержка проекта", description="Спасибо, что поддерживаете бота ❤️",
            payload=f"don_{user['id']}_{n}", provider_token="", currency="XTR",
            prices=[LabeledPrice(label="Пожертвование", amount=n)], start_parameter="donate")
        return web.json_response({"ok": True})
    except Exception as e:
        logger.error("donate send_invoice failed: %s", e)
        return web.json_response({"ok": False, "message": str(e)})


async def api_admin_donations(request):
    _admin(request)
    rows, tot = await asyncio.to_thread(lambda: (db.list_donations(30), db.donation_totals()))
    return web.json_response({"totals": tot, "items": [
        {"id": r["user_id"], "name": r.get("username"), "stars": r["stars"], "at": _iso(r.get("created_at"))}
        for r in rows]})


def _page(name):
    async def handler(request):
        with open(name, "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html")
    return handler


def setup(app: web.Application, get_bot, admin_id: int):
    app["get_bot"] = get_bot
    app["admin_id"] = admin_id
    app.router.add_get("/join", _page("join.html"))
    app.router.add_get("/api/giveaway", api_giveaway)
    app.router.add_post("/api/check", api_check)
    app.router.add_post("/api/join", api_join)
    app.router.add_get("/donate", _page("donate.html"))
    app.router.add_post("/api/donate/invoice", api_donate_invoice)
    app.router.add_post("/api/donate/chat", api_donate_chat)
    app.router.add_get("/api/admin/donations", api_admin_donations)
    app.router.add_get("/my", _page("my.html"))
    app.router.add_get("/api/my", api_my)
    app.router.add_get("/api/my/repeat", api_my_repeat)
    app.router.add_get("/tickets", _page("tickets.html"))
    app.router.add_get("/api/tickets", api_tickets)
    app.router.add_get("/api/my/participants", api_my_participants)
    app.router.add_post("/api/my/ban", api_my_ban)
    app.router.add_post("/api/my/close", api_my_close)
    app.router.add_post("/api/my/cancel", api_my_cancel)
    app.router.add_post("/api/my/finish", api_my_finish)
    app.router.add_post("/api/my/export", api_my_export)
    app.router.add_get("/api/admin/stats", api_admin_stats)
    app.router.add_get("/api/admin/bans", api_admin_bans)
    app.router.add_post("/api/admin/ban", api_admin_ban)
    app.router.add_get("/admin", _page("admin.html"))
