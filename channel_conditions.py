"""Subscription conditions: enforce confirmed membership when Telegram can check it."""
import asyncio
import logging
import re

logger = logging.getLogger(__name__)
UNVERIFIED = 'unverified'
_USERNAME = re.compile(r'[A-Za-z0-9_]{1,32}')
_CHANNEL_ID = re.compile(r'-100\d{1,16}')
_INVITE = re.compile(r'(?:\+|joinchat/)[A-Za-z0-9_-]{1,128}')


def normalize(value):
    value = str(value).strip()
    value = re.sub(r'^(?:https?://)?(?:t\.me|telegram\.me)/', '', value, flags=re.I).rstrip('/')
    if _INVITE.fullmatch(value):
        return 'https://t.me/' + value
    if _CHANNEL_ID.fullmatch(value):
        return value
    value = value.lstrip('@')
    if _USERNAME.fullmatch(value) and not value.isdigit():
        return '@' + value.lower()
    raise ValueError('Укажите @username, ID -100… или ссылку-приглашение t.me/+…')


def chat_id(value):
    value = normalize(value)
    if value.startswith('https://'):
        return None  # Bot API cannot resolve private invite hashes into chat IDs.
    return int(value) if _CHANNEL_ID.fullmatch(value) else value


def url(value):
    try:
        value = normalize(value)
    except ValueError:
        return ''
    if value.startswith('https://'):
        return value
    return '' if _CHANNEL_ID.fullmatch(value) else 'https://t.me/' + value[1:]


def unavailable(error):
    """Only access/lookup errors are soft; temporary/network errors remain retryable."""
    # aiogram exposes Telegram's error description in the message; custom API uses equivalent text.
    name = type(error).__name__
    if name == 'TelegramForbiddenError':
        return True
    if name not in ('TelegramBadRequest', 'TelegramNotFound'):
        return False
    msg = str(error).lower()
    return any(s in msg for s in (
        'chat not found', 'channel not found', 'chat_admin_required', 'chat admin required',
        'not enough rights', 'not an administrator', 'not a member', 'bot is not a member',
        'member list is inaccessible', 'member_list_is_inaccessible', 'channel_private',
        'channel private', 'peer_id_invalid', 'chat_id_invalid', 'chat not accessible',
        'administrator rights', 'member list', 'channel_invalid', 'chat_id is empty',
    ))


async def check_one(bot, uid, value):
    try:
        cid = chat_id(value)
    except ValueError:
        return UNVERIFIED  # compatibility with old stored conditions that cannot be resolved
    if cid is None:
        return UNVERIFIED
    for attempt in range(2):
        try:
            member = await asyncio.wait_for(bot.get_chat_member(chat_id=cid, user_id=uid), timeout=5)
            if member.status in ('creator', 'administrator', 'member'):
                return True
            if member.status == 'restricted':
                return bool(getattr(member, 'is_member', False))
            if member.status in ('left', 'kicked'):
                return False
            return None
        except Exception as exc:
            logger.warning('Subscription check %s: %s (%s)', value, type(exc).__name__, exc)
            if unavailable(exc):
                return UNVERIFIED
            # A member lookup may fail with an unfamiliar error on a channel where
            # we have no rights. Determine bot access separately, without treating
            # an unavailable network as a successful subscription check.
            if type(exc).__name__ in ('TelegramBadRequest', 'TelegramNotFound'):
                try:
                    own = await asyncio.wait_for(bot.get_chat_member(chat_id=cid, user_id=bot.id), timeout=5)
                    if own.status not in ('administrator', 'creator'):
                        return UNVERIFIED
                except Exception as own_exc:
                    if unavailable(own_exc):
                        return UNVERIFIED
            if attempt == 0:
                await asyncio.sleep(.2)
    return None


async def check_all(bot, uid, channels):
    statuses = await asyncio.gather(*(check_one(bot, uid, c) for c in channels))
    return dict(zip(map(str, channels), statuses))
