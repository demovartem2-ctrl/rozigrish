import asyncio
import logging
import sqlite3
import random
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest

# --- НАСТРОЙКИ ---
TOKEN = "1619:0HuODC2FWEH6jIxKfIRUVA9TFv7jgUmQRxM" # ЗАМЕНИ НА НОВЫЙ!

logging.basicConfig(level=logging.INFO)
bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# --- БАЗА ДАННЫХ ---
def init_db():
    conn = sqlite3.connect('giveaway.db')
    c = conn.cursor()
    # Таблица розыгрышей (добавлен канал)
    c.execute('''CREATE TABLE IF NOT EXISTS giveaways
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, 
                  message_id INTEGER, 
                  chat_id INTEGER, 
                  channel_title TEXT,
                  prize TEXT, 
                  winners_count INTEGER, 
                  status TEXT DEFAULT 'active')''')
    # Таблица участников
    c.execute('''CREATE TABLE IF NOT EXISTS participants
                 (giveaway_id INTEGER, 
                  user_id INTEGER, 
                  username TEXT,
                  UNIQUE(giveaway_id, user_id))''')
    conn.commit()
    conn.close()

init_db()

# --- СОСТОЯНИЯ ---
class GiveawayForm(StatesGroup):
    channel = State() # Шаг 1: Указываем канал
    prize = State()   # Шаг 2: Приз
    winners = State() # Шаг 3: Кол-во победителей
    text = State()    # Шаг 4: Текст поста

# --- ХЕНДЛЕРЫ ---

@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я бот для розыгрышей.\n\n"
        "Чтобы провести розыгрыш в **своем канале**, сделай меня администратором канала (с правом публикации сообщений) и напиши команду /newgiveaway.\n\n"
        "Если ты участник — просто нажми кнопку в посте с розыгрышем."
    )

@router.message(Command("newgiveaway"))
async def cmd_new_giveaway(message: Message, state: FSMContext):
    await state.set_state(GiveawayForm.channel)
    await message.answer(
        "Шаг 1/4. Отправь мне **ID канала** или **@username** канала (например: @my_channel).\n\n"
        "⚠️ **Важно:** Я должен быть добавлен в этот канал как **Администратор** с правом 'Публикация сообщений'."
    )

@router.message(GiveawayForm.channel)
async def process_channel(message: Message, state: FSMContext):
    channel = message.text.strip()
    await state.update_data(channel=channel)
    
    # Проверка, что бот админ в канале
    try:
        chat = await bot.get_chat(channel)
        member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
        
        if member.status not in ["administrator", "creator"]:
            await message.answer("❌ Я не администратор этого канала. Пожалуйста, добавь меня в админы канала и попробуй снова.")
            return
        
        # Сохраняем ID и название канала
        await state.update_data(chat_id=chat.id, channel_title=chat.title)
        await state.set_state(GiveawayForm.prize)
        await message.answer(f"✅ Канал **{chat.title}** найден. Я в нем админ.\n\nШаг 2/4. Введи название приза (например: 3 Редо за 50 звезд):")
        
    except Exception as e:
        await message.answer("❌ Ошибка: не могу найти канал. Проверь правильность написания и что я добавлен в админы.")
        logging.error(e)

@router.message(GiveawayForm.prize)
async def process_prize(message: Message, state: FSMContext):
    await state.update_data(prize=message.text)
    await state.set_state(GiveawayForm.winners)
    await message.answer("Шаг 3/4. Сколько победителей будет?")

@router.message(GiveawayForm.winners)
async def process_winners(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer("Введи число!")
        return
    await state.update_data(winners=int(message.text))
    await state.set_state(GiveawayForm.text)
    await message.answer("Шаг 4/4. Введи текст сообщения для розыгрыша (можно с HTML разметкой):")

@router.message(GiveawayForm.text)
async def process_text(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    
    chat_id = data['chat_id']
    channel_title = data['channel_title']
    prize = data['prize']
    winners_count = data['winners']
    
    text = f"🔥 <b>РОЗЫГРЫШ</b>\n\n{message.text}\n\n🎁 Приз: {prize}\n👑 Победителей: {winners_count}\n\nНажми кнопку ниже, чтобы участвовать!"
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Участвовать", callback_data="join_giveaway")]
    ])
    
    try:
        # Публикуем пост в канале
        sent_msg = await bot.send_message(chat_id=chat_id, text=text, reply_markup=kb, parse_mode="HTML")
        
        # Сохраняем в БД
        conn = sqlite3.connect('giveaway.db')
        c = conn.cursor()
        c.execute("INSERT INTO giveaways (message_id, chat_id, channel_title, prize, winners_count) VALUES (?, ?, ?, ?, ?)",
                  (sent_msg.message_id, chat_id, channel_title, prize, winners_count))
        conn.commit()
        conn.close()
        
        await message.answer(f"✅ Розыгрыш успешно опубликован в канале **{channel_title}**!")
        
    except TelegramBadRequest as e:
        await message.answer(f"❌ Ошибка при публикации: {e}\n\nУбедись, что я админ с правом публикации.")

# Кнопка "Участвовать"
@router.callback_query(F.data == "join_giveaway")
async def join_giveaway(callback: CallbackQuery):
    conn = sqlite3.connect('giveaway.db')
    c = conn.cursor()
    
    # Находим активный розыгрыш по message_id сообщения, на котором нажали кнопку
    # В callback.message хранится сообщение канала
    c.execute("SELECT id FROM giveaways WHERE message_id = ? AND chat_id = ? AND status = 'active'", 
              (callback.message.message_id, callback.message.chat.id))
    gw = c.fetchone()
    
    if not gw:
        await callback.answer("Этот розыгрыш уже завершен или не найден!", show_alert=True)
        conn.close()
        return

    gw_id = gw[0]
    
    try:
        c.execute("INSERT INTO participants (giveaway_id, user_id, username) VALUES (?, ?, ?)",
                  (gw_id, callback.from_user.id, callback.from_user.username or callback.from_user.full_name))
        conn.commit()
        await callback.answer("Ты успешно участвуешь в розыгрыше! Удачи! 🍀", show_alert=True)
    except sqlite3.IntegrityError:
        await callback.answer("Ты уже участвуешь в этом розыгрыше! 😉", show_alert=True)
    finally:
        conn.close()

# --- ВЫБОР ПОБЕДИТЕЛЯ (через Reply или команду) ---
# Чтобы автор розыгрыша мог сам его завершить, дадим ему команду /pickwinner, которую он пишет в ответ на пост
@router.message(Command("pickwinner"))
async def pick_winner(message: Message):
    if not message.reply_to_message:
        await message.answer("Ответь этой командой на сообщение с розыгрышем в канале (или перешли его сюда), чтобы выбрать победителя.")
        return
    
    # Берем данные из сообщения, на которое ответили
    target_msg = message.reply_to_message
    conn = sqlite3.connect('giveaway.db')
    c = conn.cursor()
    
    c.execute("SELECT id, winners_count, prize FROM giveaways WHERE message_id = ? AND chat_id = ? AND status = 'active'", 
              (target_msg.message_id, target_msg.chat.id))
    gw = c.fetchone()
    
    if not gw:
        await message.answer("Не найден активный розыгрыш для этого сообщения.")
        conn.close()
        return
        
    gw_id, winners_count, prize = gw
    
    # Выбираем случайных
    c.execute("SELECT user_id, username FROM participants WHERE giveaway_id = ? ORDER BY RANDOM() LIMIT ?", (gw_id, winners_count))
    winners = c.fetchall()
    
    if not winners:
        await message.answer("Никто не участвовал 😢")
        conn.close()
        return
    
    c.execute("UPDATE giveaways SET status = 'finished' WHERE id = ?", (gw_id,))
    conn.commit()
    conn.close()
    
    winner_text = "🎉 <b>ИТОГИ РОЗЫГРЫША!</b> 🎉\n\n"
    winner_text += f"Приз: {prize}\n\n"
    winner_text += "<b>Победители:</b>\n"
    
    for i, w in enumerate(winners, 1):
        if w[1]:
            winner_text += f"Выбор #{i}: @{w[1]}\n"
        else:
            winner_text += f"Выбор #{i}: <a href='tg://user?id={w[0]}'>Пользователь</a>\n"
            
    await message.answer(winner_text, parse_mode="HTML")

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
