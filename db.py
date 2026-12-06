import os
import random
from datetime import datetime
import pytz
from supabase import create_client, Client

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

_rng = random.SystemRandom()  # честный выбор победителей (не псевдослучайный Mersenne Twister)


# --- ПОДПИСКИ (оставлено для совместимости со старой базой) ---
def get_subscription(user_id: int):
    response = supabase.table("user_subscriptions").select("*").eq("user_id", user_id).execute()
    if not response.data:
        return None
    return response.data[0]

def set_subscription(user_id: int, sub_until_iso: str):
    supabase.table("user_subscriptions").upsert({
        "user_id": user_id,
        "sub_until": sub_until_iso
    }).execute()

def check_active_sub(user_id: int):
    sub = get_subscription(user_id)
    if not sub or not sub.get('sub_until'):
        return False
    try:
        end_time = datetime.fromisoformat(sub['sub_until'].replace('Z', '+00:00'))
        return end_time > datetime.now(pytz.utc)
    except Exception:
        return False

# --- РОЗЫГРЫШИ ---
def create_giveaway(message_id: int, chat_id: int, channel_title: str, prize: str, winners_count: int, end_time, end_type: str, target_participants: int, required_channels: list, creator_id: int, giveaway_type: str):
    response = supabase.table("giveaways").insert({
        "message_id": message_id, "chat_id": chat_id, "channel_title": channel_title,
        "prize": prize, "winners_count": winners_count, "status": "active",
        "end_time": end_time, "end_type": end_type, "target_participants": target_participants,
        "required_channels": required_channels, "creator_id": creator_id, "giveaway_type": giveaway_type
    }).execute()
    return response.data[0]["id"] if response.data else None

def get_active_giveaway(message_id: int, chat_id: int):
    response = supabase.table("giveaways").select("*").eq("message_id", message_id).eq("chat_id", chat_id).eq("status", "active").execute()
    return response.data[0] if response.data else None

def get_all_active_giveaways():
    response = supabase.table("giveaways").select("*").eq("status", "active").execute()
    return response.data

def get_participants_count(giveaway_id: int):
    response = supabase.table("participants").select("id", count="exact").eq("giveaway_id", giveaway_id).execute()
    return response.count

def finish_giveaway(giveaway_id: int):
    supabase.table("giveaways").update({"status": "finished"}).eq("id", giveaway_id).execute()

def claim_finish(giveaway_id: int) -> bool:
    """Атомарно закрывает розыгрыш. True получает только тот, кто закрыл первым:
    так «кто первый» не даёт двух победителей, а итоги не публикуются дважды."""
    try:
        r = (supabase.table("giveaways").update({"status": "finished"})
             .eq("id", giveaway_id).eq("status", "active").execute())
        return bool(r.data)
    except Exception:
        return False

def reopen(giveaway_id: int):
    """Откатывает claim_finish, если подведение итогов упало: розыгрыш снова можно завершить."""
    try:
        supabase.table("giveaways").update({"status": "active"}).eq("id", giveaway_id).execute()
    except Exception:
        pass

def add_participant(giveaway_id: int, user_id: int, username: str | None):
    try:
        gw = supabase.table("giveaways").select("status").eq("id", giveaway_id).execute()
        if gw.data and gw.data[0]['status'] == 'finished':
            return False
        supabase.table("participants").insert({"giveaway_id": giveaway_id, "user_id": user_id, "username": username}).execute()
        return True
    except Exception:
        return False

# --- ИТОГИ (сохраняются, чтобы их можно было посмотреть в мини-аппе) ---
def get_saved_winners(giveaway_id: int):
    """Список сохранённых победителей или None, если итоги ещё не сохранены."""
    try:
        r = supabase.table("giveaways").select("winners").eq("id", giveaway_id).execute()
        if r.data:
            return r.data[0].get("winners")
    except Exception:
        pass
    return None

def save_winners(giveaway_id: int, winners: list):
    """Сохраняет победителей. Если колонки winners нет в таблице, тихо пропускает."""
    try:
        data = [{"user_id": w.get("user_id"), "username": w.get("username")} for w in winners]
        supabase.table("giveaways").update({"winners": data}).eq("id", giveaway_id).execute()
    except Exception:
        pass

def get_random_winners(giveaway_id: int, count: int):
    saved = get_saved_winners(giveaway_id)
    if saved is not None:  # итоги уже подведены: отдаём тех же победителей
        return saved
    response = supabase.table("participants").select("user_id, username").eq("giveaway_id", giveaway_id).execute()
    participants = response.data or []
    try:  # забаненные не могут выиграть, даже если запретили уже после участия
        b = (supabase.table("bans").select("user_id")
             .or_(f"giveaway_id.is.null,giveaway_id.eq.{int(giveaway_id)}").execute().data or [])
        banned = {x["user_id"] for x in b}
        participants = [p for p in participants if p["user_id"] not in banned]
    except Exception:
        pass
    _rng.shuffle(participants)
    winners = participants[:max(1, int(count or 1))]
    save_winners(giveaway_id, winners)
    return winners


# --- ЗАПРЕТ УЧАСТИЯ (бан) ---
def is_banned(giveaway_id: int, user_id: int) -> bool:
    """True, если пользователю запрещено участвовать (во всех розыгрышах или в этом)."""
    try:
        r = (supabase.table("bans").select("id").eq("user_id", user_id)
             .or_(f"giveaway_id.is.null,giveaway_id.eq.{int(giveaway_id)}").limit(1).execute())
        return bool(r.data)
    except Exception:
        return False

def _ban_filter(q, user_id, giveaway_id):
    q = q.eq("user_id", user_id)
    return q.is_("giveaway_id", "null") if giveaway_id is None else q.eq("giveaway_id", giveaway_id)

def ban_user(user_id: int, giveaway_id: int | None = None) -> bool:
    try:
        if _ban_filter(supabase.table("bans").select("id"), user_id, giveaway_id).limit(1).execute().data:
            return True
        supabase.table("bans").insert({"user_id": user_id, "giveaway_id": giveaway_id}).execute()
        return True
    except Exception:
        return False

def unban_user(user_id: int, giveaway_id: int | None = None) -> bool:
    try:
        _ban_filter(supabase.table("bans").delete(), user_id, giveaway_id).execute()
        return True
    except Exception:
        return False

def list_bans(giveaway_id: int | None = None) -> list:
    try:
        q = supabase.table("bans").select("user_id")
        q = q.is_("giveaway_id", "null") if giveaway_id is None else q.eq("giveaway_id", giveaway_id)
        return [x["user_id"] for x in (q.execute().data or [])]
    except Exception:
        return []

def remove_participant(giveaway_id: int, user_id: int):
    try:
        supabase.table("participants").delete().eq("giveaway_id", giveaway_id).eq("user_id", user_id).execute()
    except Exception:
        pass

def remove_participant_everywhere(user_id: int):
    """Глобальный бан: убирает пользователя из всех идущих розыгрышей."""
    for g in get_all_active_giveaways() or []:
        remove_participant(g["id"], user_id)

def set_closed(giveaway_id: int, closed: bool):
    """Пауза/возобновление приёма участников (нужна колонка giveaways.entries_closed)."""
    supabase.table("giveaways").update({"entries_closed": bool(closed)}).eq("id", giveaway_id).execute()

# --- ОТЛОЖЕННАЯ ПУБЛИКАЦИЯ ---
def add_scheduled(row: dict):
    r = supabase.table("scheduled_giveaways").insert(row).execute()
    return r.data[0]["id"] if r.data else None

def get_due_scheduled(now_iso: str) -> list:
    r = (supabase.table("scheduled_giveaways").select("*").eq("status", "pending")
         .lte("publish_at", now_iso).order("publish_at").limit(20).execute())
    return r.data or []

def update_scheduled(sid: int, fields: dict, only_status: str | None = None) -> bool:
    q = supabase.table("scheduled_giveaways").update(fields).eq("id", sid)
    if only_status:
        q = q.eq("status", only_status)
    return bool(q.execute().data)

def list_scheduled(creator_id: int) -> list:
    try:
        r = (supabase.table("scheduled_giveaways").select("*").eq("creator_id", creator_id)
             .eq("status", "pending").order("publish_at").execute())
        return r.data or []
    except Exception:
        return []


# --- ПОЖЕРТВОВАНИЯ (Telegram Stars) ---
def add_donation(user_id: int, username: str | None, stars: int, charge_id: str | None = None) -> bool:
    try:
        supabase.table("donations").insert({
            "user_id": user_id, "username": username, "stars": stars, "charge_id": charge_id
        }).execute()
        return True
    except Exception:  # в т.ч. повторная запись того же платежа (charge_id уникален)
        return False

def list_donations(limit: int = 30) -> list:
    try:
        r = supabase.table("donations").select("*").order("id", desc=True).limit(limit).execute()
        return r.data or []
    except Exception:
        return []

def donation_totals() -> dict:
    try:
        rows = supabase.table("donations").select("user_id,stars").limit(10000).execute().data or []
    except Exception:
        rows = []
    return {"stars": sum(r["stars"] for r in rows), "count": len(rows), "donors": len({r["user_id"] for r in rows})}
