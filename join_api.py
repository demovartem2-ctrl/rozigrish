import os
import json
import time
import hmac
import hashlib
import random
import asyncio
from urllib.parse import parse_qsl
from aiohttp import web
import db

TOKEN = os.getenv("BOT_TOKEN")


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


def ch_url(ch) -> str:
    ch = str(ch).strip()
    if ch.startswith("http"):
        return ch
    if ch.startswith("t.me/"):
        return "https://" + ch
    if ch.lstrip("-").isdigit():
        return ""
    return "https://t.me/" + ch.lstrip("@")


def _giveaway(gid):
    r = db.supabase.table("giveaways").select("*").eq("id", gid).execute()
    return r.data[0] if r.data else None


def _ticket(gid, uid):
    r = (db.supabase.table("participants").select("id")
         .eq("giveaway_id", gid).eq("user_id", uid).execute())
    return r.data[0]["id"] if r.data else None


async def _ctx(request):
    user = verify(request.headers.get("X-Init-Data", ""))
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
    res = {}
    for ch in channels:
        try:
            m = await bot.get_chat_member(chat_id=ch, user_id=uid)
            res[str(ch)] = m.status not in ("left", "kicked")
        except Exception:
            res[str(ch)] = False
    return res


async def api_giveaway(request):
    user, gw = await _ctx(request)
    count = await asyncio.to_thread(db.get_participants_count, gw["id"])
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    return web.json_response({
        "title": gw.get("channel_title") or "Розыгрыш",
        "prize": gw.get("prize"),
        "ends_at": gw.get("end_time"),
        "participants": count or 0,
        "status": gw.get("status"),
        "joined": ticket is not None,
        "ticket": ticket,
        "channels": [{"id": str(c), "title": str(c), "url": ch_url(c)}
                     for c in (gw.get("required_channels") or [])],
    })


async def api_check(request):
    user, gw = await _ctx(request)
    res = await _subscribed(request.app["get_bot"](), user["id"], gw.get("required_channels") or [])
    return web.json_response({"subscribed": res})


async def api_join(request):
    user, gw = await _ctx(request)
    bot = request.app["get_bot"]()
    fail = lambda m: web.json_response({"ok": False, "message": m})

    if gw.get("status") != "active":
        return fail("Розыгрыш уже завершён")

    res = await _subscribed(bot, user["id"], gw.get("required_channels") or [])
    if not all(res.values()):
        return fail("Подписка не подтверждена")

    dice = random.randint(1, 6)  # только для анимации, победителя он не определяет
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    if ticket:
        return web.json_response({"ok": True, "ticket": ticket, "dice": dice})

    name = user.get("username") or user.get("first_name") or str(user["id"])
    if not await asyncio.to_thread(db.add_participant, gw["id"], user["id"], name):
        return fail("Не получилось. Возможно, приз уже забрали")
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])

    if gw.get("giveaway_type") == "fast_click":
        await asyncio.to_thread(db.finish_giveaway, gw["id"])
        who = f"@{user['username']}" if user.get("username") else name
        try:
            await bot.send_message(gw["chat_id"], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {who}", parse_mode="HTML")
        except Exception:
            pass
    return web.json_response({"ok": True, "ticket": ticket, "dice": dice})


def setup(app: web.Application, get_bot):
    app["get_bot"] = get_bot

    async def page(request):
        with open("join.html", "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html")

    app.router.add_get("/join", page)
    app.router.add_get("/api/giveaway", api_giveaway)
    app.router.add_post("/api/check", api_check)
    app.router.add_post("/api/join", api_join)
