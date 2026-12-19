import asyncio
import logging
from datetime import datetime
import pytz
import db
import publisher

async def check_giveaways(bot):
    msk_tz = pytz.timezone('Europe/Moscow')
    while True:
        try:
            active_gws = db.get_all_active_giveaways()
            now = datetime.now(msk_tz)
            for gw in active_gws:
                if gw.get('giveaway_type') == 'fast_click':
                    continue
                should_finish = False
                if gw['end_type'] in ('time', 'both') and gw.get('end_time'):
                    end_time_str = gw['end_time'].replace('Z', '+00:00')
                    end_time = datetime.fromisoformat(end_time_str).astimezone(msk_tz)
                    if now >= end_time: should_finish = True
                if not should_finish and gw['end_type'] in ('participants', 'both') and gw.get('target_participants'):
                    if db.get_participants_count(gw['id']) >= gw['target_participants']: should_finish = True
                if should_finish:
                    await finish_giveaway(bot, gw)
        except Exception as e:
            logging.error(f"Ошибка в scheduler: {e}")
        await asyncio.sleep(15)

async def finish_giveaway(bot, gw):
    if gw.get('status') == 'active':
        await publisher.finish_now(bot, gw)
