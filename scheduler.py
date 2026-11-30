import asyncio
import logging
from datetime import datetime
import pytz
import db

async def check_giveaways(bot):
    msk_tz = pytz.timezone('Europe/Moscow')
    
    while True:
        try:
            active_gws = db.get_all_active_giveaways()
            now = datetime.now(msk_tz)

            for gw in active_gws:
                # ПРОПУСКАЕМ ФАСТ-КЛИК РОЗЫГРЫШИ (они завершаются только по нажатию)
                if gw.get('giveaway_type') == 'fast_click':
                    continue

                should_finish = False

                if gw['end_type'] in ('time', 'both') and gw.get('end_time'):
                    end_time_str = gw['end_time'].replace('Z', '+00:00')
                    end_time = datetime.fromisoformat(end_time_str).astimezone(msk_tz)
                    if now >= end_time:
                        should_finish = True

                if not should_finish and gw['end_type'] in ('participants', 'both') and gw.get('target_participants'):
                    current_count = db.get_participants_count(gw['id'])
                    if current_count >= gw['target_participants']:
                        should_finish = True

                if should_finish:
                    await finish_giveaway(bot, gw)

        except Exception as e:
            logging.error(f"Ошибка в scheduler: {e}")
            
        await asyncio.sleep(15)

async def finish_giveaway(bot, gw):
    if gw.get('status') == 'finished':
        return
        
    db.finish_giveaway(gw["id"])
    winners = db.get_random_winners(gw["id"], gw["winners_count"])
    
    if not winners:
        text = "😢 Розыгрыш завершен, но участников не было."
    else:
        text = "🎉 <b>ИТОГИ РОЗЫГРЫША!</b> 🎉\n\n"
        text += f"Приз: {gw['prize']}\n\n<b>Победители:</b>\n"
        for i, w in enumerate(winners, 1):
            if w["username"]:
                text += f"Выбор #{i}: @{w['username']}\n"
            else:
                text += f"Выбор #{i}: <a href='tg://user?id={w['user_id']}'>Пользователь</a>\n"

    try:
        await bot.send_message(chat_id=gw['chat_id'], text=text, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Не удалось отправить итоги в канал: {e}")
