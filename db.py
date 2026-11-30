import os
from supabase import create_client, Client

# Ключи берем из переменных окружения (на Render зададим их в настройках)
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")  # секретный ключ!

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


# --- РОЗЫГРЫШИ ---

def create_giveaway(message_id: int, chat_id: int, channel_title: str, prize: str, winners_count: int):
    response = supabase.table("giveaways").insert({
        "message_id": message_id,
        "chat_id": chat_id,
        "channel_title": channel_title,
        "prize": prize,
        "winners_count": winners_count,
        "status": "active"
    }).execute()
    return response.data[0]["id"] if response.data else None


def get_active_giveaway(message_id: int, chat_id: int):
    response = supabase.table("giveaways") \
        .select("id, winners_count, prize") \
        .eq("message_id", message_id) \
        .eq("chat_id", chat_id) \
        .eq("status", "active") \
        .execute()
    return response.data[0] if response.data else None


def finish_giveaway(giveaway_id: int):
    supabase.table("giveaways").update({"status": "finished"}) \
        .eq("id", giveaway_id).execute()


# --- УЧАСТНИКИ ---

def add_participant(giveaway_id: int, user_id: int, username: str | None):
    try:
        supabase.table("participants").insert({
            "giveaway_id": giveaway_id,
            "user_id": user_id,
            "username": username
        }).execute()
        return True  # добавлен
    except Exception:
        return False  # уже участвует (нарушен unique)


def get_random_winners(giveaway_id: int, count: int):
    # Supabase не умеет ORDER BY RANDOM(), поэтому тянем всех и перемешиваем в Python
    import random
    response = supabase.table("participants") \
        .select("user_id, username") \
        .eq("giveaway_id", giveaway_id) \
        .execute()
    participants = response.data
    random.shuffle(participants)
    return participants[:count]
