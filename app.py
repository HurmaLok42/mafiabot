import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

MOSCOW_TZ = ZoneInfo('Europe/Moscow')
DB_PATH = os.getenv('DB_PATH', 'mafia_bot.db')
BOT_TOKEN = os.getenv('BOT_TOKEN', '')
PLUS_TARGET = int(os.getenv('PLUS_TARGET', '10'))


@dataclass
class DayState:
    poll_date: str
    group_chat_id: int
    group_message_id: int | None
    closed: int
    table_announced: int


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(get_conn()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS day_state (
                poll_date TEXT PRIMARY KEY,
                group_chat_id INTEGER NOT NULL,
                group_message_id INTEGER,
                closed INTEGER NOT NULL DEFAULT 0,
                table_announced INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS responses (
                poll_date TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                response TEXT NOT NULL CHECK(response IN ('plus','minus')),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (poll_date, user_id)
            );
            """
        )
        conn.commit()


def now_moscow() -> datetime:
    return datetime.now(MOSCOW_TZ)


def today_moscow_str() -> str:
    return now_moscow().date().isoformat()


def set_setting(key: str, value: str) -> None:
    with closing(get_conn()) as conn:
        conn.execute(
            'INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
            (key, value),
        )
        conn.commit()


def get_setting(key: str) -> str | None:
    with closing(get_conn()) as conn:
        row = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row['value'] if row else None


def upsert_user(user_id: int, username: str | None, full_name: str) -> None:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            '''
            INSERT INTO users(user_id, username, full_name, is_active, started_at, updated_at)
            VALUES(?, ?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name,
                is_active=1,
                updated_at=excluded.updated_at
            ''',
            (user_id, username, full_name, ts, ts),
        )
        conn.commit()


def get_active_users() -> list[sqlite3.Row]:
    with closing(get_conn()) as conn:
        rows = conn.execute(
            'SELECT user_id, username, full_name FROM users WHERE is_active=1 ORDER BY full_name COLLATE NOCASE'
        ).fetchall()
        return list(rows)


def ensure_day_state(poll_date: str, group_chat_id: int) -> DayState:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            '''
            INSERT INTO day_state(poll_date, group_chat_id, group_message_id, closed, table_announced, created_at, updated_at)
            VALUES(?, ?, NULL, 0, 0, ?, ?)
            ON CONFLICT(poll_date) DO NOTHING
            ''',
            (poll_date, group_chat_id, ts, ts),
        )
        row = conn.execute('SELECT * FROM day_state WHERE poll_date=?', (poll_date,)).fetchone()
        if row and row['group_chat_id'] != group_chat_id:
            conn.execute(
                'UPDATE day_state SET group_chat_id=?, updated_at=? WHERE poll_date=?',
                (group_chat_id, ts, poll_date),
            )
            conn.commit()
            row = conn.execute('SELECT * FROM day_state WHERE poll_date=?', (poll_date,)).fetchone()
        else:
            conn.commit()
        return DayState(
            poll_date=row['poll_date'],
            group_chat_id=row['group_chat_id'],
            group_message_id=row['group_message_id'],
            closed=row['closed'],
            table_announced=row['table_announced'],
        )


def get_day_state(poll_date: str) -> DayState | None:
    with closing(get_conn()) as conn:
        row = conn.execute('SELECT * FROM day_state WHERE poll_date=?', (poll_date,)).fetchone()
        if not row:
            return None
        return DayState(
            poll_date=row['poll_date'],
            group_chat_id=row['group_chat_id'],
            group_message_id=row['group_message_id'],
            closed=row['closed'],
            table_announced=row['table_announced'],
        )


def update_day_message_id(poll_date: str, message_id: int) -> None:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            'UPDATE day_state SET group_message_id=?, updated_at=? WHERE poll_date=?',
            (message_id, ts, poll_date),
        )
        conn.commit()


def set_day_closed(poll_date: str, closed: int) -> None:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            'UPDATE day_state SET closed=?, updated_at=? WHERE poll_date=?',
            (closed, ts, poll_date),
        )
        conn.commit()


def set_table_announced(poll_date: str, announced: int) -> None:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            'UPDATE day_state SET table_announced=?, updated_at=? WHERE poll_date=?',
            (announced, ts, poll_date),
        )
        conn.commit()


def save_response(poll_date: str, user_id: int, response: str) -> None:
    ts = now_moscow().isoformat()
    with closing(get_conn()) as conn:
        conn.execute(
            '''
            INSERT INTO responses(poll_date, user_id, response, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(poll_date, user_id) DO UPDATE SET
                response=excluded.response,
                updated_at=excluded.updated_at
            ''',
            (poll_date, user_id, response, ts),
        )
        conn.commit()


def get_plus_users(poll_date: str) -> list[sqlite3.Row]:
    with closing(get_conn()) as conn:
        rows = conn.execute(
            '''
            SELECT u.user_id, u.username, u.full_name
            FROM responses r
            JOIN users u ON u.user_id = r.user_id
            WHERE r.poll_date=? AND r.response='plus'
            ORDER BY u.full_name COLLATE NOCASE
            ''',
            (poll_date,),
        ).fetchall()
        return list(rows)


def build_private_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton('➕', callback_data='vote:plus'), InlineKeyboardButton('➖', callback_data='vote:minus')]]
    )


def display_name(row: sqlite3.Row) -> str:
    if row['username']:
        return f"@{row['username']}"
    return row['full_name']


def build_group_text(poll_date: str) -> str:
    plus_users = get_plus_users(poll_date)
    lines = ['Всем привет! сегодня играем в мафию, на сегодня состав такой:']
    if plus_users:
        for idx, user in enumerate(plus_users, start=1):
            lines.append(f'{idx}. {display_name(user)}')
    else:
        lines.append('Пока никто не записался.')

    state = get_day_state(poll_date)
    if state and state.closed:
        lines.append('')
        lines.append('Сбор игроков закрыт.')

    return '\n'.join(lines)


async def safe_edit_group_message(application: Application, poll_date: str) -> None:
    state = get_day_state(poll_date)
    if not state or not state.group_message_id:
        return
    text = build_group_text(poll_date)
    try:
        await application.bot.edit_message_text(
            chat_id=state.group_chat_id,
            message_id=state.group_message_id,
            text=text,
        )
    except Exception as exc:
        logger.warning('Failed to edit group message: %s', exc)


async def maybe_announce_table(application: Application, poll_date: str) -> None:
    state = get_day_state(poll_date)
    if not state or state.table_announced:
        return
    plus_count = len(get_plus_users(poll_date))
    if plus_count >= PLUS_TARGET:
        await application.bot.send_message(
            chat_id=state.group_chat_id,
            text='Стол Собран! всех сегодня ждём на мафию',
        )
        set_table_announced(poll_date, 1)


async def create_or_refresh_group_post(application: Application, poll_date: str, group_chat_id: int) -> None:
    state = ensure_day_state(poll_date, group_chat_id)
    text = build_group_text(poll_date)
    if state.group_message_id:
        await safe_edit_group_message(application, poll_date)
        return
    msg = await application.bot.send_message(chat_id=group_chat_id, text=text)
    update_day_message_id(poll_date, msg.message_id)


async def send_daily_poll(context: ContextTypes.DEFAULT_TYPE) -> None:
    group_chat_id_str = get_setting('group_chat_id')
    if not group_chat_id_str:
        logger.info('Group chat is not configured yet; daily poll skipped.')
        return

    poll_date = today_moscow_str()
    group_chat_id = int(group_chat_id_str)
    ensure_day_state(poll_date, group_chat_id)

    users = get_active_users()
    text = 'Привет! сегодня собираемся поиграть в мафию, ты с нами?'
    keyboard = build_private_keyboard()

    for user in users:
        try:
            await context.bot.send_message(chat_id=user['user_id'], text=text, reply_markup=keyboard)
            await asyncio.sleep(0.05)
        except Exception as exc:
            logger.warning('Could not message user %s: %s', user['user_id'], exc)

    await create_or_refresh_group_post(context.application, poll_date, group_chat_id)


async def close_daily_poll(context: ContextTypes.DEFAULT_TYPE) -> None:
    poll_date = today_moscow_str()
    state = get_day_state(poll_date)
    if not state:
        logger.info('No day state for %s; close skipped.', poll_date)
        return
    set_day_closed(poll_date, 1)
    await safe_edit_group_message(context.application, poll_date)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    user = update.effective_user
    upsert_user(user.id, user.username, user.full_name)
    await update.message.reply_text(
        'Привет! Ты подписан на ежедневный опрос по мафии.\n'
        'Каждый день в 12:00 по Москве я буду писать тебе в личку и спрашивать, идёшь ли ты сегодня.\n\n'
        'Ответ можно дать кнопками ➕ или ➖.'
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        'Команды:\n'
        '/start — подписаться на личные опросы\n'
        '/help — помощь\n\n'
        'Команды для группы:\n'
        '/setgroup — назначить эту группу основной для публикации списка\n'
        '/posttoday — вручную опубликовать или обновить сегодняшний список'
    )
    if update.message:
        await update.message.reply_text(text)


async def set_group_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return
    chat = update.effective_chat
    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await update.message.reply_text('Эту команду нужно использовать в группе.')
        return

    member = await chat.get_member(update.effective_user.id)
    if member.status not in {'administrator', 'creator'}:
        await update.message.reply_text('Эту команду может использовать только администратор группы.')
        return

    set_setting('group_chat_id', str(chat.id))
    await update.message.reply_text(
        'Готово. Эта группа назначена основной.\n'
        'Теперь бот будет публиковать здесь ежедневный список игроков.'
    )


async def post_today_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return
    group_chat_id_str = get_setting('group_chat_id')
    if not group_chat_id_str:
        await update.message.reply_text('Сначала укажи группу командой /setgroup.')
        return
    if str(update.effective_chat.id) != group_chat_id_str:
        await update.message.reply_text('Эта команда работает только в назначенной группе.')
        return

    await create_or_refresh_group_post(context.application, today_moscow_str(), int(group_chat_id_str))
    await update.message.reply_text('Сегодняшний список опубликован или обновлён.')


async def vote_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not update.effective_user:
        return
    await query.answer()

    state = get_day_state(today_moscow_str())
    if not state:
        await query.edit_message_text('Сегодняшний сбор ещё не открыт. Попробуй позже.')
        return

    if state.closed:
        await query.answer('Сбор игроков уже закрыт.', show_alert=True)
        return

    action = query.data.split(':', maxsplit=1)[1]
    save_response(state.poll_date, update.effective_user.id, action)

    response_text = 'Ты в списке на сегодня ✅' if action == 'plus' else 'Окей, отметил, что сегодня тебя не будет ❌'
    try:
        await query.edit_message_text(response_text)
    except Exception:
        pass

    await safe_edit_group_message(context.application, state.poll_date)
    await maybe_announce_table(context.application, state.poll_date)


async def on_startup(application: Application) -> None:
    logger.info('Bot started')
    jq = application.job_queue
    jq.run_daily(send_daily_poll, time=time(hour=12, minute=0, tzinfo=MOSCOW_TZ), name='daily_poll_send')
    jq.run_daily(close_daily_poll, time=time(hour=20, minute=0, tzinfo=MOSCOW_TZ), name='daily_poll_close')


def build_application() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError('Environment variable BOT_TOKEN is required')

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler('start', start_command))
    application.add_handler(CommandHandler('help', help_command))
    application.add_handler(CommandHandler('setgroup', set_group_command))
    application.add_handler(CommandHandler('posttoday', post_today_command))
    application.add_handler(CallbackQueryHandler(vote_callback, pattern=r'^vote:(plus|minus)$'))
    application.post_init = on_startup
    return application


if __name__ == '__main__':
    init_db()
    app = build_application()
    app.run_polling(allowed_updates=Update.ALL_TYPES)
