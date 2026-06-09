```python
import asyncio
import logging
import sys
import os
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List
import aiosqlite
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    Message, CallbackQuery, BufferedInputFile
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
import io
import pytz

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    stream=sys.stdout
)
logger = logging.getLogger(__name__)

# Конфигурация бота
BOT_TOKEN = "8660561831:AAEFQ1xBu_UQ8FfAHhVOjuh1re3xROv1bTw"
ADMIN_IDS = [1085748896]
DB_PATH = "service_center.db"
REPORTS_DIR = "reports"

# Часовой пояс
MOSCOW_TZ = pytz.timezone('Europe/Moscow')


def get_current_time():
    # Возвращает текущее время в московском часовом поясе
    return datetime.now(MOSCOW_TZ)


# Инициализация бота
bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)


# Инициализация базы данных с миграциями
async def init_db():
    # Инициализация базы данных и применение миграций при необходимости
    async with aiosqlite.connect(DB_PATH) as db:
        # Создание таблицы пользователей
        await db.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                role TEXT DEFAULT 'client',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Создание таблицы заявок
        await db.execute('''
            CREATE TABLE IF NOT EXISTS tickets (
                ticket_id TEXT PRIMARY KEY,
                user_id INTEGER,
                device_model TEXT,
                status TEXT DEFAULT 'На оценке',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                deadline TEXT,
                problem_description TEXT,
                cost REAL,
                work_done TEXT,
                chat_active INTEGER DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users (user_id)
            )
        ''')

        # Создание таблицы сообщений
        await db.execute('''
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT,
                user_id INTEGER,
                message_text TEXT,
                is_admin INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (ticket_id) REFERENCES tickets (ticket_id)
            )
        ''')

        # Создание таблицы медиафайлов
        await db.execute('''
            CREATE TABLE IF NOT EXISTS media_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT,
                file_id TEXT,
                file_type TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (ticket_id) REFERENCES tickets (ticket_id)
            )
        ''')

        # Применение миграций для отсутствующих столбцов
        await migrate_db(db)

        os.makedirs(REPORTS_DIR, exist_ok=True)
        await db.commit()
        logger.info("База данных инициализирована")


async def migrate_db(db):
    # Применение миграций базы данных
    cursor = await db.execute("PRAGMA table_info(tickets)")
    columns = await cursor.fetchall()
    column_names = [col[1] for col in columns]

    logger.info(f"Существующие столбцы в tickets: {column_names}")

    migrations = [
        ("estimate_completed", "INTEGER DEFAULT 0"),
        ("report_completed", "INTEGER DEFAULT 0"),
        ("report_pdf_path", "TEXT"),
    ]

    for col_name, col_type in migrations:
        if col_name not in column_names:
            try:
                await db.execute(f"ALTER TABLE tickets ADD COLUMN {col_name} {col_type}")
                logger.info(f"Добавлен столбец {col_name} в таблицу tickets")
            except Exception as e:
                logger.error(f"Не удалось добавить столбец {col_name}: {e}")


# FSM состояния
class ClientStates(StatesGroup):
    main_menu = State()
    get_estimate = State()
    get_estimate_model = State()
    get_estimate_screenshot = State()
    get_estimate_photos = State()
    get_estimate_problem = State()
    repair_report = State()
    support_chat = State()
    support_chat_view = State()
    support_chat_message = State()
    support_chat_file = State()


class AdminStates(StatesGroup):
    main_menu = State()
    chats_list = State()
    chat_active = State()
    chat_message = State()
    chat_file = State()
    reports_menu = State()
    reports_active = State()
    reports_completed = State()
    report_work = State()
    report_deadline = State()
    report_price = State()
    report_status = State()
    estimate_menu = State()
    estimate_active = State()
    estimate_completed = State()
    estimate_view = State()
    estimate_price = State()


# Вспомогательные функции
def generate_ticket_id(prefix: str = "TKT") -> str:
    # Генерация уникального номера заявки
    return f"{prefix}_{get_current_time().strftime('%Y%m%d%H%M%S')}_{os.urandom(4).hex()}"


async def is_admin(user_id: int) -> bool:
    # Проверка, является ли пользователь администратором
    return user_id in ADMIN_IDS


async def get_user_info(user_id: int) -> tuple:
    # Безопасное получение информации о пользователе
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT username, full_name FROM users WHERE user_id = ?",
                (user_id,)
            )
            result = await cursor.fetchone()
            if result:
                username = result[0] if result[0] else f"id{user_id}"
                full_name = result[1] if result[1] else username
                return username, full_name
    except Exception as e:
        logger.error(f"Ошибка получения информации о пользователе: {e}")
    return f"id{user_id}", f"Пользователь {user_id}"


def create_main_menu_keyboard(is_admin_user: bool = False) -> InlineKeyboardMarkup:
    # Создание клавиатуры главного меню в зависимости от роли
    builder = InlineKeyboardBuilder()

    if is_admin_user:
        builder.button(text="💬 Чаты поддержки", callback_data="admin_chats")
        builder.button(text="📊 Отчеты о ремонте", callback_data="admin_reports_menu")
        builder.button(text="🔍 Оценка устройств", callback_data="admin_estimate_menu")
    else:
        builder.button(text="📋 Получить оценку", callback_data="get_estimate")
        builder.button(text="📄 Отчет о ремонте", callback_data="repair_report")
        builder.button(text="💬 Связаться с поддержкой", callback_data="support_chat")

    builder.adjust(1)
    return builder.as_markup()


def create_back_keyboard(back_callback: str = "main_menu") -> InlineKeyboardMarkup:
    # Создание клавиатуры с кнопками назад и в главное меню
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Назад", callback_data=back_callback)
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(2)
    return builder.as_markup()


async def generate_pdf_report(ticket_data: Dict[str, Any]) -> bytes:
    # Генерация PDF-отчета о ремонте
    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    y = height - 50

    # Заголовок
    c.setFont("Helvetica-Bold", 18)
    c.drawString(50, y, "ОТЧЕТ О РЕМОНТЕ")
    y -= 30

    # Номер заявки
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, y, f"Заявка № {ticket_data.get('ticket_id', 'N/A')}")
    y -= 30

    # Разделительная линия
    c.setStrokeColorRGB(0.2, 0.4, 0.6)
    c.setLineWidth(2)
    c.line(50, y, width - 50, y)
    y -= 30

    # Основная информация
    info = [
        ("Дата создания:", ticket_data.get('created_at', 'N/A')),
        ("Устройство:", ticket_data.get('device_model', 'N/A')),
        ("Статус:", ticket_data.get('status', 'N/A')),
        ("Срок выполнения:", ticket_data.get('deadline', 'N/A')),
    ]

    for label, value in info:
        c.setFont("Helvetica-Bold", 12)
        c.drawString(50, y, label)
        c.setFont("Helvetica", 12)
        c.drawString(250, y, str(value))
        y -= 25

    y -= 15
    c.line(50, y, width - 50, y)
    y -= 30

    # Выполненные работы
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, y, "Выполненные работы:")
    y -= 25
    c.setFont("Helvetica", 12)

    work_text = ticket_data.get('work_done', 'Не указаны')
    text_object = c.beginText(50, y)
    text_object.setFont("Helvetica", 12)
    for line in work_text.split('\n'):
        text_object.textLine(line)
        y -= 20
    c.drawText(text_object)
    y -= 40

    # Стоимость работ
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, y, "Стоимость работ:")
    c.setFont("Helvetica", 14)
    cost = ticket_data.get('cost', 0)
    c.drawString(250, y, f"{cost:,.2f} руб.")

    # Подвал
    c.setFont("Helvetica", 10)
    c.drawString(50, 50, "Сервисный центр \"TechHelp\"")
    c.drawString(width - 200, 50, f"Сформирован: {get_current_time().strftime('%d.%m.%Y %H:%M')}")

    c.save()
    buffer.seek(0)
    return buffer.getvalue()


# ========== ОБРАБОТЧИК КОМАНДЫ START ==========

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    # Обработчик команды /start - регистрация пользователя и показ главного меню
    user_id = message.from_user.id
    username = message.from_user.username or f"id{user_id}"
    full_name = message.from_user.full_name or username

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO users (user_id, username, full_name) VALUES (?, ?, ?)",
                (user_id, username, full_name)
            )
            if await is_admin(user_id):
                await db.execute("UPDATE users SET role = 'admin' WHERE user_id = ?", (user_id,))
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка базы данных в cmd_start: {e}")
        await message.answer("Произошла ошибка при регистрации.")
        return

    if await is_admin(user_id):
        await state.set_state(AdminStates.main_menu)
        welcome_text = f"👨‍💼 Добро пожаловать, {full_name}!\n\nВыберите действие:"
    else:
        await state.set_state(ClientStates.main_menu)
        welcome_text = (
            "👋 Добро пожаловать в сервисный центр!\n\n"
            "Здесь вы можете получить отчет по оценке или ремонту "
            "вашей техники и связаться с поддержкой.\n\n"
            "Выберите действие:"
        )

    keyboard = create_main_menu_keyboard(await is_admin(user_id))
    await message.answer(welcome_text, reply_markup=keyboard)


# ========== ОБРАБОТЧИКИ КЛИЕНТА ==========

@dp.callback_query(lambda c: c.data == "get_estimate", StateFilter(ClientStates.main_menu))
async def get_estimate_start(callback: types.CallbackQuery, state: FSMContext):
    # Начало процесса создания заявки на оценку
    await callback.answer()
    await state.set_state(ClientStates.get_estimate)
    keyboard = create_back_keyboard("main_menu")
    await callback.message.edit_text(
        "📋 Для получения оценки, отправьте следующим сообщением:\n\n"
        "1️⃣ Модель ноутбука\n"
        "2️⃣ Скриншот с характеристиками системы\n"
        "3️⃣ Фотографии внешнего вида\n"
        "4️⃣ Опишите проблемы\n\n"
        "Отправьте модель вашего устройства:",
        reply_markup=keyboard
    )


@dp.message(StateFilter(ClientStates.get_estimate))
async def process_estimate_model(message: types.Message, state: FSMContext):
    # Обработка ввода модели устройства
    await state.update_data(model=message.text)
    await state.set_state(ClientStates.get_estimate_screenshot)
    keyboard = create_back_keyboard("get_estimate")
    await message.answer("📸 Отлично! Теперь отправьте скриншот с характеристиками системы", reply_markup=keyboard)


@dp.message(F.photo, StateFilter(ClientStates.get_estimate_screenshot))
async def process_screenshot(message: types.Message, state: FSMContext):
    # Обработка получения скриншота
    photo_id = message.photo[-1].file_id
    await state.update_data(screenshot=photo_id)
    await state.set_state(ClientStates.get_estimate_photos)
    keyboard = create_back_keyboard("get_estimate")
    await message.answer("📷 Теперь отправьте фотографии внешнего вида устройства", reply_markup=keyboard)


@dp.message(F.photo, StateFilter(ClientStates.get_estimate_photos))
async def process_photos(message: types.Message, state: FSMContext):
    # Обработка получения фотографий устройства
    data = await state.get_data()
    photos = data.get('photos', [])
    photos.append(message.photo[-1].file_id)
    await state.update_data(photos=photos)

    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Завершить отправку фото", callback_data="finish_photos")
    builder.button(text="🔙 Назад", callback_data="get_estimate")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1, 2)

    await message.answer(
        f"📸 Фото получено! Всего: {len(photos)}\nМожете отправить еще или завершить.",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data == "finish_photos", StateFilter(ClientStates.get_estimate_photos))
async def finish_photos(callback: types.CallbackQuery, state: FSMContext):
    # Завершение отправки фотографий и переход к описанию проблемы
    await callback.answer()
    await state.set_state(ClientStates.get_estimate_problem)
    keyboard = create_back_keyboard("get_estimate")
    await callback.message.edit_text("📝 Опишите проблемы с устройством:", reply_markup=keyboard)


@dp.message(StateFilter(ClientStates.get_estimate_problem))
async def process_problem(message: types.Message, state: FSMContext):
    # Обработка описания проблемы и сохранение заявки
    user_id = message.from_user.id
    data = await state.get_data()
    ticket_id = generate_ticket_id("EST")
    current_time = get_current_time().strftime('%Y-%m-%d %H:%M:%S')

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO tickets (ticket_id, user_id, device_model, problem_description, status, created_at) VALUES (?, ?, ?, ?, 'На оценке', ?)",
                (ticket_id, user_id, data.get('model'), message.text, current_time)
            )
            if 'screenshot' in data:
                await db.execute(
                    "INSERT INTO media_files (ticket_id, file_id, file_type, created_at) VALUES (?, ?, 'screenshot', ?)",
                    (ticket_id, data['screenshot'], current_time)
                )
            if 'photos' in data:
                for photo_id in data['photos']:
                    await db.execute(
                        "INSERT INTO media_files (ticket_id, file_id, file_type, created_at) VALUES (?, ?, 'photo', ?)",
                        (ticket_id, photo_id, current_time)
                    )
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await message.answer("Произошла ошибка при создании заявки.")
        return

    username, full_name = await get_user_info(user_id)

    # Уведомление администраторов
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id,
                                   f"🔔 <b>Новая заявка на оценку!</b>\n\n📋 Номер: {ticket_id}\n👤 Клиент: @{username}\n📱 Модель: {data.get('model', 'Не указана')}")
        except:
            pass

    await state.set_state(ClientStates.main_menu)
    keyboard = create_main_menu_keyboard(False)
    await message.answer(
        f"✅ <b>Спасибо!</b> В ближайшее время с вами свяжется мастер.\n\n📌 Номер вашей заявки: <code>{ticket_id}</code>",
        reply_markup=keyboard
    )


@dp.callback_query(lambda c: c.data == "repair_report", StateFilter(ClientStates.main_menu))
async def repair_report_start(callback: types.CallbackQuery, state: FSMContext):
    # Начало просмотра отчета о ремонте
    await callback.answer()
    await state.set_state(ClientStates.repair_report)
    keyboard = create_back_keyboard("main_menu")
    await callback.message.edit_text("📄 Чтобы просмотреть информацию по вашей заявке, отправьте её номер:",
                                     reply_markup=keyboard)


@dp.message(StateFilter(ClientStates.repair_report))
async def process_report_number(message: types.Message, state: FSMContext):
    # Поиск и отображение информации о заявке по номеру
    ticket_id = message.text.strip()
    user_id = message.from_user.id

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT * FROM tickets WHERE ticket_id = ? AND user_id = ?", (ticket_id, user_id))
            ticket = await cursor.fetchone()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await message.answer("Произошла ошибка при поиске заявки.")
        return

    if not ticket:
        await message.answer("❌ Заявка не найдена.", reply_markup=create_back_keyboard("main_menu"))
        return

    await state.set_state(ClientStates.main_menu)
    keyboard = create_main_menu_keyboard(False)

    report_text = (
        f"📋 <b>Информация по заявке</b>\n\n"
        f"🔢 Номер: <code>{ticket[0]}</code>\n"
        f"📱 Устройство: {ticket[2]}\n"
        f"📊 Статус: {ticket[3]}\n"
        f"📅 Создана: {ticket[4]}\n"
        f"📅 Срок: {ticket[5] or 'Не установлен'}\n"
        f"💰 Стоимость: {ticket[7] or 'Н/Д'}\n"
        f"🔧 Работы: {ticket[8] or 'Н/Д'}"
    )

    await message.answer(report_text, reply_markup=keyboard)


# ========== ЧАТ ПОДДЕРЖКИ ДЛЯ КЛИЕНТА ==========

@dp.callback_query(lambda c: c.data == "support_chat", StateFilter(ClientStates.main_menu))
async def support_chat_start(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка обращений клиента в поддержку
    await callback.answer()
    await state.set_state(ClientStates.support_chat)

    user_id = callback.from_user.id

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT ticket_id, created_at, status, chat_active FROM tickets WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,)
            )
            user_tickets = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await callback.message.answer("Произошла ошибка при загрузке обращений.")
        return

    builder = InlineKeyboardBuilder()

    if user_tickets:
        for ticket in user_tickets:
            status_emoji = "🟢" if ticket[3] else "🔴"
            builder.button(
                text=f"{status_emoji} Заявка {ticket[0]} ({ticket[2]})",
                callback_data=f"client_view_chat_{ticket[0]}"
            )

    builder.button(text="➕ Новое обращение", callback_data="new_chat")
    builder.button(text="🔙 Назад", callback_data="main_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(
        "💬 <b>Ваши обращения:</b>\n\n🟢 - чат активен\n🔴 - чат закрыт\n\nВыберите нужное обращение или создайте новое:",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data.startswith("client_view_chat_"), StateFilter(ClientStates.support_chat))
async def client_view_chat(callback: types.CallbackQuery, state: FSMContext):
    # Просмотр истории чата по выбранному обращению
    await callback.answer()
    ticket_id = callback.data.split("client_view_chat_")[1]
    await state.update_data(current_chat_ticket=ticket_id)
    await state.set_state(ClientStates.support_chat_view)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT m.message_text, m.created_at, m.is_admin FROM messages m WHERE m.ticket_id = ? ORDER BY m.created_at DESC LIMIT 20",
                (ticket_id,)
            )
            messages = await cursor.fetchall()

            cursor = await db.execute("SELECT chat_active FROM tickets WHERE ticket_id = ?", (ticket_id,))
            chat_active = await cursor.fetchone()
            is_active = chat_active[0] if chat_active else 0
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await callback.message.answer("Произошла ошибка при загрузке сообщений.")
        return

    history = f"📝 <b>Чат заявки {ticket_id}</b>\n\n"
    if messages:
        for msg in reversed(messages):
            sender = "👨‍💼 Поддержка" if msg[2] else "👤 Вы"
            time = msg[1][:16] if msg[1] else ""
            history += f"<b>{sender}</b> [{time}]:\n{msg[0]}\n\n"
    else:
        history += "Сообщений пока нет\n\n"

    builder = InlineKeyboardBuilder()
    if is_active:
        builder.button(text="✍️ Написать сообщение", callback_data=f"client_write_{ticket_id}")
        builder.button(text="📎 Прикрепить файл", callback_data=f"client_attach_{ticket_id}")

    builder.button(text="🔙 К списку обращений", callback_data="support_chat")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1 if is_active else 1, 2)

    await callback.message.edit_text(history, reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data.startswith("client_write_"), StateFilter(ClientStates.support_chat_view))
async def client_write_message(callback: types.CallbackQuery, state: FSMContext):
    # Начало написания сообщения в чат
    await callback.answer()
    ticket_id = callback.data.split("client_write_")[1]
    await state.update_data(current_chat_ticket=ticket_id)
    await state.set_state(ClientStates.support_chat_message)

    keyboard = create_back_keyboard("support_chat")
    await callback.message.edit_text("✍️ Введите ваше сообщение:", reply_markup=keyboard)


@dp.callback_query(lambda c: c.data.startswith("client_attach_"), StateFilter(ClientStates.support_chat_view))
async def client_attach_file_prompt(callback: types.CallbackQuery, state: FSMContext):
    # Запрос на отправку файла в чат
    await callback.answer()
    ticket_id = callback.data.split("client_attach_")[1]
    await state.update_data(current_chat_ticket=ticket_id, waiting_for_client_file=True)
    await state.set_state(ClientStates.support_chat_file)

    keyboard = create_back_keyboard("support_chat")
    await callback.message.edit_text("📎 Отправьте файл (фото или документ):", reply_markup=keyboard)


@dp.message(F.photo | F.document, StateFilter(ClientStates.support_chat_file))
async def client_file_upload(message: types.Message, state: FSMContext):
    # Обработка и пересылка файла от клиента
    data = await state.get_data()
    ticket_id = data.get('current_chat_ticket')
    current_time = get_current_time().strftime('%Y-%m-%d %H:%M:%S')

    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = 'photo'
    else:
        file_id = message.document.file_id
        file_type = 'document'

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO media_files (ticket_id, file_id, file_type, created_at) VALUES (?, ?, ?, ?)",
                (ticket_id, file_id, file_type, current_time)
            )
            await db.commit()

            # Пересылка файла администраторам
            for admin_id in ADMIN_IDS:
                try:
                    if message.photo:
                        await bot.send_photo(admin_id, file_id, caption=f"📎 Файл от клиента по заявке {ticket_id}")
                    else:
                        await bot.send_document(admin_id, file_id, caption=f"📎 Файл от клиента по заявке {ticket_id}")
                except:
                    pass
    except Exception as e:
        logger.error(f"Ошибка сохранения файла: {e}")

    await state.update_data(waiting_for_client_file=False)
    await state.set_state(ClientStates.support_chat_view)
    await message.answer("✅ Файл отправлен в поддержку!")


@dp.callback_query(lambda c: c.data == "new_chat", StateFilter(ClientStates.support_chat))
async def new_chat_handler(callback: types.CallbackQuery, state: FSMContext):
    # Создание нового обращения в поддержку
    await callback.answer()
    await state.set_state(ClientStates.support_chat_message)
    keyboard = create_back_keyboard("support_chat")
    await callback.message.edit_text("📝 Опишите вашу проблему:", reply_markup=keyboard)


@dp.message(StateFilter(ClientStates.support_chat_message))
async def process_chat_message(message: types.Message, state: FSMContext):
    # Обработка нового сообщения в чате и создание заявки
    user_id = message.from_user.id
    data = await state.get_data()
    current_time = get_current_time().strftime('%Y-%m-%d %H:%M:%S')
    ticket_id = data.get('current_chat_ticket')

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            if not ticket_id:
                ticket_id = generate_ticket_id("SUP")
                await db.execute(
                    "INSERT INTO tickets (ticket_id, user_id, problem_description, status, chat_active, created_at) VALUES (?, ?, ?, 'В обработке', 1, ?)",
                    (ticket_id, user_id, message.text, current_time)
                )

            await db.execute(
                "INSERT INTO messages (ticket_id, user_id, message_text, is_admin, created_at) VALUES (?, ?, ?, 0, ?)",
                (ticket_id, user_id, message.text, current_time)
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await message.answer("Произошла ошибка при отправке сообщения.")
        return

    username, _ = await get_user_info(user_id)

    # Уведомление администраторов
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id,
                                   f"💬 <b>Новое сообщение!</b>\n\n📋 Заявка: {ticket_id}\n👤 Клиент: @{username}")
        except:
            pass

    await state.set_state(ClientStates.main_menu)
    keyboard = create_main_menu_keyboard(False)
    await message.answer(f"✅ <b>Сообщение отправлено!</b>\n\n📌 Номер обращения: <code>{ticket_id}</code>",
                         reply_markup=keyboard)


# ========== ОБРАБОТЧИКИ ЧАТА ДЛЯ АДМИНИСТРАТОРА ==========

@dp.callback_query(lambda c: c.data == "admin_chats", StateFilter(AdminStates.main_menu))
async def admin_chats_list(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка активных чатов для администратора
    await callback.answer()
    await state.set_state(AdminStates.chats_list)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT t.ticket_id, t.device_model, t.user_id FROM tickets t WHERE t.chat_active = 1 ORDER BY t.created_at DESC"
            )
            active_chats = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await callback.message.answer("Произошла ошибка при загрузке чатов.")
        return

    builder = InlineKeyboardBuilder()

    if active_chats:
        for chat in active_chats:
            ticket_id = chat[0]
            model = chat[1] or 'Не указано'
            user_id = chat[2]
            username, _ = await get_user_info(user_id)
            builder.button(text=f"💬 {username} ({model})", callback_data=f"admin_chat_{ticket_id}")
    else:
        builder.button(text="Нет активных чатов", callback_data="noop")

    builder.button(text="🔙 Назад", callback_data="main_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text("💬 <b>Активные чаты с клиентами:</b>\n\nВыберите чат:",
                                     reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data.startswith("admin_chat_") and len(c.data.split("_")) == 3,
                   StateFilter(AdminStates.chats_list))
async def admin_chat_open(callback: types.CallbackQuery, state: FSMContext):
    # Открытие выбранного чата администратором
    await callback.answer()
    ticket_id = callback.data.split("admin_chat_")[1]
    await state.update_data(admin_chat_ticket=ticket_id)
    await state.set_state(AdminStates.chat_active)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT m.message_text, m.created_at, m.is_admin FROM messages m WHERE m.ticket_id = ? ORDER BY m.created_at DESC LIMIT 20",
                (ticket_id,)
            )
            messages = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}")
        await callback.message.answer("Произошла ошибка при загрузке сообщений.")
        return

    history = f"📝 <b>Чат заявки {ticket_id}</b>\n\n"
    if messages:
        for msg in reversed(messages):
            sender = "👨‍💼 Админ" if msg[2] else "👤 Клиент"
            time = msg[1][:16] if msg[1] else ""
            history += f"<b>{sender}</b> [{time}]:\n{msg[0]}\n\n"
    else:
        history += "Сообщений пока нет\n\n"

    builder = InlineKeyboardBuilder()
    builder.button(text="✍️ Написать сообщение", callback_data=f"admin_write_{ticket_id}")
    builder.button(text="📎 Прикрепить файл", callback_data=f"admin_attach_{ticket_id}")
    builder.button(text="❌ Закрыть чат", callback_data=f"admin_close_{ticket_id}")
    builder.button(text="🔙 К списку чатов", callback_data="admin_chats")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1, 1, 1, 2)

    await callback.message.edit_text(history, reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data.startswith("admin_write_"), StateFilter(AdminStates.chat_active))
async def admin_chat_write(callback: types.CallbackQuery, state: FSMContext):
    # Начало написания сообщения администратором
    await callback.answer()
    ticket_id = callback.data.split("admin_write_")[1]
    await state.update_data(admin_chat_ticket=ticket_id)
    await state.set_state(AdminStates.chat_message)
    keyboard = create_back_keyboard("admin_chats")
    await callback.message.edit_text("✍️ Введите сообщение для клиента:", reply_markup=keyboard)


@dp.callback_query(lambda c: c.data.startswith("admin_attach_"), StateFilter(AdminStates.chat_active))
async def admin_attach_file_prompt(callback: types.CallbackQuery, state: FSMContext):
    # Запрос на отправку файла администратором
    await callback.answer()
    ticket_id = callback.data.split("admin_attach_")[1]
    await state.update_data(admin_chat_ticket=ticket_id, waiting_for_admin_file=True)
    await state.set_state(AdminStates.chat_file)
    keyboard = create_back_keyboard("admin_chats")
    await callback.message.edit_text("📎 Отправьте файл для клиента:", reply_markup=keyboard)


@dp.message(F.photo | F.document, StateFilter(AdminStates.chat_file))
async def admin_file_upload(message: types.Message, state: FSMContext):
    # Обработка и отправка файла от администратора клиенту
    data = await state.get_data()
    ticket_id = data.get('admin_chat_ticket')
    current_time = get_current_time().strftime('%Y-%m-%d %H:%M:%S')

    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = 'photo'
    else:
        file_id = message.document.file_id
        file_type = 'document'

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO media_files (ticket_id, file_id, file_type, created_at) VALUES (?, ?, ?, ?)",
                (ticket_id, file_id, file_type, current_time)
            )

            cursor = await db.execute("SELECT user_id FROM tickets WHERE ticket_id = ?", (ticket_id,))
            result = await cursor.fetchone()
            await db.commit()

            if result:
                client_id = result[0]
                if message.photo:
                    await bot.send_photo(client_id, file_id, caption=f"📎 Файл от поддержки по заявке {ticket_id}")
                else:
                    await bot.send_document(client_id, file_id, caption=f"📎 Файл от поддержки по заявке {ticket_id}")
    except Exception as e:
        logger.error(f"Ошибка отправки файла: {e}")

    await state.update_data(waiting_for_admin_file=False)
    await state.set_state(AdminStates.chat_active)
    await message.answer("✅ Файл отправлен клиенту!")


@dp.message(StateFilter(AdminStates.chat_message))
async def admin_chat_send_message(message: types.Message, state: FSMContext):
    # Отправка сообщения от администратора клиенту
    data = await state.get_data()
    ticket_id = data.get('admin_chat_ticket')
    admin_id = message.from_user.id
    current_time = get_current_time().strftime('%Y-%m-%d %H:%M:%S')

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO messages (ticket_id, user_id, message_text, is_admin, created_at) VALUES (?, ?, ?, 1, ?)",
                (ticket_id, admin_id, message.text, current_time)
            )

            cursor = await db.execute("SELECT user_id FROM tickets WHERE ticket_id = ?", (ticket_id,))
            result = await cursor.fetchone()
            await db.commit()

            if result:
                client_id = result[0]
                await bot.send_message(client_id,
                                       f"💬 <b>Сообщение от поддержки</b>\n\n📋 Заявка: <code>{ticket_id}</code>\n👨‍💼 Сообщение:\n{message.text}")
    except Exception as e:
        logger.error(f"Ошибка отправки сообщения: {e}")
        await message.answer("❌ Ошибка при отправке сообщения.")
        return

    await state.set_state(AdminStates.chat_active)
    await message.answer("✅ Сообщение отправлено клиенту!")


@dp.callback_query(lambda c: c.data.startswith("admin_close_"), StateFilter(AdminStates.chat_active))
async def admin_chat_close(callback: types.CallbackQuery, state: FSMContext):
    # Закрытие чата администратором
    await callback.answer()
    ticket_id = callback.data.split("admin_close_")[1]

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE tickets SET chat_active = 0 WHERE ticket_id = ?", (ticket_id,))
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка закрытия чата: {e}")
        return

    await state.set_state(AdminStates.main_menu)
    keyboard = create_main_menu_keyboard(True)
    await callback.message.edit_text(f"✅ Чат по заявке {ticket_id} закрыт.", reply_markup=keyboard)


# ========== ОБРАБОТЧИКИ ОТЧЕТОВ ДЛЯ АДМИНИСТРАТОРА ==========

@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.main_menu))
async def admin_reports_menu(callback: types.CallbackQuery, state: FSMContext):
    # Отображение меню отчетов о ремонте
    await callback.answer()
    await state.set_state(AdminStates.reports_menu)

    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Активные заявки на ремонт", callback_data="admin_reports_active")
    builder.button(text="✅ Выполненные отчеты", callback_data="admin_reports_completed")
    builder.button(text="🔙 Назад", callback_data="main_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1, 1, 2)

    await callback.message.edit_text("📊 <b>Отчеты о ремонте</b>\n\nВыберите раздел:", reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data == "admin_reports_active", StateFilter(AdminStates.reports_menu))
async def admin_reports_active_list(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка активных заявок для формирования отчетов
    await callback.answer()
    await state.set_state(AdminStates.reports_active)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("PRAGMA table_info(tickets)")
            columns = await cursor.fetchall()
            column_names = [col[1] for col in columns]

            if 'report_completed' in column_names:
                query = """SELECT t.ticket_id, t.device_model, t.user_id, t.status 
                          FROM tickets t 
                          WHERE t.status IN ('В ремонте', 'В работе', 'Оценено') 
                          AND t.report_completed = 0 
                          ORDER BY t.created_at DESC"""
            else:
                query = """SELECT t.ticket_id, t.device_model, t.user_id, t.status 
                          FROM tickets t 
                          WHERE t.status IN ('В ремонте', 'В работе', 'Оценено') 
                          ORDER BY t.created_at DESC"""

            cursor = await db.execute(query)
            clients = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}", exc_info=True)
        await callback.message.answer(f"Произошла ошибка при загрузке заявок: {str(e)}")
        return

    builder = InlineKeyboardBuilder()

    if clients:
        for i, client in enumerate(clients, 1):
            ticket_id = client[0]
            device = client[1] or 'Не указано'
            user_id = client[2]
            username, _ = await get_user_info(user_id)
            builder.button(
                text=f"{i}. {username} - {ticket_id} - {device}",
                callback_data=f"report_select_{ticket_id}"
            )
    else:
        builder.button(text="Нет активных заявок на ремонт", callback_data="noop")

    builder.button(text="🔙 Назад", callback_data="admin_reports_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(
        f"📊 <b>Активные заявки на ремонт</b> ({len(clients)})\n\nВыберите заявку:",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data == "admin_reports_completed", StateFilter(AdminStates.reports_menu))
async def admin_reports_completed_list(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка выполненных отчетов
    await callback.answer()
    await state.set_state(AdminStates.reports_completed)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("PRAGMA table_info(tickets)")
            columns = await cursor.fetchall()
            column_names = [col[1] for col in columns]

            if 'report_completed' in column_names:
                query = """SELECT t.ticket_id, t.device_model, t.user_id, t.cost, t.deadline 
                          FROM tickets t 
                          WHERE t.report_completed = 1 
                          ORDER BY t.created_at DESC"""
            else:
                query = """SELECT t.ticket_id, t.device_model, t.user_id, t.cost, t.deadline 
                          FROM tickets t 
                          WHERE t.status = 'Завершен' 
                          ORDER BY t.created_at DESC"""

            cursor = await db.execute(query)
            completed = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}", exc_info=True)
        await callback.message.answer(f"Произошла ошибка при загрузке отчетов: {str(e)}")
        return

    builder = InlineKeyboardBuilder()

    if completed:
        for i, rep in enumerate(completed, 1):
            ticket_id = rep[0]
            device = rep[1] or 'Не указано'
            user_id = rep[2]
            username, _ = await get_user_info(user_id)
            cost_text = f"{rep[3]:,.0f} руб." if rep[3] else "Н/Д"
            builder.button(
                text=f"{i}. {username} - {device} - {cost_text}",
                callback_data=f"view_report_{ticket_id}"
            )
    else:
        builder.button(text="Нет выполненных отчетов", callback_data="noop")

    builder.button(text="🔙 Назад", callback_data="admin_reports_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(
        f"✅ <b>Выполненные отчеты</b> ({len(completed)})\n\nВыберите отчет:",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data.startswith("report_select_"), StateFilter(AdminStates.reports_active))
async def report_constructor_start(callback: types.CallbackQuery, state: FSMContext):
    # Запуск конструктора отчета для выбранной заявки
    await callback.answer()
    ticket_id = callback.data.split("report_select_")[1]
    await state.update_data(report_ticket=ticket_id)
    await state.set_state(AdminStates.report_work)

    keyboard = create_back_keyboard("admin_reports_active")
    await callback.message.edit_text("📝 <b>Конструктор отчета</b>\n\nОтправьте информацию о выполненных работах:",
                                     reply_markup=keyboard)


@dp.message(StateFilter(AdminStates.report_work))
async def process_report_work(message: types.Message, state: FSMContext):
    # Обработка ввода выполненных работ
    await state.update_data(report_work=message.text)
    await state.set_state(AdminStates.report_deadline)
    keyboard = create_back_keyboard("admin_reports_active")
    await message.answer("📅 Срок окончания работ (ДД.ММ.ГГГГ):", reply_markup=keyboard)


@dp.message(StateFilter(AdminStates.report_deadline))
async def process_report_deadline(message: types.Message, state: FSMContext):
    # Обработка ввода срока выполнения
    await state.update_data(report_deadline=message.text)
    await state.set_state(AdminStates.report_price)
    keyboard = create_back_keyboard("admin_reports_active")
    await message.answer("💰 Стоимость ремонта (только цифры):", reply_markup=keyboard)


@dp.message(StateFilter(AdminStates.report_price))
async def process_report_price(message: types.Message, state: FSMContext):
    # Обработка ввода стоимости ремонта
    try:
        price = float(message.text.replace(',', '.'))
        await state.update_data(report_price=price)
        await state.set_state(AdminStates.report_status)

        builder = InlineKeyboardBuilder()
        builder.button(text="✅ В работе", callback_data="status_work")
        builder.button(text="✅ Завершен", callback_data="status_done")
        builder.button(text="🔙 Назад", callback_data="admin_reports_active")
        builder.button(text="🏠 В главное меню", callback_data="main_menu")
        builder.adjust(1, 2)

        await message.answer("📊 Выберите статус заявки:", reply_markup=builder.as_markup())
    except ValueError:
        await message.answer("❌ Введите корректную сумму (только цифры)")


@dp.callback_query(lambda c: c.data.startswith("status_"), StateFilter(AdminStates.report_status))
async def process_report_status(callback: types.CallbackQuery, state: FSMContext):
    # Обработка выбора статуса и генерация PDF-отчета
    await callback.answer()
    status = "В работе" if callback.data == "status_work" else "Завершен"
    data = await state.get_data()
    ticket_id = data.get('report_ticket')

    if not ticket_id:
        await callback.message.edit_text("❌ Ошибка: не выбрана заявка.")
        return

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT device_model, user_id FROM tickets WHERE ticket_id = ?", (ticket_id,))
            result = await cursor.fetchone()

            if not result:
                await callback.message.edit_text("❌ Заявка не найдена.")
                return

            device_model, user_id = result

            ticket_data = {
                'ticket_id': ticket_id,
                'created_at': get_current_time().strftime('%d.%m.%Y'),
                'device_model': device_model,
                'status': status,
                'deadline': data['report_deadline'],
                'work_done': data['report_work'],
                'cost': data['report_price']
            }

            pdf_bytes = await generate_pdf_report(ticket_data)

            pdf_filename = f"{REPORTS_DIR}/Otchet_{ticket_id}.pdf"
            with open(pdf_filename, 'wb') as f:
                f.write(pdf_bytes)

            report_completed = 1 if status == "Завершен" else 0
            await db.execute(
                "UPDATE tickets SET work_done = ?, deadline = ?, cost = ?, status = ?, report_completed = ?, report_pdf_path = ? WHERE ticket_id = ?",
                (data['report_work'], data['report_deadline'], data['report_price'], status, report_completed,
                 pdf_filename, ticket_id)
            )
            await db.commit()

            await bot.send_document(
                user_id,
                document=BufferedInputFile(pdf_bytes, filename=f"Otchet_{ticket_id}.pdf"),
                caption=f"📄 Отчет по заявке {ticket_id} сформирован"
            )

            await callback.message.answer("✅ Отчет отправлен клиенту!")
    except Exception as e:
        logger.error(f"Ошибка при формировании отчета: {e}", exc_info=True)
        await callback.message.edit_text(f"❌ Ошибка при формировании отчета: {str(e)}")
        return

    await state.set_state(AdminStates.main_menu)
    keyboard = create_main_menu_keyboard(True)

    await callback.message.edit_text(
        f"✅ <b>Отчет по заявке {ticket_id} сформирован!</b>\n\n"
        f"📝 Работы: {data['report_work']}\n"
        f"📅 Срок: {data['report_deadline']}\n"
        f"💰 Стоимость: {data['report_price']:,.2f} руб.\n"
        f"📊 Статус: {status}",
        reply_markup=keyboard
    )


@dp.callback_query(lambda c: c.data.startswith("view_report_"), StateFilter(AdminStates.reports_completed))
async def view_completed_report(callback: types.CallbackQuery, state: FSMContext):
    # Просмотр ранее сформированного отчета
    await callback.answer("Загружаю отчет...")
    ticket_id = callback.data.split("view_report_")[1]

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT report_pdf_path, work_done, deadline, cost, status FROM tickets WHERE ticket_id = ?",
                (ticket_id,)
            )
            result = await cursor.fetchone()

            if result and result[0] and os.path.exists(result[0]):
                with open(result[0], 'rb') as f:
                    pdf_bytes = f.read()

                await bot.send_document(
                    callback.from_user.id,
                    document=BufferedInputFile(pdf_bytes, filename=f"Otchet_{ticket_id}.pdf"),
                    caption=f"📄 Отчет по заявке {ticket_id}\n📝 Работы: {result[1]}\n📅 Срок: {result[2]}\n💰 Стоимость: {result[3]:,.2f} руб.\n📊 Статус: {result[4]}"
                )
            else:
                await callback.message.answer("❌ PDF файл отчета не найден.")
    except Exception as e:
        logger.error(f"Ошибка при загрузке отчета: {e}", exc_info=True)
        await callback.message.answer(f"❌ Ошибка при загрузке отчета: {str(e)}")


# ========== ОБРАБОТЧИКИ ОЦЕНКИ ДЛЯ АДМИНИСТРАТОРА ==========

@dp.callback_query(lambda c: c.data == "admin_estimate_menu", StateFilter(AdminStates.main_menu))
async def admin_estimate_menu(callback: types.CallbackQuery, state: FSMContext):
    # Отображение меню оценки устройств
    await callback.answer()
    await state.set_state(AdminStates.estimate_menu)

    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Активные заявки на оценку", callback_data="estimate_active_list")
    builder.button(text="✅ Завершенные оценки", callback_data="estimate_completed_list")
    builder.button(text="🔙 Назад", callback_data="main_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1, 1, 2)

    await callback.message.edit_text("🔍 <b>Оценка устройств</b>\n\nВыберите раздел:", reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data == "estimate_active_list", StateFilter(AdminStates.estimate_menu))
async def admin_estimate_active_list(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка активных заявок на оценку
    await callback.answer()
    await state.set_state(AdminStates.estimate_active)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            query = """SELECT t.ticket_id, t.device_model, t.user_id 
                      FROM tickets t 
                      WHERE t.status = 'На оценке' 
                      ORDER BY t.created_at DESC"""

            cursor = await db.execute(query)
            requests = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}", exc_info=True)
        await callback.message.answer(f"Произошла ошибка при загрузке заявок: {str(e)}")
        return

    builder = InlineKeyboardBuilder()

    if requests:
        for i, req in enumerate(requests, 1):
            ticket_id = req[0]
            device = req[1] or 'Не указано'
            user_id = req[2]
            username, _ = await get_user_info(user_id)
            builder.button(
                text=f"{i}. {username} - {ticket_id} - {device}",
                callback_data=f"estimate_view_{ticket_id}"
            )
    else:
        builder.button(text="Нет активных заявок", callback_data="noop")

    builder.button(text="🔙 Назад", callback_data="admin_estimate_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(
        f"🔍 <b>Активные заявки на оценку</b> ({len(requests)})\n\nВыберите заявку:",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data == "estimate_completed_list", StateFilter(AdminStates.estimate_menu))
async def admin_estimate_completed_list(callback: types.CallbackQuery, state: FSMContext):
    # Отображение списка завершенных оценок
    await callback.answer()
    await state.set_state(AdminStates.estimate_completed)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            query = """SELECT t.ticket_id, t.device_model, t.user_id, t.cost 
                      FROM tickets t 
                      WHERE t.estimate_completed = 1 
                      ORDER BY t.created_at DESC"""

            cursor = await db.execute(query)
            completed = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}", exc_info=True)
        await callback.message.answer(f"Произошла ошибка при загрузке завершенных оценок: {str(e)}")
        return

    builder = InlineKeyboardBuilder()

    if completed:
        for i, est in enumerate(completed, 1):
            ticket_id = est[0]
            device = est[1] or 'Не указано'
            user_id = est[2]
            username, _ = await get_user_info(user_id)
            cost_text = f"{est[3]:,.0f} руб." if est[3] else "Н/Д"
            builder.button(
                text=f"{i}. {username} - {device} - {cost_text}",
                callback_data=f"estimate_view_{ticket_id}"
            )
    else:
        builder.button(text="Нет завершенных оценок", callback_data="noop")

    builder.button(text="🔙 Назад", callback_data="admin_estimate_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(
        f"✅ <b>Завершенные оценки</b> ({len(completed)})\n\nВыберите заявку:",
        reply_markup=builder.as_markup()
    )


@dp.callback_query(lambda c: c.data.startswith("estimate_view_"), StateFilter(AdminStates.estimate_active))
@dp.callback_query(lambda c: c.data.startswith("estimate_view_"), StateFilter(AdminStates.estimate_completed))
async def estimate_view_handler(callback: types.CallbackQuery, state: FSMContext):
    # Просмотр детальной информации заявки на оценку
    await callback.answer()
    ticket_id = callback.data.split("estimate_view_")[1]
    await state.update_data(estimate_ticket=ticket_id)
    await state.set_state(AdminStates.estimate_view)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,))
            ticket = await cursor.fetchone()

            cursor = await db.execute("SELECT COUNT(*) FROM media_files WHERE ticket_id = ?", (ticket_id,))
            has_media = (await cursor.fetchone())[0] > 0
    except Exception as e:
        logger.error(f"Ошибка базы данных: {e}", exc_info=True)
        await callback.message.answer(f"Произошла ошибка при загрузке заявки: {str(e)}")
        return

    if not ticket:
        await callback.message.edit_text("❌ Заявка не найдена")
        return

    user_id = ticket[1]
    username, _ = await get_user_info(user_id)

    builder = InlineKeyboardBuilder()

    if has_media:
        builder.button(text="📸 Просмотреть фотографии", callback_data=f"photos_{ticket_id}")

    if ticket[3] == 'На оценке':
        builder.button(text="📞 Связаться с клиентом", callback_data=f"contact_{ticket_id}")
        builder.button(text="💰 Оценить устройство", callback_data=f"price_{ticket_id}")
        builder.button(text="🔧 Перевести в ремонт", callback_data=f"to_repair_{ticket_id}")

    builder.button(text="🔙 Назад", callback_data="admin_estimate_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1)

    cost_text = f"{ticket[7]:,.2f} руб." if ticket[7] else "Не оценено"

    ticket_text = (
        f"📋 <b>Заявка #{ticket[0]}</b>\n\n"
        f"👤 Клиент: @{username}\n"
        f"📱 Модель: {ticket[2]}\n"
        f"📅 Дата: {ticket[4]}\n"
        f"📊 Статус: {ticket[3]}\n"
        f"💰 Оценка: {cost_text}\n"
        f"🔍 Проблемы: {ticket[6] if len(ticket) > 6 and ticket[6] else 'Не описаны'}"
    )

    await callback.message.edit_text(ticket_text, reply_markup=builder.as_markup())


@dp.callback_query(lambda c: c.data.startswith("photos_"), StateFilter(AdminStates.estimate_view))
async def show_estimate_photos(callback: types.CallbackQuery, state: FSMContext):
    # Отображение фотографий, прикрепленных к заявке
    await callback.answer("Загружаю фотографии...")
    ticket_id = callback.data.split("photos_")[1]

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT file_id, file_type FROM media_files WHERE ticket_id = ?", (ticket_id,))
            media_files = await cursor.fetchall()
    except Exception as e:
        logger.error(f"Ошибка загрузки фотографий: {e}")
        return

    if media_files:
        await callback.message.answer(f"📸 <b>Фотографии к заявке {ticket_id}:</b>")
        for file_id, file_type in media_files:
            try:
                if file_type in ['photo', 'screenshot']:
                    await bot.send_photo(callback.from_user.id, file_id)
                else:
                    await bot.send_document(callback.from_user.id, file_id)
                await asyncio.sleep(0.5)
            except Exception as e:
                logger.error(f"Ошибка отправки медиафайла: {e}")


@dp.callback_query(lambda c: c.data.startswith("price_"), StateFilter(AdminStates.estimate_view))
async def estimate_price_start(callback: types.CallbackQuery, state: FSMContext):
    # Начало процесса установки стоимости ремонта
    await callback.answer()
    ticket_id = callback.data.split("price_")[1]
    await state.update_data(price_ticket=ticket_id)
    await state.set_state(AdminStates.estimate_price)

    keyboard = create_back_keyboard("admin_estimate_menu")
    await callback.message.edit_text(
        "💰 <b>Оценка устройства</b>\n\nВведите сумму оценки (только цифры):\n\n<i>Например: 15000</i>",
        reply_markup=keyboard)


@dp.message(StateFilter(AdminStates.estimate_price))
async def process_estimate_price(message: types.Message, state: FSMContext):
    # Обработка ввода стоимости и сохранение оценки
    try:
        price = float(message.text.replace(',', '.').strip())

        if price <= 0:
            await message.answer("❌ Сумма должна быть больше нуля.")
            return

        data = await state.get_data()
        ticket_id = data.get('price_ticket')

        if not ticket_id:
            await message.answer("❌ Ошибка: не выбрана заявка.")
            await state.set_state(AdminStates.main_menu)
            return

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE tickets SET cost = ?, status = 'Оценено', estimate_completed = 1 WHERE ticket_id = ?",
                (price, ticket_id)
            )

            cursor = await db.execute("SELECT user_id FROM tickets WHERE ticket_id = ?", (ticket_id,))
            result = await cursor.fetchone()
            await db.commit()

            if result:
                user_id = result[0]
                try:
                    await bot.send_message(user_id,
                                           f"💰 <b>Оценка стоимости ремонта</b>\n\n📋 Заявка: <code>{ticket_id}</code>\n💵 Примерная стоимость: <b>{price:,.2f} руб.</b>\n\nДля согласования свяжитесь с поддержкой.")
                except:
                    pass

        await state.set_state(AdminStates.main_menu)
        keyboard = create_main_menu_keyboard(True)

        await message.answer(
            f"✅ Оценка <b>{price:,.2f} руб.</b> установлена для заявки <code>{ticket_id}</code>\nЗаявка перемещена в завершенные оценки.",
            reply_markup=keyboard
        )

    except ValueError:
        await message.answer("❌ <b>Ошибка!</b> Введите корректную сумму (только цифры).\nНапример: <code>15000</code>")


@dp.callback_query(lambda c: c.data.startswith("to_repair_"), StateFilter(AdminStates.estimate_view))
async def estimate_to_repair(callback: types.CallbackQuery, state: FSMContext):
    # Перевод заявки в статус 'В ремонте'
    await callback.answer()
    ticket_id = callback.data.split("to_repair_")[1]

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE tickets SET status = 'В ремонте' WHERE ticket_id = ?", (ticket_id,))
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка перевода в ремонт: {e}")
        return

    await state.set_state(AdminStates.main_menu)
    keyboard = create_main_menu_keyboard(True)

    await callback.message.edit_text(
        f"✅ Заявка <code>{ticket_id}</code> переведена в ремонт.\nТеперь она доступна в разделе «Отчеты о ремонте».",
        reply_markup=keyboard
    )


@dp.callback_query(lambda c: c.data.startswith("contact_"), StateFilter(AdminStates.estimate_view))
async def estimate_contact_client(callback: types.CallbackQuery, state: FSMContext):
    # Активация чата для связи с клиентом
    await callback.answer()
    ticket_id = callback.data.split("contact_")[1]

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE tickets SET chat_active = 1 WHERE ticket_id = ?", (ticket_id,))
            await db.commit()
    except Exception as e:
        logger.error(f"Ошибка: {e}")
        return

    await state.set_state(AdminStates.chat_active)
    await state.update_data(admin_chat_ticket=ticket_id)

    builder = InlineKeyboardBuilder()
    builder.button(text="✍️ Написать сообщение", callback_data=f"admin_write_{ticket_id}")
    builder.button(text="🔙 Назад", callback_data="admin_estimate_menu")
    builder.button(text="🏠 В главное меню", callback_data="main_menu")
    builder.adjust(1, 2)

    await callback.message.edit_text(
        f"📞 <b>Связь с клиентом по заявке {ticket_id}</b>\n\nЧат активирован. Вы можете написать сообщение клиенту.",
        reply_markup=builder.as_markup()
    )


# ========== НАВИГАЦИЯ ==========

@dp.callback_query(lambda c: c.data == "main_menu")
async def back_to_main_menu(callback: types.CallbackQuery, state: FSMContext):
    # Универсальный возврат в главное меню
    await callback.answer()
    await state.clear()

    if await is_admin(callback.from_user.id):
        await state.set_state(AdminStates.main_menu)
        keyboard = create_main_menu_keyboard(True)
        await callback.message.edit_text(
            "👨‍💼 Главное меню администратора\n\nВыберите действие:",
            reply_markup=keyboard
        )
    else:
        await state.set_state(ClientStates.main_menu)
        keyboard = create_main_menu_keyboard(False)
        await callback.message.edit_text(
            "👋 Добро пожаловать в сервисный центр!\n\nВыберите действие:",
            reply_markup=keyboard
        )


# Навигация клиента по оценке
@dp.callback_query(lambda c: c.data == "get_estimate", StateFilter(ClientStates.get_estimate_screenshot))
@dp.callback_query(lambda c: c.data == "get_estimate", StateFilter(ClientStates.get_estimate_photos))
@dp.callback_query(lambda c: c.data == "get_estimate", StateFilter(ClientStates.get_estimate_problem))
async def nav_back_to_get_estimate(callback: types.CallbackQuery, state: FSMContext):
    # Возврат к началу процесса оценки
    await get_estimate_start(callback, state)


# Навигация клиента по поддержке
@dp.callback_query(lambda c: c.data == "support_chat", StateFilter(ClientStates.support_chat_view))
@dp.callback_query(lambda c: c.data == "support_chat", StateFilter(ClientStates.support_chat_message))
@dp.callback_query(lambda c: c.data == "support_chat", StateFilter(ClientStates.support_chat_file))
async def nav_back_to_support_list(callback: types.CallbackQuery, state: FSMContext):
    # Возврат к списку обращений поддержки
    await support_chat_start(callback, state)


# Навигация администратора по чатам
@dp.callback_query(lambda c: c.data == "admin_chats", StateFilter(AdminStates.chat_active))
@dp.callback_query(lambda c: c.data == "admin_chats", StateFilter(AdminStates.chat_message))
@dp.callback_query(lambda c: c.data == "admin_chats", StateFilter(AdminStates.chat_file))
async def nav_back_to_admin_chats(callback: types.CallbackQuery, state: FSMContext):
    # Возврат к списку активных чатов
    await admin_chats_list(callback, state)


# Навигация администратора по отчетам
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.reports_active))
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.reports_completed))
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.report_work))
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.report_deadline))
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.report_price))
@dp.callback_query(lambda c: c.data == "admin_reports_menu", StateFilter(AdminStates.report_status))
async def nav_back_to_reports_menu(callback: types.CallbackQuery, state: FSMContext):
    # Возврат в меню отчетов
    await admin_reports_menu(callback, state)


@dp.callback_query(lambda c: c.data == "admin_reports_active", StateFilter(AdminStates.report_work))
@dp.callback_query(lambda c: c.data == "admin_reports_active", StateFilter(AdminStates.report_deadline))
@dp.callback_query(lambda c: c.data == "admin_reports_active", StateFilter(AdminStates.report_price))
@dp.callback_query(lambda c: c.data == "admin_reports_active", StateFilter(AdminStates.report_status))
async def nav_back_to_reports_active(callback: types.CallbackQuery, state: FSMContext):
    # Возврат к списку активных заявок для отчетов
    await admin_reports_active_list(callback, state)


# Навигация администратора по оценке
@dp.callback_query(lambda c: c.data == "admin_estimate_menu", StateFilter(AdminStates.estimate_active))
@dp.callback_query(lambda c: c.data == "admin_estimate_menu", StateFilter(AdminStates.estimate_completed))
@dp.callback_query(lambda c: c.data == "admin_estimate_menu", StateFilter(AdminStates.estimate_view))
@dp.callback_query(lambda c: c.data == "admin_estimate_menu", StateFilter(AdminStates.estimate_price))
async def nav_back_to_estimate_menu(callback: types.CallbackQuery, state: FSMContext):
    # Возврат в меню оценки устройств
    await admin_estimate_menu(callback, state)


# Обработчик пустых действий
@dp.callback_query(lambda c: c.data == "noop")
async def noop_handler(callback: types.CallbackQuery):
    # Заглушка для неактивных кнопок
    await callback.answer("Нет доступных действий", show_alert=True)


# Обработчик ошибок
@dp.errors()
async def error_handler(event: types.ErrorEvent):
    # Глобальный обработчик ошибок
    logger.error(f"Обновление {event.update} вызвало ошибку: {event.exception}", exc_info=True)
    return True


# Главная функция
async def main():
    # Точка входа в приложение
    await init_db()
    logger.info("Бот запущен...")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")
    except Exception as e:
        logger.error(f"Бот упал с ошибкой: {e}")
```