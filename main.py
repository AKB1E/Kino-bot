import os
import logging
import re
import psycopg2
from psycopg2.extras import RealDictCursor

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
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
DATABASE_URL = os.getenv("DATABASE_URL")
CHANNEL_ID = "-1004301793599"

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
BROADCAST_MSG = 5

# =========================================================
# MA'LUMOTLAR BAZASI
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
            referred_by BIGINT DEFAULT 0,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS movies (
            id SERIAL PRIMARY KEY,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            media_type TEXT NOT NULL,
            file_id TEXT DEFAULT '',
            caption TEXT DEFAULT '',
            src_chat BIGINT DEFAULT 0,
            src_msg BIGINT DEFAULT 0,
            views INT DEFAULT 0
        );
    """)
    
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT DEFAULT 0;")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;")
    cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS views INT DEFAULT 0;")
    cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS src_chat BIGINT DEFAULT 0;")
    cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS src_msg BIGINT DEFAULT 0;")

    conn.commit()
    conn.close()

def save_user(user, referrer_id=0):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO users (user_id, first_name, username, referred_by)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (user_id) DO UPDATE SET first_name = EXCLUDED.first_name, username = EXCLUDED.username;
    """, (user.id, user.first_name or "", user.username or "", referrer_id))
    conn.commit()
    conn.close()

def get_movies(code):
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("SELECT * FROM movies WHERE code = %s", (str(code).strip(),))
    movies = cur.fetchall()
    
    if movies:
        cur.execute("UPDATE movies SET views = views + 1 WHERE code = %s", (str(code).strip(),))
        conn.commit()
        
    conn.close()
    return movies

def get_top_movies():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT code, name, views FROM movies ORDER BY views DESC LIMIT 10;")
    top_movies = cur.fetchall()
    conn.close()
    return top_movies

def save_movies_to_db(code, name, media_list):
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
    
    for item in media_list:
        cur.execute("""
            INSERT INTO movies (code, name, media_type, file_id, caption, src_chat, src_msg)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (str(code).strip(), name, item['type'], item['file_id'], item['caption'], item.get('src_chat', 0), item.get('src_msg', 0)))
    
    conn.commit()
    conn.close()

def delete_movie_from_db(code):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def get_all_user_ids():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users;")
    users = cur.fetchall()
    conn.close()
    return [u['user_id'] for u in users]

def get_stats(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users;")
    u_count = cur.fetchone()['count']

    cur.execute("SELECT COUNT(DISTINCT code) FROM movies;")
    m_count = cur.fetchone()['count']

    cur.execute("SELECT COUNT(*) FROM users WHERE referred_by = %s;", (user_id,))
    ref_count = cur.fetchone()['count']

    conn.close()
    return u_count, m_count, ref_count

def is_admin(user_id):
    return str(user_id) == str(ADMIN_ID)

# =========================================================
# TUGMALAR
# =========================================================

def main_user_keyboard():
    return ReplyKeyboardMarkup(
        [
            ["🔥 Top Kinolar", "🔗 Taklif havolasi"],
            ["📊 Statistika", "❓ Yordam"]
        ],
        resize_keyboard=True
    )

def admin_reply_keyboard():
    return ReplyKeyboardMarkup(
        [
            ["➕ Kino qo'shish", "🗑 Kino o'chirish"],
            ["📢 Xabar tarqatish", "📊 Statistika"],
            ["❌ Bekor qilish"]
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
# KANALGA TASHLANGANDA AVTOMATIK QABUL QILISH
# =========================================================

async def channel_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.channel_post
    if not message:
        return

    # Faqat o'zingizning kanalingizdan kelgan postlarni o'qiydi (Xavfsizlik)
    if str(message.chat.id) != str(CHANNEL_ID):
        return

    caption = message.caption or message.text or ""
    
    match = re.search(r'(?:kod[:\s]*|#)(\d+)', caption, re.IGNORECASE)
    if not match:
        match = re.search(r'\b(\d{1,5})\b', caption)
    
    if match:
        code = match.group(1)
        name = caption.split('\n')[0] if caption else f"Kino #{code}"
        
        media_type = "text"
        file_id = ""
        
        if message.video:
            media_type = "video"
            file_id = message.video.file_id
        elif message.document:
            media_type = "document"
            file_id = message.document.file_id
        elif message.photo:
            media_type = "photo"
            file_id = message.photo[-1].file_id

        media_list = [{
            "type": media_type,
            "file_id": file_id,
            "caption": caption,
            "src_chat": message.chat.id,
            "src_msg": message.message_id
        }]
        
        save_movies_to_db(code, name, media_list)
        logger.info(f"Kanalga tashlangan kino avtomatik saqlandi: Kod -> {code}")

# =========================================================
# KINOLARNI YUBORISH
# =========================================================

async def send_movies_to_user(update: Update, context: ContextTypes.DEFAULT_TYPE, movies):
    bot_username = (await context.bot.get_me()).username
    
    for m in movies:
        src_chat = m.get('src_chat')
        src_msg = m.get('src_msg')
        
        if src_chat and src_msg:
            try:
                await context.bot.copy_message(
                    chat_id=update.message.chat_id,
                    from_chat_id=src_chat,
                    message_id=src_msg
                )
                continue
            except Exception:
                pass
        
        m_type = m['media_type']
        f_id = m['file_id']
        original_caption = m['caption'] or ""
        views = m['views']
        name = m['name']
        code = m['code']

        extra_info = (
            f"\n\n🎬 <b>Nomi:</b> {name}\n"
            f"🔢 <b>Kodi:</b> <code>{code}</code>\n"
            f"👁 <b>Ko'rildi:</b> {views} marta\n"
            f"🤖 <b>Botimiz:</b> @{bot_username}"
        )
        full_caption = original_caption + extra_info

        if m_type == 'video':
            await update.message.reply_video(video=f_id, caption=full_caption, parse_mode="HTML")
        elif m_type == 'photo':
            await update.message.reply_photo(photo=f_id, caption=full_caption, parse_mode="HTML")
        elif m_type == 'document':
            await update.message.reply_document(document=f_id, caption=full_caption, parse_mode="HTML")
        elif m_type == 'text':
            await update.message.reply_text(text=full_caption, parse_mode="HTML")

# =========================================================
# START VA XABARLAR BILAN ISHLASH
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    referrer_id = 0
    
    if context.args:
        arg = context.args[0]
        movies = get_movies(arg)
        if movies:
            save_user(user)
            if not await check_subscription(update, context):
                return
            await send_movies_to_user(update, context, movies)
            return
        elif arg.isdigit():
            possible_ref = int(arg)
            if possible_ref != user.id:
                referrer_id = possible_ref

    save_user(user, referrer_id)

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
            f"🎬 <b>Xush kelibsiz, {user.first_name}!</b>\n\n"
            "🔢 Kino <b>kodini</b> (raqamini) yuboring, men sizga kinoni topib beraman.",
            parse_mode="HTML",
            reply_markup=main_user_keyboard()
        )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    text = update.message.text.strip()

    if text == "📊 Statistika":
        u_count, m_count, ref_count = get_stats(user.id)
        msg = (
            f"📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{u_count} ta</b>\n"
            f"🎬 Bazadagi kinolar: <b>{m_count} ta</b>\n"
            f"👥 Siz taklif qilgan do'stlar: <b>{ref_count} ta</b>"
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    elif text == "🔗 Taklif havolasi":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start={user.id}"
        await update.message.reply_text(
            f"🔗 <b>Sizning shaxsiy taklif havolangiz:</b>\n\n<code>{ref_link}</code>\n\n"
            "Ushbu havolani do'stlaringizga yuboring va ularni botga taklif qiling!",
            parse_mode="HTML"
        )
        return

    elif text == "🔥 Top Kinolar":
        top = get_top_movies()
        if not top:
            await update.message.reply_text("❌ Hozircha kinolar mavjud emas.")
            return
        
        msg = "🔥 <b>ENG KO'P KO'RILGAN TOP-10 KINOLAR:</b>\n\n"
        for idx, m in enumerate(top, 1):
            msg += f"{idx}. <b>{m['name']}</b> — Kod: <code>{m['code']}</code> (👁 {m['views']} marta)\n"
        
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    elif text == "❓ Yordam":
        await update.message.reply_text(
            "❓ <b>Botdan foydalanish yordami:</b>\n\n"
            "• Kinoni topish uchun uning <b>kodini</b> (masalan: <code>1</code>) yuboring.\n"
            "• Taklif havolasi orqali do'stlaringizni taklif qiling.",
            parse_mode="HTML"
        )
        return

    movies = get_movies(text)

    if not movies:
        await update.message.reply_text("❌ <b>Bunday kodli kino topilmadi.</b>", parse_mode="HTML")
        return

    await send_movies_to_user(update, context, movies)

# =========================================================
# BROADCAST
# =========================================================

async def broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text("📢 <b>Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni yuboring:</b>", parse_mode="HTML")
    return BROADCAST_MSG

async def broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = get_all_user_ids()
    sent, failed = 0, 0

    await update.message.reply_text(f"⏳ {len(users)} ta foydalanuvchiga xabar yuborish boshlandi...")

    for uid in users:
        try:
            await context.bot.copy_message(
                chat_id=uid,
                from_chat_id=update.message.chat_id,
                message_id=update.message.message_id
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"✅ <b>Xabar tarqatildi!</b>\n\n"
        f"🟢 Muvaffaqiyatli: <b>{sent} ta</b>\n"
        f"🔴 Etib bormadi (bloklagan): <b>{failed} ta</b>",
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard()
    )
    return ConversationHandler.END

# =========================================================
# QO'LDA KINO QO'SHISH VA O'CHIRISH (Admin panel)
# =========================================================

async def admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    context.user_data.clear()
    context.user_data["temp_media_list"] = []

    await update.message.reply_text("🔢 <b>Yangi kino kodini yuboring:</b>", parse_mode="HTML")
    return ADD_CODE

async def receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if not code.isdigit():
        await update.message.reply_text("❌ <b>Kod faqat raqam bo'lishi kerak.</b>", parse_mode="HTML")
        return ADD_CODE

    context.user_data["temp_code"] = code
    await update.message.reply_text("🎬 <b>Endi kino nomini yuboring:</b>", parse_mode="HTML")
    return ADD_NAME

async def receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    context.user_data["temp_name"] = name

    await update.message.reply_text(
        f"🎬 <b>{name}</b>\n\n"
        "Endi ushbu kino uchun video, rasm, fayl yoki post yuboring.\n\n"
        "Tugatgach:\n/tugatish yozing.",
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
        "caption": caption,
        "src_chat": msg.chat.id,
        "src_msg": msg.message_id
    })

    count = len(context.user_data["temp_media_list"])
    await msg.reply_text(f"🎬 <b>Post/Media qo'shildi: {count}</b>\n\nYana yuboring yoki /tugatish yozing.", parse_mode="HTML")
    return ADD_MEDIA

async def finish_add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("temp_code")
    name = context.user_data.get("temp_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media yuborilmadi.")
        context.user_data.clear()
        return ConversationHandler.END

    save_movies_to_db(code, name, media_list)
    count = len(media_list)
    context.user_data.clear()

    await update.message.reply_text(
        f"✅ <b>Kino muvaffaqiyatli saqlandi!</b>\n\n"
        f"🔢 Kod: {code}\n"
        f"🎬 Nomi: {name}\n"
        f"📦 Biriktirilgan postlar: {count}",
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard()
    )
    return ConversationHandler.END

async def admin_delete_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text("🗑 <b>O'chiriladigan kino kodini yuboring:</b>", parse_mode="HTML")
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
    await update.message.reply_text("❌ Jarayon bekor qilindi.", reply_markup=admin_reply_keyboard() if is_admin(update.effective_user.id) else main_user_keyboard())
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

    # 1. Faqat belgilangan maxfiy kanaldan postlarni o'qish
    application.add_handler(MessageHandler(filters.ChatType.CHANNEL, channel_post_handler))

    # 2. Admin panel orqali qo'lda kino qo'shish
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

    broadcast_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^📢 Xabar tarqatish$"), broadcast_start)],
        states={
            BROADCAST_MSG: [MessageHandler(filters.ALL & ~filters.COMMAND, broadcast_send)]
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(filters.Regex("^❌ Bekor qilish$"), cancel)
        ],
    )

    application.add_handler(add_movie_handler)
    application.add_handler(delete_movie_handler)
    application.add_handler(broadcast_handler)

    # 3. Foydalanuvchi xabarlari va kod qidirish
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Render uchun Webhook rejimi
    if RENDER_URL:
        webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"
        logger.info(f"Webhook rejimida ishga tushmoqda: {webhook_url}")
        application.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            url_path=WEBHOOK_PATH.lstrip("/"),
            webhook_url=webhook_url,
            allowed_updates=Update.ALL_TYPES,
        )
    else:
        logger.info("Polling rejimida ishga tushmoqda...")
        application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
    
        
