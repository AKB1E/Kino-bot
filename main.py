import os
import logging
import psycopg2
from psycopg2.extras import RealDictCursor

from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

from config import BOT_TOKEN, ADMIN_ID, REQUIRED_CHANNELS

# =========================================================
# SOZLAMALAR VA LOGGING
# =========================================================

PORT = int(os.getenv("PORT", "10000"))
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_PATH = "/telegram"

# Render'dagi PostgreSQL URL
DATABASE_URL = os.getenv("DATABASE_URL")

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)

# =========================================================
# HOLATLAR (CONVERSATION STATES)
# =========================================================

ADD_CODE, ADD_NAME, ADD_MEDIA = range(1, 4)
DELETE_CODE = 4

# =========================================================
# POSTGRESQL MA'LUMOTLAR BAZASI
# =========================================================

def get_db_connection():
    if DATABASE_URL:
        conn = psycopg2.connect(DATABASE_URL, sslmode='require', cursor_factory=RealDictCursor)
        return conn
    else:
        import sqlite3
        conn = sqlite3.connect("kino_bot.db")
        conn.row_factory = sqlite3.Row
        return conn

def init_database():
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id BIGINT PRIMARY KEY,
            first_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS movies (
            id SERIAL PRIMARY KEY,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            media_type TEXT NOT NULL,
            file_id TEXT DEFAULT '',
            caption TEXT DEFAULT ''
        );
    """)

    conn.commit()
    conn.close()

def save_user(user):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO users (user_id, first_name, username)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id) DO UPDATE SET first_name = EXCLUDED.first_name, username = EXCLUDED.username;
    """, (user.id, user.first_name or "", user.username or ""))
    conn.commit()
    conn.close()

def get_movies(query_text):
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("SELECT * FROM movies WHERE code = %s OR LOWER(name) LIKE %s", 
                (query_text, f"%{query_text.lower()}%"))
    movies = cur.fetchall()
    conn.close()
    return movies

def save_movies_to_db(code, name, media_list):
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("DELETE FROM movies WHERE code = %s", (code,))
    
    for item in media_list:
        cur.execute("""
            INSERT INTO movies (code, name, media_type, file_id, caption)
            VALUES (%s, %s, %s, %s, %s)
        """, (code, name, item['type'], item['file_id'], item['caption']))
    
    conn.commit()
    conn.close()

def delete_movie_from_db(code):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM movies WHERE code = %s", (code,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def get_stats():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users;")
    u_count = cur.fetchone()['count']

    cur.execute("SELECT COUNT(DISTINCT code) FROM movies;")
    m_count = cur.fetchone()['count']
    
    conn.close()
    return u_count, m_count

def is_admin(user_id):
    return str(user_id) == str(ADMIN_ID)

# =========================================================
# TUGMALAR
# =========================================================

def admin_reply_keyboard():
    return ReplyKeyboardMarkup(
        [
            ["➕ Kino qo'shish", "🗑 Kino o'chirish"],
            ["📊 Statistika", "❌ Bekor qilish"]
        ],
        resize_keyboard=True
    )

# =========================================================
# MAJBURIY OBUNA
# =========================================================

async def check_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not REQUIRED_CHANNELS:
        return True

    not_joined = []
    for channel in REQUIRED_CHANNELS:
        try:
            member = await context.bot.get_chat_member(chat_id=channel, user_id=user.id)
            if member.status in ("left", "kicked"):
                not_joined.append(channel)
        except Exception as e:
            logger.warning(f"Kanal tekshirish xatosi {channel}: {e}")

    if not_joined:
        buttons = []
        for channel in not_joined:
            clean = channel.replace("@", "")
            buttons.append([InlineKeyboardButton(f"📢 {channel}", url=f"https://t.me/{clean}")])

        buttons.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_subscription")])

        text = "📢 <b>Botdan foydalanish uchun quyidagi kanallarga a’zo bo‘ling:</b>"
        reply_markup = InlineKeyboardMarkup(buttons)

        if update.message:
            await update.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
        elif update.callback_query:
            await update.callback_query.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)

        return False

    return True

# =========================================================
# START VA QIDIRUV
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    if is_admin(user.id):
        await update.message.reply_text(
            "👑 <b>Admin paneliga xush kelibsiz!</b>",
            parse_mode="HTML",
            reply_markup=admin_reply_keyboard()
        )
    else:
        await update.message.reply_text(
            "🎬 <b>Kino botiga xush kelibsiz!</b>\n\n"
            "🔢 Kino <b>kodini</b> yoki <b>nomini</b> yuboring, men sizga kinoni topib beraman.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove()
        )

async def movie_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    text = update.message.text.strip()

    if text == "➕ Kino qo'shish" and is_admin(user.id):
        return
    elif text == "🗑 Kino o'chirish" and is_admin(user.id):
        return
    elif text == "📊 Statistika" and is_admin(user.id):
        u_count, m_count = get_stats()
        await update.message.reply_text(
            f"📊 <b>BOT STATISTIKASI</b>\n\n👥 Foydalanuvchilar: <b>{u_count} ta</b>\n🎬 Kinolar: <b>{m_count} ta</b>",
            parse_mode="HTML"
        )
        return

    movies = get_movies(text)

    if not movies:
        await update.message.reply_text("❌ <b>Bunday kino topilmadi.</b>", parse_mode="HTML")
        return

    for m in movies:
        m_type = m['media_type']
        f_id = m['file_id']
        cap = m['caption']

        if m_type == 'video':
            await update.message.reply_video(video=f_id, caption=cap, parse_mode="HTML")
        elif m_type == 'photo':
            await update.message.reply_photo(photo=f_id, caption=cap, parse_mode="HTML")
        elif m_type == 'document':
            await update.message.reply_document(document=f_id, caption=cap, parse_mode="HTML")
        elif m_type == 'text':
            await update.message.reply_text(text=cap, parse_mode="HTML")

# =========================================================
# MANYBOT USLUBIDAGI KINO QO'SHISH PROCESSOR
# =========================================================

async def admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    context.user_data.clear()
    context.user_data["temp_media_list"] = []

    await update.message.reply_text(
        "🔢 <b>Kino kodini yuboring.</b>\n\nMasalan: 1",
        parse_mode="HTML"
    )
    return ADD_CODE

async def receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text("❌ <b>Kod faqat raqam bo'lishi kerak.</b>", parse_mode="HTML")
        return ADD_CODE

    context.user_data["temp_code"] = code
    await update.message.reply_text("🎬 <b>Endi kino nomini yuboring.</b>", parse_mode="HTML")
    return ADD_NAME

async def receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    context.user_data["temp_name"] = name

    await update.message.reply_text(
        f"🎬 <b>{name}</b>\n\n"
        "Endi xohlaganingizcha video, rasm, fayl yoki matnli xabar yuboring.\n\n"
        "Tugatgach:\n/tugatish",
        parse_mode="HTML"
    )
    return ADD_MEDIA

async def receive_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    file_id, media_type = "", "text"
    caption = msg.caption or msg.text or ""

    if msg.video:
        file_id, media_type = msg.video.file_id, "video"
    elif msg.photo:
        file_id, media_type = msg.photo[-1].file_id, "photo"
    elif msg.document:
        file_id, media_type = msg.document.file_id, "document"

    context.user_data["temp_media_list"].append({
        "file_id": file_id,
        "type": media_type,
        "caption": caption
    })

    count = len(context.user_data["temp_media_list"])

    await msg.reply_text(
        f"🎬 <b>Post/Media qo'shildi: {count}</b>\n\n"
        "Yana yuboring yoki /tugatish yozing.",
        parse_mode="HTML"
    )
    return ADD_MEDIA

async def finish_add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("temp_code")
    name = context.user_data.get("temp_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list:
        await update.message.reply_text("❌ Hech qanday media yoki matn yuborilmadi.")
        return ConversationHandler.END

    save_movies_to_db(code, name, media_list)
    count = len(media_list)
    context.user_data.clear()

    await update.message.reply_text(
        f"✅ <b>Kino saqlandi!</b>\n\n"
        f"🔢 Kod: {code}\n"
        f"🎬 Nomi: {name}\n"
        f"📦 Biriktirilgan postlar: {count}",
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard()
    )
    return ConversationHandler.END

# =========================================================
# KINO O'CHIRISH VA CANCEL
# =========================================================

async def admin_delete_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text("🗑 <b>O'chiriladigan kino kodini yuboring.</b>", parse_mode="HTML")
    return DELETE_CODE

async def admin_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if delete_movie_from_db(code):
        await update.message.reply_text(f"✅ <code>{code}</code> kodli kino bazadan o'chirildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    else:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi.", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("❌ Jarayon bekor qilindi.", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def check_sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if await check_subscription(update, context):
        await query.answer("✅ A'zolik tasdiqlandi!")
        await query.message.edit_text("✅ <b>A’zolik tasdiqlandi!</b>\n\n🔢 Endi kino kodini yuboring.", parse_mode="HTML")

# =========================================================
# MAIN
# =========================================================

def main():
    init_database()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(check_sub_callback, pattern="^check_subscription$"))

    add_movie_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^➕ Kino qo'shish$"), admin_add_start)],
        states={
            ADD_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_code)],
            ADD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_name)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.ALL & ~filters.COMMAND, receive_media),
            ]
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(filters.Regex("^❌ Bekor qilish$"), cancel)
        ],
        per_user=True,
        per_chat=True,
    )

    delete_movie_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^🗑 Kino o'chirish$"), admin_delete_start)],
        states={
            DELETE_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_delete_confirm)]
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(filters.Regex("^❌ Bekor qilish$"), cancel)
        ],
    )

    application.add_handler(add_movie_handler)
    application.add_handler(delete_movie_handler)

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, movie_search))

    if RENDER_URL:
        webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"
        application.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            url_path=WEBHOOK_PATH.lstrip("/"),
            webhook_url=webhook_url,
            allowed_updates=Update.ALL_TYPES,
        )
    else:
        application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
        
