import os
import json
import time
import hmac
import hashlib
import random
import asyncio
import time
import logging
import re
from datetime import datetime, timezone, timedelta
import pytz
from urllib.parse import parse_qsl
from aiohttp import web
import db
from aiogram.types import LabeledPrice, InlineKeyboardMarkup, InlineKeyboardButton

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


def _cid(ch):
    ch = str(ch).strip()
    return int(ch) if re.fullmatch(r"-?\d+", ch) else ch


async def _subscribed(bot, uid, channels):
    """True — подписан, False — не подписан, None — проверить не удалось."""
    res = {}
    for ch in channels:
        val = None
        for _ in range(2):
            try:
                m = await bot.get_chat_member(chat_id=_cid(ch), user_id=uid)
                val = m.status in ("creator", "administrator", "member") or (
                    m.status == "restricted" and bool(getattr(m, "is_member", False)))
                break
            except Exception as e:
                logger.warning("getChatMember %s failed: %s", ch, e)
                await asyncio.sleep(0.4)
        res[str(ch)] = val
    return res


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
        "prize": gw.get("prize"),
        "ends_at": _iso(gw.get("end_time")),
        "now": datetime.now(timezone.utc).isoformat(),
        "end_type": gw.get("end_type"),
        "target": gw.get("target_participants"),
        "participants": count or 0,
        "status": gw.get("status"),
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

    if gw.get("status") != "active":
        return fail("Розыгрыш уже завершён")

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
        return fail("Опоздали: приз уже забрали" if gw.get("giveaway_type") == "fast_click" else "Розыгрыш уже завершён")
    if st == "error":
        return fail("Не удалось записать участие. Попробуйте ещё раз")
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])

    if gw.get("giveaway_type") == "fast_click":
        await asyncio.to_thread(db.finish_giveaway, gw["id"])
        await asyncio.to_thread(db.save_winners, gw["id"], [{"user_id": user["id"], "username": name}])
        who = f"@{user['username']}" if user.get("username") else name
        try:
            await bot.send_message(gw["chat_id"], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {who}", parse_mode="HTML")
        except Exception:
            pass
    n = await asyncio.to_thread(_count, gw["id"])
    return web.json_response({"ok": True, "ticket": ticket, "dice": dice, "participants": n})


PLANS = {
    "1day": {"days": 1, "stars": 150, "title": "Подписка на 1 день", "label": "1 день"},
    "7days": {"days": 7, "stars": 500, "title": "Подписка на 7 дней", "label": "7 дней"},
    "30days": {"days": 30, "stars": 1500, "title": "Подписка на 30 дней", "label": "30 дней"},
    "forever": {"days": 36500, "stars": 3000, "title": "Подписка навсегда", "label": "навсегда"},
}


def _user(request):
    user = auth(request)
    if not user:
        raise web.HTTPUnauthorized()
    return user


async def api_sub_status(request):
    uid = _user(request)["id"]
    if uid == request.app["admin_id"]:
        return web.json_response({"active": True, "admin": True, "until": None})
    sub = await asyncio.to_thread(db.get_subscription, uid)
    active = await asyncio.to_thread(db.check_active_sub, uid)
    return web.json_response({"active": bool(active), "admin": False,
                              "until": (sub or {}).get("sub_until")})


async def api_invoice(request):
    user = _user(request)
    try:
        plan = (await request.json()).get("plan")
    except Exception:
        plan = None
    p = PLANS.get(plan)
    if not p:
        return web.json_response({"ok": False, "message": "Неверный тариф"})
    try:
        link = await request.app["get_bot"]().create_invoice_link(
            title=p["title"],
            description=f"Доступ к созданию розыгрышей: {p['label']}",
            payload=f"sub_{user['id']}_{plan}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label=p["title"], amount=p["stars"])],
        )
        return web.json_response({"ok": True, "link": link})
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_invoice_chat(request):
    user = _user(request)
    try:
        plan = (await request.json()).get("plan")
    except Exception:
        plan = None
    p = PLANS.get(plan)
    if not p:
        return web.json_response({"ok": False, "message": "Неверный тариф"})
    try:
        await request.app["get_bot"]().send_invoice(
            chat_id=user["id"],
            title=p["title"],
            description=f"Доступ к созданию розыгрышей: {p['label']}",
            payload=f"sub_{user['id']}_{plan}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label=p["title"], amount=p["stars"])],
            start_parameter="sub_payment",
        )
        return web.json_response({"ok": True})
    except Exception as e:
        logger.error("send_invoice failed: %s", e)
        return web.json_response({"ok": False, "message": str(e)})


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


def grant(uid, days):
    """Выдаёт или продлевает подписку на days дней, возвращает новую дату окончания."""
    base = datetime.now(timezone.utc)
    cur = db.get_subscription(uid)
    if cur and cur.get("sub_until"):
        try:
            old = datetime.fromisoformat(cur["sub_until"].replace("Z", "+00:00"))
            if old.tzinfo is None:
                old = old.replace(tzinfo=timezone.utc)
            if old > base:
                base = old
        except Exception:
            pass
    until = base + timedelta(days=days)
    db.set_subscription(uid, until.isoformat())
    return until


async def api_admin_subs(request):
    _admin(request)

    def q():
        r = db.supabase.table("user_subscriptions").select("*").order("sub_until", desc=True).limit(30).execute()
        return r.data or []

    rows = await asyncio.to_thread(q)
    bot = request.app["get_bot"]()

    async def uname(uid):
        try:
            c = await asyncio.wait_for(bot.get_chat(uid), 3)
            return ("@" + c.username) if c.username else (c.full_name or None)
        except Exception:
            return None

    names = await asyncio.gather(*[uname(r["user_id"]) for r in rows[:15]])
    now = datetime.now(timezone.utc)
    items = []
    for i, r in enumerate(rows):
        until = _iso(r.get("sub_until"))
        if not until:
            continue
        items.append({"id": r["user_id"], "name": names[i] if i < len(names) else None,
                      "until": until, "active": datetime.fromisoformat(until) > now})
    return web.json_response({"items": items})


async def api_admin_grant(request):
    _admin(request)
    bot = request.app["get_bot"]()
    try:
        d = await request.json()
        days = int(d.get("days"))
    except Exception:
        return web.json_response({"ok": False, "message": "Неверные данные"})
    uid = await resolve_user(bot, d.get("user_id"))
    if not uid:
        return web.json_response({"ok": False, "message": NOT_FOUND})
    if not 1 <= days <= 36500:
        return web.json_response({"ok": False, "message": "Неверное число дней"})
    until = await asyncio.to_thread(grant, uid, days)
    notified = True
    try:
        await bot.send_message(uid, f"🎁 Администратор выдал вам подписку до {until:%d.%m.%Y}.")
    except Exception:
        notified = False
    return web.json_response({"ok": True, "user_id": uid, "until": until.isoformat(), "notified": notified})


async def api_admin_revoke(request):
    _admin(request)
    try:
        d = await request.json()
    except Exception:
        return web.json_response({"ok": False, "message": "Неверные данные"})
    uid = await resolve_user(request.app["get_bot"](), d.get("user_id"))
    if not uid:
        return web.json_response({"ok": False, "message": NOT_FOUND})
    await asyncio.to_thread(db.set_subscription, uid, datetime.now(timezone.utc).isoformat())
    return web.json_response({"ok": True, "user_id": uid})


def _page(name):
    async def handler(request):
        with open(name, "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html")
    return handler


def setup(app: web.Application, get_bot, admin_id: int):
    app["get_bot"] = get_bot
    app["admin_id"] = admin_id
    app.router.add_get("/join", _page("join.html"))
    app.router.add_get("/sub", _page("sub.html"))
    app.router.add_get("/api/giveaway", api_giveaway)
    app.router.add_post("/api/check", api_check)
    app.router.add_post("/api/join", api_join)
    app.router.add_get("/api/sub_status", api_sub_status)
    app.router.add_post("/api/invoice", api_invoice)
    app.router.add_post("/api/invoice_chat", api_invoice_chat)
    app.router.add_get("/admin", _page("admin.html"))
    app.router.add_get("/api/admin/subs", api_admin_subs)
    app.router.add_post("/api/admin/grant", api_admin_grant)
    app.router.add_post("/api/admin/revoke", api_admin_revoke)
