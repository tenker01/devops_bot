#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import re
import logging
import subprocess
import os
from pathlib import Path
import sys

import psycopg2
from psycopg2 import sql, OperationalError
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ConversationHandler,
    ContextTypes,
)

log_dir = Path(__file__).parent / "logs"
log_dir.mkdir(exist_ok=True)

log_file = log_dir / "bot.log"
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(log_file, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

load_dotenv()

TOKEN = os.getenv('TOKEN', '8795991480:AAHpZNNoXQxAzDO5UMwAT3GAMVtA4Uetapc')

DB_HOST = os.getenv('DB_HOST', 'db_master')
DB_PORT = int(os.getenv('DB_PORT', 5432))
DB_USER = os.getenv('DB_USER', 'app_user')
DB_PASSWORD = os.getenv('DB_PASSWORD', 'app_pass')
DB_DATABASE = os.getenv('DB_DATABASE', 'testdb')

DB_REPL_HOST = os.getenv('DB_REPL_HOST', 'db_slave')
DB_REPL_PORT = int(os.getenv('DB_REPL_PORT', 5432))
DB_REPL_USER = os.getenv('DB_REPL_USER', 'app_user')
DB_REPL_PASSWORD = os.getenv('DB_REPL_PASSWORD', 'app_pass')
DB_REPL_DATABASE = os.getenv('DB_REPL_DATABASE', 'testdb')

if not TOKEN:
    logger.error("TOKEN не найден в .env файле!")
    exit(1)

logger.info("Бот успешно инициализирован")

WAITING_FOR_EMAIL_TEXT = 1
WAITING_FOR_PHONE_TEXT = 2
WAITING_FOR_PASSWORD = 3
WAITING_FOR_SAVE_EMAIL = 5
WAITING_FOR_SAVE_PHONE = 6

def get_master_connection():
    try:
        conn = psycopg2.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_DATABASE,
            connect_timeout=10
        )
        return conn
    except OperationalError as e:
        logger.error(f"Ошибка подключения к Master: {e}")
        return None

def get_slave_connection():
    try:
        conn = psycopg2.connect(
            host=DB_REPL_HOST,
            port=DB_REPL_PORT,
            user=DB_REPL_USER,
            password=DB_REPL_PASSWORD,
            database=DB_REPL_DATABASE,
            connect_timeout=10
        )
        return conn
    except OperationalError as e:
        logger.error(f"Ошибка подключения к Slave: {e}")
        logger.info("Используем Master для чтения")
        return get_master_connection()

def init_tables_sync():
    conn = get_master_connection()
    if not conn:
        logger.error("Не удалось создать таблицы")
        return False
    
    try:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                name VARCHAR(100),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS found_emails (
                id SERIAL PRIMARY KEY,
                email VARCHAR(255) NOT NULL,
                source_text TEXT,
                found_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS found_phones (
                id SERIAL PRIMARY KEY,
                phone VARCHAR(50) NOT NULL,
                source_text TEXT,
                found_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        cursor.close()
        conn.close()
        logger.info("Таблицы созданы/проверены")
        return True
    except Exception as e:
        logger.error(f"Ошибка создания таблиц: {e}")
        return False

def run_local_command(command: str) -> str:
    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=10
        )
        output = result.stdout.strip()
        error = result.stderr.strip()
        if error and not output:
            return f"⚠️ Ошибка: {error[:200]}"
        return output if output else "✅ Команда выполнена"
    except subprocess.TimeoutExpired:
        return "❌ Таймаут"
    except Exception as e:
        return f"❌ Ошибка: {str(e)}"

def find_emails(text: str) -> list:
    pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
    return re.findall(pattern, text)

def find_phone_numbers(text: str) -> list:
    patterns = [
        r'\+7\s*\(?\d{3}\)?\s*\d{3}[-\s]?\d{2}[-\s]?\d{2}',
        r'8\s*\(?\d{3}\)?\s*\d{3}[-\s]?\d{2}[-\s]?\d{2}',
    ]
    phones = []
    for pattern in patterns:
        phones.extend(re.findall(pattern, text))
    return list(dict.fromkeys(phones))

def verify_password(password: str) -> bool:
    pattern = r'^(?=.*[A-Z])(?=.*[a-z])(?=.*\d)(?=.*[!@#$%^&*()]).{8,}$'
    return bool(re.match(pattern, password))

async def save_email_to_db(email: str, source_text: str) -> bool:
    conn = get_master_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO found_emails (email, source_text) VALUES (%s, %s)", (email, source_text[:500]))
        conn.commit()
        cursor.close()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"Ошибка сохранения email: {e}")
        return False

async def save_phone_to_db(phone: str, source_text: str) -> bool:
    conn = get_master_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO found_phones (phone, source_text) VALUES (%s, %s)", (phone, source_text[:500]))
        conn.commit()
        cursor.close()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"Ошибка сохранения телефона: {e}")
        return False

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(
        f"👋 Привет, {user.first_name}!\n\n"
        "📋 Доступные команды:\n"
        "/add_user <имя> - добавить пользователя\n"
        "/list_users - список пользователей\n"
        "/del_user <id> - удалить пользователя\n"
        "/find_email - найти email в тексте\n"
        "/find_phone_number - найти номера телефонов\n"
        "/get_emails - показать сохранённые email\n"
        "/get_phone_numbers - показать сохранённые телефоны\n"
        "/verify_password - проверить сложность пароля\n"
        "/get_release - релиз ОС\n"
        "/get_uptime - время работы\n"
        "/get_df - диски\n"
        "/get_free - память\n"
        "/get_ps - процессы"
    )

async def add_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("❌ Использование: /add_user <имя>")
        return
    name = ' '.join(context.args)
    conn = get_master_connection()
    if not conn:
        await update.message.reply_text("❌ Нет подключения к Master БД")
        return
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO users (name) VALUES (%s)", (name,))
        conn.commit()
        cursor.execute("SELECT LASTVAL()")
        new_id = cursor.fetchone()[0]
        cursor.close()
        conn.close()
        await update.message.reply_text(f"✅ Пользователь '{name}' добавлен (id: {new_id})")
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка БД: {e}")

async def list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = get_slave_connection()
    if not conn:
        await update.message.reply_text("❌ Нет подключения к БД")
        return
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, created_at FROM users ORDER BY id")
        users = cursor.fetchall()
        cursor.close()
        conn.close()
        if not users:
            await update.message.reply_text("📋 Нет пользователей")
            return
        response = "📋 Пользователи:\n"
        for user in users:
            response += f"• {user[0]}: {user[1]} ({user[2]})\n"
        await update.message.reply_text(response)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка БД: {e}")

async def del_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("❌ Использование: /del_user <id>")
        return
    try:
        user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID должен быть числом")
        return
    conn = get_master_connection()
    if not conn:
        await update.message.reply_text("❌ Нет подключения к Master БД")
        return
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        deleted = cursor.rowcount
        cursor.close()
        conn.close()
        if deleted:
            await update.message.reply_text(f"✅ Пользователь {user_id} удалён")
        else:
            await update.message.reply_text(f"❌ Пользователь {user_id} не найден")
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка БД: {e}")

async def get_emails(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = get_slave_connection()
    if not conn:
        await update.message.reply_text("❌ Нет подключения к БД")
        return
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT email, found_at FROM found_emails ORDER BY id DESC LIMIT 20")
        emails = cursor.fetchall()
        cursor.close()
        conn.close()
        if not emails:
            await update.message.reply_text("📋 Нет email")
            return
        response = "📧 Email:\n"
        for email in emails:
            response += f"• {email[0]} ({email[1]})\n"
        await update.message.reply_text(response)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка БД: {e}")

async def get_phone_numbers_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = get_slave_connection()
    if not conn:
        await update.message.reply_text("❌ Нет подключения к БД")
        return
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT phone, found_at FROM found_phones ORDER BY id DESC LIMIT 20")
        phones = cursor.fetchall()
        cursor.close()
        conn.close()
        if not phones:
            await update.message.reply_text("📋 Нет телефонов")
            return
        response = "📞 Телефоны:\n"
        for phone in phones:
            response += f"• {phone[0]} ({phone[1]})\n"
        await update.message.reply_text(response)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка БД: {e}")

async def find_email_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📧 Отправьте текст для поиска email:")
    return WAITING_FOR_EMAIL_TEXT

async def find_email_process(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    emails = find_emails(text)
    if not emails:
        await update.message.reply_text("❌ Email не найдены")
        return ConversationHandler.END
    context.user_data['found_emails'] = emails
    context.user_data['source_text'] = text
    response = "📧 Найдены email:\n" + "\n".join(f"• {e}" for e in emails)
    response += "\n\nСохранить? (да/нет)"
    await update.message.reply_text(response)
    return WAITING_FOR_SAVE_EMAIL

async def save_email_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text.lower() in ['да', 'yes']:
        saved = 0
        for email in context.user_data['found_emails']:
            if await save_email_to_db(email, context.user_data['source_text']):
                saved += 1
        await update.message.reply_text(f"✅ Сохранено {saved} email")
    else:
        await update.message.reply_text("❌ Отменено")
    return ConversationHandler.END

async def find_phone_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📞 Отправьте текст для поиска телефонов:")
    return WAITING_FOR_PHONE_TEXT

async def find_phone_process(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    phones = find_phone_numbers(text)
    if not phones:
        await update.message.reply_text("❌ Телефоны не найдены")
        return ConversationHandler.END
    context.user_data['found_phones'] = phones
    context.user_data['source_text'] = text
    response = "📞 Найдены телефоны:\n" + "\n".join(f"• {p}" for p in phones)
    response += "\n\nСохранить? (да/нет)"
    await update.message.reply_text(response)
    return WAITING_FOR_SAVE_PHONE

async def save_phone_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text.lower() in ['да', 'yes']:
        saved = 0
        for phone in context.user_data['found_phones']:
            if await save_phone_to_db(phone, context.user_data['source_text']):
                saved += 1
        await update.message.reply_text(f"✅ Сохранено {saved} телефонов")
    else:
        await update.message.reply_text("❌ Отменено")
    return ConversationHandler.END

async def verify_password_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔐 Отправьте пароль для проверки:")
    return WAITING_FOR_PASSWORD

async def verify_password_process(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if verify_password(update.message.text):
        await update.message.reply_text("✅ Сложный пароль")
    else:
        await update.message.reply_text("❌ Простой пароль")
    return ConversationHandler.END

async def get_release(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(run_local_command("cat /etc/os-release | grep PRETTY_NAME | cut -d'=' -f2"))

async def get_uptime(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(run_local_command("uptime"))

async def get_df(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(run_local_command("df -h"))

async def get_free(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(run_local_command("free -h"))

async def get_ps(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(run_local_command("ps aux | head -20"))

async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Ошибка: {context.error}")
    if update and update.effective_message:
        await update.effective_message.reply_text("⚠️ Ошибка")

def main():
    init_tables_sync()
    application = Application.builder().token(TOKEN).build()
    
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("add_user", add_user))
    application.add_handler(CommandHandler("adduser", add_user))
    application.add_handler(CommandHandler("list_users", list_users))
    application.add_handler(CommandHandler("listusers", list_users))
    application.add_handler(CommandHandler("del_user", del_user))
    application.add_handler(CommandHandler("deluser", del_user))
    application.add_handler(CommandHandler("get_emails", get_emails))
    application.add_handler(CommandHandler("getemails", get_emails))
    application.add_handler(CommandHandler("get_phone_numbers", get_phone_numbers_db))
    application.add_handler(CommandHandler("getphonenumbers", get_phone_numbers_db))
    application.add_handler(CommandHandler("get_release", get_release))
    application.add_handler(CommandHandler("getrelease", get_release))
    application.add_handler(CommandHandler("get_uptime", get_uptime))
    application.add_handler(CommandHandler("getuptime", get_uptime))
    application.add_handler(CommandHandler("get_df", get_df))
    application.add_handler(CommandHandler("getdf", get_df))
    application.add_handler(CommandHandler("get_free", get_free))
    application.add_handler(CommandHandler("getfree", get_free))
    application.add_handler(CommandHandler("get_ps", get_ps))
    application.add_handler(CommandHandler("getps", get_ps))
    
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("find_email", find_email_start), CommandHandler("findemail", find_email_start)],
        states={
            WAITING_FOR_EMAIL_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, find_email_process)],
            WAITING_FOR_SAVE_EMAIL: [MessageHandler(filters.TEXT & ~filters.COMMAND, save_email_confirmation)]
        },
        fallbacks=[]
    ))
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("find_phone_number", find_phone_start), CommandHandler("findphonenumber", find_phone_start)],
        states={
            WAITING_FOR_PHONE_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, find_phone_process)],
            WAITING_FOR_SAVE_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, save_phone_confirmation)]
        },
        fallbacks=[]
    ))
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler("verify_password", verify_password_start), CommandHandler("verifypassword", verify_password_start)],
        states={
            WAITING_FOR_PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, verify_password_process)]
        },
        fallbacks=[]
    ))
    
    application.add_error_handler(error_handler)
    
    print("🤖 Бот запущен")
    application.run_polling()

if __name__ == "__main__":
    main()
EOF
