import os
import sqlite3
import logging

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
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

DATABASE = "kino_bot.db"

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)

# =========================================================
# HOLATLAR (CONVERSATION STATES)
# =========================================================

ADD_CODE, ADD_MEDIA, CONFIRM_SAVE = range(1, 4)
DELETE_CODE = 4
BROADCAST_MSG = 5

# =========================================================
# DATABASE (SQLITE)
# =========================================================

def db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def init_database():
    conn = db()
    cur = conn.cursor()

    # Foydalanuvchilar jadvali
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            first_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Kinolar jadvali
    cur.execute("""
        CREATE TABLE IF NOT EXISTS movies (
            code TEXT PRIMARY KEY,
            media_type TEXT NOT NULL,
            file_id TEXT NOT NULL,
            caption TEXT DEFAULT ''
        )
    """)

    conn.commit()
    conn.close()

def save_user(user):
    conn = db()
    conn.execute("""
        INSERT OR IGNORE INTO users (user_id, first_name, username)
        VALUES (?, ?, ?)
    """, (user.id, user.first_name or "", user.username or ""))
    
    conn.execute("""
        UPDATE users SET first_name = ?, username = ? WHERE user_id = ?
    """, (user.first_name or "", user.username or "", user.id))

    conn.commit()
    conn.close()

def get_movie(code):
    conn = db()
    movie = conn.execute("SELECT * FROM movies WHERE code = ?", (code,)).fetchone()
    conn.close()
    return movie

def save_movie_to_db(code, media_type, file_id, caption):
    conn = db()
    conn.execute("""
        INSERT OR REPLACE INTO movies (code, media_type, file_id, caption)
        VALUES (?, ?, ?, ?)
    """, (code, media_type, file_id, caption))
    conn.commit()
    conn.close()

def delete_movie_from_db(code):
    conn = db()
    cur = conn.execute("DELETE FROM movies WHERE code = ?", (code,))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted

def get_all_users():
    conn = db()
    users = conn.execute("SELECT user_id, first_name, username, joined_at FROM users ORDER BY joined_at DESC").fetchall()
    conn.close()
    return users

def get_stats():
    conn = db()
    u_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    m_count = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
    conn.close()
    return u_count, m_count

def is_admin(user_id):
    return str(user_id) == str(ADMIN_ID)

# =========================================================
# MAJBURIRAY KANAL TEKSHIRUVI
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
            logger.warning(f"Kanal tekshirishda xatolik {channel}: {e}")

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
# FOYDALANUVCHI BO'LIMI
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    await update.message.reply_text(
        "🎬 <b>Kino botiga xush kelibsiz!</b>\n\n"
        "🔢 Kino <b>kodini</b> yuboring, men sizga kinoni topib beraman.",
        parse_mode="HTML"
    )

async def movie_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text("🔢 Iltimos, faqat kino kodini (raqam) yuboring.")
        return

    movie = get_movie(code)

    if not movie:
        await update.message.reply_text("❌ <b>Bunday kodli kino topilmadi.</b>", parse_mode="HTML")
        return

    # Saqlangan faylni yuborish
    if movie['media_type'] == 'video':
        await update.message.reply_video(video=movie['file_id'], caption=movie['caption'], parse_mode="HTML")
    elif movie['media_type'] == 'photo':
        await update.message.reply_photo(photo=movie['file_id'], caption=movie['caption'], parse_mode="HTML")
    elif movie['media_type'] == 'document':
        await update.message.reply_document(document=movie['file_id'], caption=movie['caption'], parse_mode="HTML")

# =========================================================
# MUKAMMAL ADMIN PANEL
# =========================================================

def admin_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ Kino qo'shish", callback_data="admin_add"),
            InlineKeyboardButton("🗑 Kino o'chirish", callback_data="admin_delete"),
        ],
        [
            InlineKeyboardButton("👥 Foydalanuvchilar", callback_data="admin_users"),
            InlineKeyboardButton("📊 Statistika", callback_data="admin_stats"),
        ],
        [
            InlineKeyboardButton("📢 Reklama / Xabar yuborish", callback_data="admin_broadcast"),
        ]
    ])

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Sizda admin huquqi yo'q.")
        return

    text = "👑 <b>MUKAMMAL ADMIN PANEL</b>\n\nKerakli bo'limni tanlang:"
    if update.callback_query:
        await update.callback_query.message.edit_text(text, parse_mode="HTML", reply_markup=admin_keyboard())
    else:
        await update.message.reply_text(text, parse_mode="HTML", reply_markup=admin_keyboard())

# --- 1. KINO QO'SHISH (MANYBOT USLUBIDA) ---

async def admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.message.reply_text(
        "1️⃣ <b>Kino uchun kod kiriting:</b>\n(Masalan: <code>101</code>)",
        parse_mode="HTML"
    )
    return ADD_CODE

async def receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text("❌ Kod faqat raqamlardan iborat bo'lishi kerak. Qayta kiriting:")
        return ADD_CODE

    context.user_data["temp_code"] = code

    await update.message.reply_text(
        f"✅ Kod saqlandi: <code>{code}</code>\n\n"
        "2️⃣ Endi kino <b>postini</b> yuboring (Video, Rasm yoki Fayl).\n"
        "<i>Matni (caption) bo'lsa, uni ham birga yuboring.</i>",
        parse_mode="HTML"
    )
    return ADD_MEDIA

async def receive_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    file_id, media_type = None, None
    caption = msg.caption or ""

    if msg.video:
        file_id, media_type = msg.video.file_id, "video"
    elif msg.photo:
        file_id, media_type = msg.photo[-1].file_id, "photo"
    elif msg.document:
        file_id, media_type = msg.document.file_id, "document"

    if not file_id:
        await msg.reply_text("❌ Iltimos, video, rasm yoki fayl yuboring!")
        return ADD_MEDIA

    context.user_data["temp_file_id"] = file_id
    context.user_data["temp_media_type"] = media_type
    context.user_data["temp_caption"] = caption

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("💾 Saqlash", callback_data="confirm_save")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="cancel_save")]
    ])

    await msg.reply_text(
        "📋 <b>Ma'lumotlar qabul qilindi!</b>\n\n"
        f"🔢 Kod: <code>{context.user_data['temp_code']}</code>\n"
        f"📁 Fayl turi: {media_type.capitalize()}\n"
        f"📝 Matn: {caption if caption else 'Mavjud emas'}\n\n"
        "<b>Kinolarni bazaga joylash uchun «💾 Saqlash» tugmasini bosing:</b>",
        parse_mode="HTML",
        reply_markup=keyboard
    )
    return CONFIRM_SAVE

async def confirm_save_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "confirm_save":
        code = context.user_data.get("temp_code")
        file_id = context.user_data.get("temp_file_id")
        media_type = context.user_data.get("temp_media_type")
        caption = context.user_data.get("temp_caption")

        save_movie_to_db(code, media_type, file_id, caption)
        context.user_data.clear()

        await query.message.edit_text(
            f"🎉 <b>Kino muvaffaqiyatli saqlandi!</b>\n\n🔢 Kod: <code>{code}</code>",
            parse_mode="HTML"
        )
    else:
        context.user_data.clear()
        await query.message.edit_text("❌ Saqlash bekor qilindi.")

    return ConversationHandler.END

# --- 2. KINO O'CHIRISH ---

async def admin_delete_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text("🗑 O'chirmoqchi bo'lgan kinongizning **kodini** yuboring:", parse_mode="HTML")
    return DELETE_CODE

async def admin_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if delete_movie_from_db(code):
        await update.message.reply_text(f"✅ <code>{code}</code> kodli kino bazadan o'chirildi!", parse_mode="HTML")
    else:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi.")
    return ConversationHandler.END

# --- 3. FOYDALANUVCHILAR VA STATISTIKA ---

async def admin_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    users = get_all_users()
    if not users:
        await query.message.edit_text("👥 Baza hali bo'sh.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Orqaga", callback_data="admin_back")]]))
        return

    text = f"👥 <b>Foydalanuvchilar ro'yxati (Jami: {len(users)} ta):</b>\n\n"
    for u in users[:15]:
        uname = f"@{u['username']}" if u['username'] else "Username yo'q"
        text += f"🔹 ID: <code>{u['user_id']}</code> | {u['first_name']} ({uname})\n"

    if len(users) > 15:
        text += f"\n<i>...va yana {len(users) - 15} ta foydalanuvchi bor.</i>"

    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Orqaga", callback_data="admin_back")]])
    await query.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    u_count, m_count = get_stats()
    text = (
        "📊 <b>BOT STATISTIKASI</b>\n\n"
        f"👥 Baza foydalanuvchilari: <b>{u_count} ta</b>\n"
        f"🎬 Baza kinolari: <b>{m_count} ta</b>"
    )
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Orqaga", callback_data="admin_back")]])
    await query.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)

# --- 4. REKLAMA TARQATISH (BROADCAST) ---

async def admin_broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text("📢 Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni kiriting (Rasm, Video yoki Matn):")
    return BROADCAST_MSG

async def admin_broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    users = get_all_users()
    success, failed = 0, 0

    await msg.reply_text("⏳ Xabar tarqatilmoqda...")

    for u in users:
        try:
            await msg.copy(chat_id=u["user_id"])
            success += 1
        except Exception:
            failed += 1

    await msg.reply_text(
        f"✅ <b>Xabar yuborish yakunlandi!</b>\n\n"
        f"🟢 Muvaffaqiyatli: <b>{success}</b>\n"
        f"🔴 Etib bormadi (bloklangan): <b>{failed}</b>",
        parse_mode="HTML"
    )
    return ConversationHandler.END

# --- UMUMIY CALLBACKLAR ---

async def check_sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if await check_subscription(update, context):
        await query.answer("✅ A'zolik tasdiqlandi!")
        await query.message.edit_text("✅ <b>A’zolik tasdiqlandi!</b>\n\n🔢 Endi kino kodini yuboring.", parse_mode="HTML")

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("❌ Jarayon bekor qilindi.")
    return ConversationHandler.END

# =========================================================
# MAIN (ISHGA TUSHIRISH)
# =========================================================

def main():
    init_database()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("admin", admin_panel))

    application.add_handler(CallbackQueryHandler(admin_panel, pattern="^admin_back$"))
    application.add_handler(CallbackQueryHandler(admin_users, pattern="^admin_users$"))
    application.add_handler(CallbackQueryHandler(admin_stats, pattern="^admin_stats$"))
    application.add_handler(CallbackQueryHandler(check_sub_callback, pattern="^check_subscription$"))

    # ConversationHandler — Kino qo'shish
    add_movie_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_add_start, pattern="^admin_add$")],
        states={
            ADD_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_code)],
            ADD_MEDIA: [MessageHandler(filters.VIDEO | filters.PHOTO | filters.Document.ALL, receive_media)],
            CONFIRM_SAVE: [CallbackQueryHandler(confirm_save_callback, pattern="^(confirm_save|cancel_save)$")]
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_user=True,
        per_chat=True,
    )

    # ConversationHandler — Kino o'chirish
    delete_movie_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_delete_start, pattern="^admin_delete$")],
        states={
            DELETE_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_delete_confirm)]
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    # ConversationHandler — Reklama tarqatish
    broadcast_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_broadcast_start, pattern="^admin_broadcast$")],
        states={
            BROADCAST_MSG: [MessageHandler(filters.ALL & ~filters.COMMAND, admin_broadcast_send)]
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    application.add_handler(add_movie_handler)
    application.add_handler(delete_movie_handler)
    application.add_handler(broadcast_handler)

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
    
