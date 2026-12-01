import os
import random
from datetime import datetime
import pytz
from supabase import create_client, Client

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# --- ПОДПИСКИ ---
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
    # Проверяем, не истекла ли подписка
    try:
        end_time = datetime.fromisoformat(sub['sub_until'].replace('Z', '+00:00'))
        return end_time > datetime.now(pytz.utc)
    except:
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
    participants = response.data
    random.shuffle(participants)
    winners = participants[:count]
    save_winners(giveaway_id, winners)
    return winners
