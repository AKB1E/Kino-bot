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
# SOZLAMALAR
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
# HOLATLAR
# =========================================================

ADD_MOVIE_FORWARD = 1
ADD_MOVIE_CODE = 2
ADD_MOVIE_NAME = 3

DELETE_MOVIE_CODE = 4

EDIT_MOVIE_CODE = 5
EDIT_MOVIE_NAME = 6


# =========================================================
# DATABASE
# =========================================================

def db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def init_database():
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            first_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS movies (
            code TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            file_id TEXT NOT NULL,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.commit()
    conn.close()


def save_user(user):
    conn = db()

    conn.execute("""
        INSERT OR IGNORE INTO users
        (user_id, first_name, username)
        VALUES (?, ?, ?)
    """, (
        user.id,
        user.first_name or "",
        user.username or "",
    ))

    conn.execute("""
        UPDATE users
        SET first_name = ?, username = ?
        WHERE user_id = ?
    """, (
        user.first_name or "",
        user.username or "",
        user.id,
    ))

    conn.commit()
    conn.close()


def get_movie(code):
    conn = db()

    movie = conn.execute(
        """
        SELECT code, name, file_id
        FROM movies
        WHERE code = ?
        """,
        (code,),
    ).fetchone()

    conn.close()
    return movie


def add_movie(code, name, file_id):
    conn = db()

    conn.execute(
        """
        INSERT OR REPLACE INTO movies
        (code, name, file_id)
        VALUES (?, ?, ?)
        """,
        (code, name, file_id),
    )

    conn.commit()
    conn.close()


def delete_movie(code):
    conn = db()

    cur = conn.execute(
        "DELETE FROM movies WHERE code = ?",
        (code,),
    )

    conn.commit()
    deleted = cur.rowcount > 0

    conn.close()

    return deleted


def update_movie_name(code, name):
    conn = db()

    cur = conn.execute(
        """
        UPDATE movies
        SET name = ?
        WHERE code = ?
        """,
        (name, code),
    )

    conn.commit()
    updated = cur.rowcount > 0

    conn.close()

    return updated


def users_count():
    conn = db()

    count = conn.execute(
        "SELECT COUNT(*) FROM users"
    ).fetchone()[0]

    conn.close()

    return count


def movies_count():
    conn = db()

    count = conn.execute(
        "SELECT COUNT(*) FROM movies"
    ).fetchone()[0]

    conn.close()

    return count


# =========================================================
# ADMIN
# =========================================================

def is_admin(user_id):
    return user_id == ADMIN_ID


# =========================================================
# MAJBURIY KANALLAR
# =========================================================

async def check_subscription(update, context):
    user = update.effective_user

    if not REQUIRED_CHANNELS:
        return True

    not_joined = []

    for channel in REQUIRED_CHANNELS:
        try:
            member = await context.bot.get_chat_member(
                chat_id=channel,
                user_id=user.id,
            )

            if member.status in ("left", "kicked"):
                not_joined.append(channel)

        except Exception as e:
            logger.warning(
                "Kanal tekshirish xatosi %s: %s",
                channel,
                e,
            )

    if not_joined:
        buttons = []

        for channel in not_joined:
            clean = channel.replace("@", "")

            buttons.append([
                InlineKeyboardButton(
                    f"📢 {channel}",
                    url=f"https://t.me/{clean}",
                )
            ])

        buttons.append([
            InlineKeyboardButton(
                "✅ Tekshirish",
                callback_data="check_subscription",
            )
        ])

        if update.message:
            await update.message.reply_text(
                "📢 <b>Botdan foydalanish uchun "
                "kanallarga a’zo bo‘ling:</b>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(buttons),
            )

        return False

    return True


# =========================================================
# START
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    save_user(user)

    if not await check_subscription(update, context):
        return

    keyboard = [
        [
            InlineKeyboardButton(
                "👤 Profil",
                callback_data="profile",
            ),
            InlineKeyboardButton(
                "ℹ️ Yordam",
                callback_data="help",
            ),
        ],
    ]

    await update.message.reply_text(
        "🎬 <b>Kino botiga xush kelibsiz!</b>\n\n"
        "🔢 Kino kodini yuboring.\n"
        "Bot sizga kerakli kinoni topib beradi.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# =========================================================
# KINO QIDIRISH
# =========================================================

async def movie_search(update, context):
    if not update.message or not update.message.text:
        return

    user = update.effective_user

    save_user(user)

    if not await check_subscription(update, context):
        return

    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text(
            "🔢 <b>Kino kodini yuboring.</b>\n\n"
            "Masalan: <code>1045</code>",
            parse_mode="HTML",
        )
        return

    movie = get_movie(code)

    if not movie:
        await update.message.reply_text(
            "❌ <b>Bunday kino topilmadi.</b>\n\n"
            "🔢 Kodni tekshirib qayta yuboring.",
            parse_mode="HTML",
        )
        return

    try:
        await update.message.reply_video(
            video=movie["file_id"],
            caption=f"🎬 <b>{movie['name']}</b>",
            parse_mode="HTML",
        )

    except Exception:
        logger.exception("Kino yuborishda xatolik")

        await update.message.reply_text(
            "❌ Kinoni yuborishda xatolik yuz berdi."
        )


# =========================================================
# PROFIL
# =========================================================

async def profile(update, context):
    query = update.callback_query

    await query.answer()

    user = query.from_user

    text = (
        "👤 <b>Sizning profilingiz</b>\n\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"👤 Ism: {user.first_name or '-'}"
    )

    if user.username:
        text += f"\n🔗 Username: @{user.username}"

    await query.message.edit_text(
        text,
        parse_mode="HTML",
    )


# =========================================================
# YORDAM
# =========================================================

async def help_menu(update, context):
    query = update.callback_query

    await query.answer()

    await query.message.edit_text(
        "ℹ️ <b>Botdan foydalanish</b>\n\n"
        "1️⃣ Kino kodini toping.\n"
        "2️⃣ Kodni botga yuboring.\n"
        "3️⃣ Bot kinoni yuboradi.\n\n"
        "Masalan: <code>1045</code>",
        parse_mode="HTML",
    )


# =========================================================
# MAJBURIY KANALNI QAYTA TEKSHIRISH
# =========================================================

async def check_subscription_callback(update, context):
    query = update.callback_query

    user = query.from_user

    not_joined = []

    for channel in REQUIRED_CHANNELS:
        try:
            member = await context.bot.get_chat_member(
                chat_id=channel,
                user_id=user.id,
            )

            if member.status in ("left", "kicked"):
                not_joined.append(channel)

        except Exception:
            not_joined.append(channel)

    if not_joined:
        await query.answer(
            "❌ Hali barcha kanallarga a’zo bo‘lmadingiz.",
            show_alert=True,
        )
        return

    await query.answer()

    await query.message.edit_text(
        "✅ <b>A’zolik tasdiqlandi!</b>\n\n"
        "🔢 Endi kino kodini yuboring.",
        parse_mode="HTML",
    )                                                                                                      await update.message.reply_text(
                                                                                                                                                                                                                                                                                                                                                                                                                                    "❌ <b>Bunday kino topilmadi.</b>\n\n"
# =========================================================
# ADMIN PANEL
# =========================================================

def admin_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "➕ Kino qo‘shish",
                callback_data="admin_add",
            ),
            InlineKeyboardButton(
                "🗑 Kino o‘chirish",
                callback_data="admin_delete",
            ),
        ],
        [
            InlineKeyboardButton(
                "✏️ Kino tahrirlash",
                callback_data="admin_edit",
            ),
            InlineKeyboardButton(
                "📊 Statistika",
                callback_data="admin_stats",
            ),
        ],
    ])


async def admin_panel(update, context):
    user = update.effective_user

    if not is_admin(user.id):
        await update.message.reply_text(
            "❌ Sizda admin huquqi yo‘q."
        )
        return

    await update.message.reply_text(
        "👑 <b>ADMIN PANEL</b>\n\n"
        "Kerakli bo‘limni tanlang:",
        parse_mode="HTML",
        reply_markup=admin_keyboard(),
    )


# =========================================================
# KINO QO‘SHISH
# =========================================================

async def admin_add_start(update, context):
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        return ConversationHandler.END

    await query.message.reply_text(
        "🎬 <b>Kino qo‘shish</b>\n\n"
        "📨 Kino kanalidagi video postni "
        "<b>Uzatish (Forward)</b> orqali shu yerga yuboring.",
        parse_mode="HTML",
    )

    return ADD_MOVIE_FORWARD


async def admin_receive_forward(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    message = update.message

    file_id = None

    if message.video:
        file_id = message.video.file_id

    elif message.document:
        file_id = message.document.file_id

    if not file_id:
        await message.reply_text(
            "❌ Video topilmadi.\n\n"
            "Kino kanalidagi video postni "
            "<b>Uzatish (Forward)</b> orqali yuboring.",
            parse_mode="HTML",
        )
        return ADD_MOVIE_FORWARD

    context.user_data["movie_file_id"] = file_id

    await message.reply_text(
        "🔢 Endi kino kodini yuboring.\n\n"
        "Masalan: <code>1045</code>",
        parse_mode="HTML",
    )

    return ADD_MOVIE_CODE


async def admin_receive_code(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text(
            "❌ Kod faqat raqamlardan iborat bo‘lsin.\n"
            "Masalan: <code>1045</code>",
            parse_mode="HTML",
        )
        return ADD_MOVIE_CODE

    context.user_data["movie_code"] = code

    await update.message.reply_text(
        "🎬 Kino nomini yuboring.\n\n"
        "Masalan:\n"
        "<code>Interstellar (2014)</code>",
        parse_mode="HTML",
    )

    return ADD_MOVIE_NAME


async def admin_receive_name(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    name = update.message.text.strip()

    if not name:
        await update.message.reply_text(
            "❌ Kino nomi bo‘sh bo‘lishi mumkin emas."
        )
        return ADD_MOVIE_NAME

    file_id = context.user_data.get("movie_file_id")
    code = context.user_data.get("movie_code")

    if not file_id or not code:
        await update.message.reply_text(
            "❌ Ma’lumotlar yo‘qolgan. Qaytadan urinib ko‘ring."
        )
        return ConversationHandler.END

    add_movie(
        code=code,
        name=name,
        file_id=file_id,
    )

    context.user_data.clear()

    await update.message.reply_text(
        "✅ <b>Kino muvaffaqiyatli qo‘shildi!</b>\n\n"
        f"🔢 Kod: <code>{code}</code>\n"
        f"🎬 Nomi: <b>{name}</b>",
        parse_mode="HTML",
    )

    return ConversationHandler.END


# =========================================================
# KINO O‘CHIRISH
# =========================================================

async def admin_delete_start(update, context):
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        return ConversationHandler.END

    await query.message.reply_text(
        "🗑 O‘chirmoqchi bo‘lgan kino kodini yuboring."
    )

    return DELETE_MOVIE_CODE


async def admin_delete_code(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text(
            "❌ Kino kodi faqat raqamlardan iborat."
        )
        return DELETE_MOVIE_CODE

    movie = get_movie(code)

    if not movie:
        await update.message.reply_text(
            "❌ Bu kod bilan kino topilmadi."
        )
        return ConversationHandler.END

    delete_movie(code)

    await update.message.reply_text(
        "✅ Kino o‘chirildi!\n\n"
        f"🔢 Kod: <code>{code}</code>\n"
        f"🎬 {movie['name']}",
        parse_mode="HTML",
    )

    return ConversationHandler.END


# =========================================================
# KINO TAHRIRLASH
# =========================================================

async def admin_edit_start(update, context):
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        return ConversationHandler.END

    await query.message.reply_text(
        "✏️ Tahrirlamoqchi bo‘lgan kino kodini yuboring."
    )

    return EDIT_MOVIE_CODE


async def admin_edit_code(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    code = update.message.text.strip()

    if not code.isdigit():
        await update.message.reply_text(
            "❌ Kino kodi faqat raqamlardan iborat."
        )
        return EDIT_MOVIE_CODE

    movie = get_movie(code)

    if not movie:
        await update.message.reply_text(
            "❌ Bu kod bilan kino topilmadi."
        )
        return ConversationHandler.END

    context.user_data["edit_code"] = code

    await update.message.reply_text(
        f"🎬 Hozirgi nomi:\n<b>{movie['name']}</b>\n\n"
        "📝 Yangi kino nomini yuboring.",
        parse_mode="HTML",
    )

    return EDIT_MOVIE_NAME


async def admin_edit_name(update, context):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    code = context.user_data.get("edit_code")
    name = update.message.text.strip()

    if not code:
        return ConversationHandler.END

    if not name:
        await update.message.reply_text(
            "❌ Kino nomi bo‘sh bo‘lishi mumkin emas."
        )
        return EDIT_MOVIE_NAME

    update_movie_name(code, name)

    context.user_data.clear()

    await update.message.reply_text(
        "✅ Kino nomi yangilandi!\n\n"
        f"🔢 Kod: <code>{code}</code>\n"
        f"🎬 Yangi nom: <b>{name}</b>",
        parse_mode="HTML",
    )

    return ConversationHandler.END


# =========================================================
# ADMIN STATISTIKA
# =========================================================

async def admin_stats(update, context):
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        return

    text = (
        "📊 <b>ADMIN STATISTIKASI</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{users_count()}</b>\n"
        f"🎬 Kinolar: <b>{movies_count()}</b>"
    )

    await query.message.reply_text(
        text,
        parse_mode="HTML",
    )


# =========================================================
# BEKOR QILISH
# =========================================================

async def cancel(update, context):
    context.user_data.clear()

    await update.message.reply_text(
        "❌ Amal bekor qilindi."
    )

    return ConversationHandler.END


# =========================================================
# CALLBACKLAR
# =========================================================

async def callbacks(update, context):
    query = update.callback_query

    if query.data == "profile":
        await profile(update, context)

    elif query.data == "help":
        await help_menu(update, context)

    elif query.data == "check_subscription":
        await check_subscription_callback(update, context)

    elif query.data == "admin_stats":
        await admin_stats(update, context)


# =========================================================
# XATOLAR
# =========================================================

async def error_handler(update, context):
    logger.error(
        "Bot xatosi:",
        exc_info=context.error,
    )


# =========================================================
# MAIN
# =========================================================

def main():
    if not BOT_TOKEN:
        raise ValueError(
            "BOT_TOKEN topilmadi. "
            "Uni Render Environment Variables orqali kiriting."
        )

    if not ADMIN_ID:
        raise ValueError(
            "ADMIN_ID topilmadi. "
            "Uni Render Environment Variables orqali kiriting."
        )

    init_database()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("admin", admin_panel)
    )


    # =====================================================
    # KINO QO‘SHISH
    # =====================================================

    add_movie_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                admin_add_start,
                pattern="^admin_add$",
            )
        ],
        states={
            ADD_MOVIE_FORWARD: [
                MessageHandler(
                    filters.VIDEO | filters.Document.ALL,
                    admin_receive_forward,
                )
            ],
            ADD_MOVIE_CODE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_receive_code,
                )
            ],
            ADD_MOVIE_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_receive_name,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel)
        ],
        per_user=True,
        per_chat=True,
    )

    application.add_handler(add_movie_handler)


    # =====================================================
    # KINO O‘CHIRISH
    # =====================================================

    delete_movie_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                admin_delete_start,
                pattern="^admin_delete$",
            )
        ],
        states={
            DELETE_MOVIE_CODE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_delete_code,
                )
            ]
        },
        fallbacks=[
            CommandHandler("cancel", cancel)
        ],
        per_user=True,
        per_chat=True,
    )

    application.add_handler(delete_movie_handler)


    # =====================================================
    # KINO TAHRIRLASH
    # =====================================================

    edit_movie_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                admin_edit_start,
                pattern="^admin_edit$",
            )
        ],
        states={
            EDIT_MOVIE_CODE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_edit_code,
                )
            ],
            EDIT_MOVIE_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_edit_name,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel)
        ],
        per_user=True,
        per_chat=True,
    )

    application.add_handler(edit_movie_handler)


    # =====================================================
    # CALLBACKLAR
    # =====================================================

    application.add_handler(
        CallbackQueryHandler(callbacks)
    )


    # =====================================================
    # KINO KODI
    # =====================================================

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            movie_search,
        )
    )


    # =====================================================
    # XATOLAR
    # =====================================================

    application.add_error_handler(error_handler)


    # =====================================================
    # WEBHOOK
    # =====================================================

    if not RENDER_URL:
        raise ValueError(
            "RENDER_EXTERNAL_URL topilmadi. "
            "Render Environment Variables tekshiring."
        )

    webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"

    logger.info(
        "Webhook URL: %s",
        webhook_url,
    )

    application.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH.lstrip("/"),
        webhook_url=webhook_url,
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


# =========================================================
# ISHGA TUSHIRISH
# =========================================================

if __name__ == "__main__":
    main()                                                                                                                                                                                                                                                                                                                                                                                                                                                "🔢 Kodni tekshirib, qaytadan yuboring.",
                                                                                                                                                                                                                                                                                                                                                                                                                                                            parse_mode="HTML"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                    )
                                                                                                                                                                                                                                                                                                                                                                                                                                                                            return

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                await update.message.reply_text(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        f"🎬 <b>{movie['name']}</b>",
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                parse_mode="HTML"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    )

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # Kinoni foydalanuvchiga yuborish
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            await update.message.reply_video(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    video=movie["file_id"],
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            caption=f"🎬 <b>{movie['name']}</b>",
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    parse_mode="HTML"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        )


                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # ADMIN TEKSHIRUVI
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        def is_admin(user_id: int) -> bool:
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            return user_id == ADMIN_ID


                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                user = update.effective_user

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    if not is_admin(user.id):
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            await update.message.reply_text(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        "❌ Sizda admin huquqi yo‘q."
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                )
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        return

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            await update.message.reply_text(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    "👑 <b>ADMIN PANEL</b>\n\n"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "🎬 Kino qo‘shish funksiyasini keyingi bosqichda qo‘shamiz.\n"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    "📊 Statistika\n"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "👥 Foydalanuvchilar\n"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    "📢 Reklama\n"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "📣 Majburiy kanallar",
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    parse_mode="HTML"
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        )


                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # XATOLARNI USHLASH
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        async def error_handler(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            update: object,
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                context: ContextTypes.DEFAULT_TYPE
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                ):
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    logger.error(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "Botda xatolik yuz berdi:",
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    exc_info=context.error
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        )


                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # BOTNI ISHGA TUSHIRISH
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        # =========================================================

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        def main():
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            if not BOT_TOKEN:
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    raise ValueError(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                "BOT_TOKEN topilmadi. "
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "Render Environment Variables orqali BOT_TOKEN qo‘ying."
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    )

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        if not ADMIN_ID:
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                raise ValueError(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            "ADMIN_ID topilmadi. "
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        "Render Environment Variables orqali ADMIN_ID qo‘ying."
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                )

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    init_database()

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        application = Application.builder().token(BOT_TOKEN).build()

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            application.add_handler(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    CommandHandler("start", start)
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        )

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            application.add_handler(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    CommandHandler("admin", admin)
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        )

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            application.add_handler(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    MessageHandler(
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                filters.TEXT & ~filters.COMMAND,
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            find_movie
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    )
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        

                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    if __name__ == "__main__":
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           
