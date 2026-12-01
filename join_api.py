# Вставьте _claim, _unclaim, _insert рядом с _add в join_api.py,
# а старую api_join замените на эту.


def _claim(gid):
    """Атомарно закрывает розыгрыш «кто первый». True получит только один запрос."""
    r = (db.supabase.table("giveaways").update({"status": "finished"})
         .eq("id", gid).eq("status", "active").execute())
    return bool(r.data)


def _unclaim(gid):
    db.supabase.table("giveaways").update({"status": "active"}).eq("id", gid).execute()


def _insert(gid, uid, name):
    """'ok' или 'error'. Без проверки статуса: её уже сделал _claim."""
    if _ticket(gid, uid):
        return "ok"
    try:
        db.supabase.table("participants").insert(
            {"giveaway_id": gid, "user_id": uid, "username": name}).execute()
        return "ok"
    except Exception as e:
        logger.error("participants insert failed: %s", e)
        return "ok" if _ticket(gid, uid) else "error"


async def api_join(request):
    user, gw = await _ctx(request)
    bot = request.app["get_bot"]()
    fail = lambda m: web.json_response({"ok": False, "message": m})
    fast = gw.get("giveaway_type") == "fast_click"

    if gw.get("status") != "active":
        return fail("Опоздали: приз уже забрали" if fast else "Розыгрыш уже завершён")

    res = await _subscribed(bot, user["id"], gw.get("required_channels") or [])
    if any(v is False for v in res.values()):
        return fail("Подписка не подтверждена")
    if any(v is None for v in res.values()):
        return fail("Не удалось проверить подписку. Попробуйте ещё раз")

    dice = random.randint(1, 6)  # только для анимации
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

    if fast:
        # сначала занимаем победу, потом записываем участника
        if not await asyncio.to_thread(_claim, gw["id"]):
            return fail("Опоздали: приз уже забрали")
        st = await asyncio.to_thread(_insert, gw["id"], user["id"], name)
        if st == "error":
            await asyncio.to_thread(_unclaim, gw["id"])
            return fail("Не удалось записать участие. Попробуйте ещё раз")
        await asyncio.to_thread(db.finish_giveaway, gw["id"])
        await asyncio.to_thread(db.save_winners, gw["id"], [{"user_id": user["id"], "username": name}])
        who = f"@{user['username']}" if user.get("username") else name
        try:
            import html as _h
            await bot.send_message(gw["chat_id"], f"⚡ <b>ФАСТ-КЛИК ЗАВЕРШЕН!</b>\nПобедитель: {_h.escape(who)}", parse_mode="HTML")
        except Exception:
            pass
        ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
        n = await asyncio.to_thread(_count, gw["id"])
        return web.json_response({"ok": True, "ticket": ticket, "dice": dice, "participants": n, "finished": True})

    st = await asyncio.to_thread(_add, gw["id"], user["id"], name)
    if st == "closed":
        return fail("Розыгрыш уже завершён")
    if st == "error":
        return fail("Не удалось записать участие. Попробуйте ещё раз")
    ticket = await asyncio.to_thread(_ticket, gw["id"], user["id"])
    n = await asyncio.to_thread(_count, gw["id"])
    return web.json_response({"ok": True, "ticket": ticket, "dice": dice, "participants": n})
