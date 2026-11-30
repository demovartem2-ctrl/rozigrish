import os
import random
from supabase import create_client, Client

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

def create_giveaway(message_id: int, chat_id: int, channel_title: str, prize: str, winners_count: int, end_time, end_type: str, target_participants: int, required_channels: list, creator_id: int, giveaway_type: str):
    response = supabase.table("giveaways").insert({
        "message_id": message_id,
        "chat_id": chat_id,
        "channel_title": channel_title,
        "prize": prize,
        "winners_count": winners_count,
        "status": "active",
        "end_time": end_time,
        "end_type": end_type,
        "target_participants": target_participants,
        "required_channels": required_channels,
        "creator_id": creator_id,
        "giveaway_type": giveaway_type # 'random' или 'fast_click'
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
        # Проверяем, не завершен ли уже розыгрыш (защита от гонки)
        gw = supabase.table("giveaways").select("status").eq("id", giveaway_id).execute()
        if gw.data and gw.data[0]['status'] == 'finished':
            return False # Розыгрыш уже завершен кем-то другим
            
        supabase.table("participants").insert({
            "giveaway_id": giveaway_id,
            "user_id": user_id,
            "username": username
        }).execute()
        return True
    except Exception:
        return False

def get_random_winners(giveaway_id: int, count: int):
    response = supabase.table("participants").select("user_id, username").eq("giveaway_id", giveaway_id).execute()
    participants = response.data
    random.shuffle(participants)
    return participants[:count]

def get_first_participant(giveaway_id: int):
    # Получаем самого первого участника по ID записи
    response = supabase.table("participants").select("user_id, username").eq("giveaway_id", giveaway_id).order("id", desc=False).limit(1).execute()
    return response.data[0] if response.data else None
