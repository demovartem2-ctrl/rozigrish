"""Telegram HTML for channel posts and private cards. Escape all dynamic text at the edge."""
import html
import re
from datetime import datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import channel_conditions

MSK = ZoneInfo('Europe/Moscow')
MENU = ('🎁 <b>Розыгрыши в Telegram</b>\n\n'
        '<b>Организатору</b> · Создайте розыгрыш с фото и условиями или откройте список своих розыгрышей.\n\n'
        '<b>Участнику</b> · В «Моих билетах» — номера и результаты.\n\n'
        '<i>Создавать розыгрыши и участвовать можно бесплатно.</i>')
HELP = ('❔ <b>Как провести розыгрыш</b>\n\n'
        '<b>1.</b> Добавьте бота администратором в канал публикации.\n'
        '<b>2.</b> Укажите приз, условия и время. Фото можно добавить по желанию.\n'
        '<b>3.</b> Проверьте предпросмотр и опубликуйте сразу или по расписанию.\n\n'
        'В «Моих розыгрышах» можно поставить приём на паузу, скопировать настройки или завершить розыгрыш.\n\n'
        '<b>Команды</b> · /menu — главное меню · /tickets — мои билеты · /donate — поддержать проект')
TICKETS = ('🎟 <b>Мои билеты</b>\n\nНомера билетов, статус розыгрышей и результаты. '
           'История участия видна только вам.')
DONATE = ('💖 <b>Поддержать проект</b>\n\nРозыгрыши бесплатны. Если бот полезен, '
          'можете по желанию отправить Telegram Stars.')


def esc(value):
    return html.escape(str(value if value is not None else ''))


def rules(kind, winners, end_type, end_time, target):
    if kind == 'fast_click':
        return ['⚡ Приз получает тот, кто первым нажмёт кнопку.']
    lines = [f'🏆 <b>Победителей:</b> {int(winners or 1)}']
    deadline = None
    if end_type in ('time', 'both') and end_time:
        date = datetime.fromisoformat(str(end_time).replace('Z', '+00:00'))
        if date.tzinfo is None:
            date = date.replace(tzinfo=MSK)
        deadline = date.astimezone(MSK).strftime('%d.%m.%Y в %H:%M МСК')
    if end_type == 'both' and deadline and target:
        lines.append(f'⏳ <b>Итоги:</b> {deadline} или при {int(target)} участниках — что наступит раньше.')
    elif deadline:
        lines.append(f'⏳ <b>Итоги:</b> {deadline}')
    elif end_type == 'participants' and target:
        lines.append(f'👥 <b>Итоги:</b> при {int(target)} участниках.')
    elif end_type == 'manual':
        lines.append('⏳ <b>Итоги:</b> когда организатор завершит розыгрыш.')
    return lines


def post(p, compact=False):
    fast = p['g_type'] == 'fast_click'
    head = '⚡ <b>Фаст-клик</b>' if fast else '🎁 <b>Розыгрыш</b>'
    intro = f'{head}\n<b>Приз:</b> {esc(p["prize"])}'
    description = str(p.get('post_text') or '').strip()
    if description == 'Участвуйте!':
        description = ''  # previous versions stored this default in scheduled rows
    links = []
    for number, ch in enumerate(p['req_channels'], 1):
        url = channel_conditions.url(ch)
        title = f'Закрытый канал {number}' if url.startswith(('https://t.me/+', 'https://t.me/joinchat/')) else ch
        label = f'<a href="{esc(url)}">{esc(title)}</a>' if url else esc(title)
        links.append(label if compact else '• ' + label)
    sections = [intro, esc(description), '\n'.join(rules(p['g_type'], p['winners'], p.get('end_type'), p.get('end_time'), p.get('target_part')))]
    if links:
        heading = '📌 <b>Условия участия</b>\nПодпишитесь на каналы:'
        sections.append(heading + '\n' + (', ' if compact else '\n').join(links) + '\n<i>Бот проверяет подписки там, где это возможно.</i>')
    if not compact:
        sections.append('<i>Нажмите кнопку под постом, чтобы участвовать.</i>' if not fast else '<i>Готовы? Нажмите кнопку под постом.</i>')
    return '\n\n'.join(filter(None, sections))


def legacy_photo_post(p):
    """Caption used when older scheduled uploads were accepted."""
    links = []
    for number, ch in enumerate(p['req_channels'], 1):
        url = channel_conditions.url(ch)
        title = f'Закрытый канал {number}' if url.startswith(('https://t.me/+', 'https://t.me/joinchat/')) else ch
        links.append(f'<a href="{esc(url)}">{esc(title)}</a>' if url else esc(title))
    req = ('\n📌 <b>Условия:</b> подписка на ' + ', '.join(links)
           + '\n<i>Подписки проверяются там, где это доступно боту.</i>') if links else ''
    fast = p['g_type'] == 'fast_click'
    head = '⚡ <b>ФАСТ-КЛИК</b>' if fast else '🔥 <b>РОЗЫГРЫШ</b>'
    mode = '⚡ <b>Первый нажавший забирает приз!</b>' if fast else f'👑 <b>Победителей:</b> {int(p["winners"])}'
    foot = '👇 Жми кнопку! Кто нажмёт первым, тот и победил' if fast else '👇 Жми кнопку ниже, чтобы участвовать!'
    return f'{head}\n\n{esc(p["post_text"])}\n\n🎁 <b>Приз:</b> {esc(p["prize"])}\n{mode}\n{req}\n\n{foot}'


class _TextLength(HTMLParser):
    count = 0

    def handle_data(self, data):
        self.count += len(data.encode('utf-16-le')) // 2


def text_length(value):
    parser = _TextLength()
    parser.feed(value)
    parser.close()
    return parser.count


def mention(w):
    name = str(w.get('username') or 'Участник')[:70]
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}', name):
        return '@' + name
    uid = str(w.get('user_id') or '')
    return f'<a href="tg://user?id={uid}">{esc(name)}</a>' if uid.isdecimal() and uid.isascii() else esc(name)


def results(prize, winners, *, fast=False, private=False):
    heading = ('⚡ <b>Итоги фаст-клика</b>' if fast else '🏆 <b>Итоги розыгрыша</b>')
    if not winners:
        heading = '🏁 <b>Розыгрыш завершён</b>'
    text = f'{heading}\n\n🎁 <b>Приз:</b> {esc(prize or "Розыгрыш")}\n\n'
    if not winners:
        return text + 'В этот раз победителей нет.'
    text += '<b>Победитель</b>' if len(winners) == 1 else '<b>Победители</b>'
    text += '\n'
    omitted = 0
    for n, winner in enumerate(winners, 1):
        line = f'{n}. {mention(winner)}'
        if private and winner.get('user_id') is not None:
            line += f' · ID <code>{esc(winner["user_id"])}</code>'
        if text_length(text + line) > 4000:
            omitted = len(winners) - n + 1
            break
        text += line + '\n'
    if omitted:
        text += f'И ещё: {omitted}. Полный список — в итогах розыгрыша.\n'
    return text.rstrip() if private else text.rstrip() + '\n\n<i>Поздравляем!</i>'


def join_card(row, *, joined=False):
    finished = row.get('status') != 'active'
    paused = row.get('entries_closed')
    fast = row.get('giveaway_type') == 'fast_click'
    state = ('Итоги доступны на странице розыгрыша.' if finished else 'Вы уже участвуете.' if joined else
             'Организатор поставил приём на паузу.' if paused else
             'Приз получит тот, кто первым нажмёт кнопку в розыгрыше.' if fast else
             'Откройте розыгрыш, чтобы посмотреть условия и получить билет.')
    label = ('🏆 Посмотреть итоги' if finished else '🎟 Посмотреть билет' if joined else
             'Открыть розыгрыш' if paused else '⚡ Открыть фаст-клик' if fast else '🎟 Участвовать')
    head = '🏁 <b>Розыгрыш завершён</b>' if finished else '⚡ <b>Фаст-клик</b>' if fast else '🎁 <b>Розыгрыш</b>'
    text = f'{head}\n\n<b>Приз:</b> {esc(row.get("prize") or "Розыгрыш")}'
    if row.get('channel_title'):
        text += f'\n<b>Канал:</b> {esc(row["channel_title"])}'
    return text + '\n\n' + state, label
