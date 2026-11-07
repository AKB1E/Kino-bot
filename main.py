import os
import logging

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

from config import BOT_TOKEN, ADMIN_ID
from database import (
    init_database, save_user, get_movies, get_top_movies,
    save_movies_to_db, update_movie_caption_in_db, delete_movie_from_db,
    get_all_user_ids, get_detailed_stats, get_channels_by_type, add_channel_to_db
)

PORT = int(os.getenv("PORT", "10000"))
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_PATH = "/telegram"

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Conversation States
ADD_CHANNEL_ID, EDIT_CODE, EDIT_NEW_NAME, DEL_MOVIE_CODE, ADD_CODE, ADD_NAME, ADD_MEDIA = range(7)

def is_admin(user_id):
    return str(user_id) == str(ADMIN_ID)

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
            ["📊 Statistika", "🎬 Kino sozlamalari"],
            ["📡 Kanal sozlamalari", "👑 Admin sozlamalari"],
            ["✉️ Xabar yuborish", "🔔 Bildirishnoma"],
            ["⚙️ Sozlamalar"]
        ],
        resize_keyboard=True
    )

async def check_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    channels = get_channels_by_type('sub') + get_channels_by_type('request')

    if not channels:
        return True

    not_joined = []
    for ch in channels:
        channel_id = ch['channel_id']
        try:
            member = await context.bot.get_chat_member(chat_id=channel_id, user_id=user.id)
            if member.status in ("left", "kicked"):
                not_joined.append(ch)
        except Exception as e:
            logger.warning(f"Kanal tekshirish xatosi {channel_id}: {e}")

    if not_joined:
        buttons = []
        for ch in not_joined:
            clean = ch['channel_id'].replace("@", "")
            ch_name = ch['channel_name'] or ch['channel_id']
            if clean.startswith("-100"):
                buttons.append([InlineKeyboardButton(f"📢 {ch_name}", url=f"https://t.me/{clean[4:]}")])
            else:
                buttons.append([InlineKeyboardButton(f"📢 {ch_name}", url=f"https://t.me/{clean}")])

        buttons.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_subscription")])

        text = "📢 <b>Botdan foydalanish uchun quyidagi kanallarga a’zo bo‘ling:</b>"
        reply_markup = InlineKeyboardMarkup(buttons)

        if update.message:
            await update.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
        elif update.callback_query:
            await update.callback_query.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)

        return False

    return True

async def channel_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    caption = msg.caption or msg.text or ""
    caption = caption.strip()

    if "|" in caption:
        try:
            parts = caption.split("|", 1)
            code = parts[0].strip()
            name_and_desc = parts[1].strip()

            file_id, media_type = "", "text"
            if msg.video:
                file_id, media_type = msg.video.file_id, "video"
            elif msg.photo:
                file_id, media_type = msg.photo[-1].file_id, "photo"
            elif msg.document:
                file_id, media_type = msg.document.file_id, "document"

            media_list = [{
                "file_id": file_id,
                "type": media_type,
                "caption": name_and_desc
            }]

            save_movies_to_db(code, name_and_desc, media_list)
            logger.info(f"Kanalga tashlangan kino avtomatik saqlandi: Kod - {code}")
        except Exception as e:
            logger.error(f"Kanal postini o'qishda xatolik: {e}")

async def send_movies_to_user(update: Update, context: ContextTypes.DEFAULT_TYPE, movies):
    bot_username = (await context.bot.get_me()).username
    
    for m in movies:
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
            "👑 <b>Admin paneliga xush kelibsiz!</b>\nBo'limni tanlang 👇",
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

async def admin_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    user_id = update.effective_user.id

    if not is_admin(user_id):
        return

    if text == "📊 Statistika":
        total_users, total_movies, ref_count, today_users, week_users, month_users = get_detailed_stats(user_id)
        msg = (
            f"📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
            f"🎬 Bazadagi kinolar: <b>{total_movies} ta</b>\n\n"
            f"📈 <b>Qo'shilishlar:</b>\n"
            f"• Bugun: <b>+{today_users} ta</b>\n"
            f"• 7 kun: <b>+{week_users} ta</b>\n"
            f"• 30 kun: <b>+{month_users} ta</b>"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Yangilash", callback_data="refresh_stats")]
        ])
        await update.message.reply_text(msg, parse_mode="HTML", reply_markup=keyboard)

    elif text == "🎬 Kino sozlamalari":
        msg = (
            "🎬 <b>KINO SOZLAMALARI</b>\n\n"
            "Bu bo'limda siz kinolarni qo'shishingiz, tahrirlashingiz yoki o'chirishingiz mumkin:"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Kino qo'shish", callback_data="movie_add")],
            [InlineKeyboardButton("✏️ Tavsifni tahrirlash", callback_data="movie_edit")],
            [InlineKeyboardButton("🗑 Kontent o'chirish", callback_data="movie_del")],
            [InlineKeyboardButton("📊 Kontent statistika", callback_data="movie_stats")]
        ])
        await update.message.reply_text(msg, parse_mode="HTML", reply_markup=keyboard)

    elif text == "📡 Kanal sozlamalari":
        msg = (
            "📡 <b>KANAL SOZLAMALARI</b>\n\n"
            "Bu bo'limda siz baza kanal, majburiy obuna va zayafka kanallarni boshqarasiz:"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📦 Baza kanal", callback_data="ch_base")],
            [InlineKeyboardButton("🔒 Majburiy obuna kanal", callback_data="ch_sub")],
            [InlineKeyboardButton("📥 Zayafka kanal", callback_data="ch_request")]
        ])
        await update.message.reply_text(msg, parse_mode="HTML", reply_markup=keyboard)

    elif text == "👑 Admin sozlamalari":
        await update.message.reply_text(f"👑 Asosiy admin ID: <code>{ADMIN_ID}</code>", parse_mode="HTML")

    elif text == "⚙️ Sozlamalar":
        await update.message.reply_text("⚙️ Bot sozlamalari to'liq ish holatida.", parse_mode="HTML")

async def movie_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    await query.answer()

    if data == "movie_add":
        context.user_data.clear()
        context.user_data["temp_media_list"] = []
        await query.message.reply_text("🔢 <b>Yangi kino kodini yuboring:</b>", parse_mode="HTML")
        return ADD_CODE
    elif data == "movie_edit":
        await query.message.reply_text("✏️ Tahrirlamoqchi bo'lgan kino **kodini** yuboring:", parse_mode="HTML")
        return EDIT_CODE
    elif data == "movie_del":
        await query.message.reply_text("🗑 O'chirmoqchi bo'lgan kino **kodini** yuboring:", parse_mode="HTML")
        return DEL_MOVIE_CODE
    elif data == "movie_stats":
        _, total_movies, _, _, _, _ = get_detailed_stats(update.effective_user.id)
        await query.message.reply_text(f"📊 Bazadagi jami kinolar soni: <b>{total_movies} ta</b>", parse_mode="HTML")

async def receive_add_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if not code.isdigit():
        await update.message.reply_text("❌ Kod faqat raqam bo'lishi kerak. Qaytadan kiriting:")
        return ADD_CODE
    context.user_data["temp_code"] = code
    await update.message.reply_text("🎬 <b>Kino nomini yuboring:</b>", parse_mode="HTML")
    return ADD_NAME

async def receive_add_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    context.user_data["temp_name"] = name
    await update.message.reply_text(
        f"🎬 <b>{name}</b>\n\n"
        "Endi ushbu kino uchun video, rasm yoki fayl yuboring.\n"
        "Tugatgach /tugatish deb yozing.",
        parse_mode="HTML"
    )
    return ADD_MEDIA

async def receive_add_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    await msg.reply_text(f"📦 Media qo'shildi: {count} ta.\nYana yuboring yoki /tugatish yozing.")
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
    context.user_data.clear()
    await update.message.reply_text(f"✅ <code>{code}</code> kodli kino muvaffaqiyatli saqlandi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def receive_edit_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi.")
        return EDIT_CODE
    context.user_data["edit_code"] = code
    await update.message.reply_text(f"🎬 <code>{code}</code> uchun yangi nomni yuboring:", parse_mode="HTML")
    return EDIT_NEW_NAME

async def receive_new_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()
    code = context.user_data.get("edit_code")
    update_movie_caption_in_db(code, new_name)
    await update.message.reply_text(f"✅ <code>{code}</code> tahrirlandi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    context.user_data.clear()
    return ConversationHandler.END

async def receive_delete_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    delete_movie_from_db(code)
    await update.message.reply_text(f"✅ <code>{code}</code> o'chirildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def channel_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    await query.answer()

    if data.startswith("ch_"):
        ch_type = data.split("_")[1]
        channels = get_channels_by_type(ch_type)
        
        type_names = {
            "base": "Baza kanal (Kontent ombori)",
            "sub": "Majburiy obuna kanal",
            "request": "Zayafka (so'rovnomali) kanal"
        }

        msg = f"📂 <b>{type_names.get(ch_type, 'Kanal')}</b>\n\nUlangan kanallar:\n"
        if channels:
            for c in channels:
                msg += f"• {c['channel_name']} (<code>{c['channel_id']}</code>)\n"
        else:
            msg += "<i>Hozircha kanallar ulanmagan.</i>\n"

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Kanal qo'shish", callback_data=f"addch_{ch_type}")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="back_to_channels")]
        ])
        await query.message.edit_text(msg, parse_mode="HTML", reply_markup=keyboard)

    elif data == "back_to_channels":
        msg = "📡 <b>KANAL SOZLAMALARI</b>\n\nKerakli kanal turini tanlang:"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📦 Baza kanal", callback_data="ch_base")],
            [InlineKeyboardButton("🔒 Majburiy obuna kanal", callback_data="ch_sub")],
            [InlineKeyboardButton("📥 Zayafka kanal", callback_data="ch_request")]
        ])
        await query.message.edit_text(msg, parse_mode="HTML", reply_markup=keyboard)

    elif data.startswith("addch_"):
        ch_type = data.split("_")[1]
        context.user_data["target_channel_type"] = ch_type
        await query.message.reply_text(
            "✍️ Iltimos, kanal ID yoki username raqamini yuboring (masalan: <code>-100123456789</code> yoki <code>@kanal_username</code>):",
            parse_mode="HTML"
        )
        return ADD_CHANNEL_ID

async def receive_new_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ch_id = update.message.text.strip()
    ch_type = context.user_data.get("target_channel_type", "sub")
    
    try:
        chat = await context.bot.get_chat(ch_id)
        ch_name = chat.title or ch_id
        add_channel_to_db(ch_type, str(ch_id), ch_name)
        await update.message.reply_text(f"✅ Kanal muvaffaqiyatli qo'shildi: <b>{ch_name}</b>", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    except Exception as e:
        await update.message.reply_text(f"❌ Xatolik: Bot kanalga admin qilinganligini va ID to'g'riligini tekshiring.\n{e}", reply_markup=admin_reply_keyboard())
    
    context.user_data.clear()
    return ConversationHandler.END

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    save_user(user)

    if not await check_subscription(update, context):
        return

    text = update.message.text.strip()

    if text == "📊 Statistika":
        total_users, total_movies, ref_count, today_users, week_users, month_users = get_detailed_stats(user.id)
        msg = (
            f"📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
            f"🎬 Bazadagi kinolar: <b>{total_movies} ta</b>\n"
            f"👥 Siz taklif qilgan do'stlar: <b>{ref_count} ta</b>\n\n"
            f"📈 <b>Qo'shilishlar:</b>\n"
            f"• Bugun: <b>+{today_users} ta</b>\n"
            f"• 7 kun: <b>+{week_users} ta</b>\n"
            f"• 30 kun: <b>+{month_users} ta</b>"
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    elif text == "🔗 Taklif havolasi":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start={user.id}"
        await update.message.reply_text(
            f"🔗 <b>Sizning shaxsiy taklif havolangiz:</b>\n\n<code>{ref_link}</code>",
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
        await update.message.reply_text("❓ Kinoni topish uchun uning kodini yuboring.", parse_mode="HTML")
        return

    movies = get_movies(text)
    if not movies:
        await update.message.reply_text("❌ <b>Bunday kodli kino topilmadi.</b>", parse_mode="HTML")
        return

    await send_movies_to_user(update, context, movies)

def main():
    init_database()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(channel_settings_callback, pattern="^(ch_|back_to_channels|addch_|refresh_stats)"))
    application.add_handler(CallbackQueryHandler(lambda u, c: u.callback_query.answer(), pattern="^check_subscription$"))

    # 1. 📢 BARCHA CONVERSATION HANDLERLAR BIRINCHI NAVBATDA TURISHI SHART!
    movie_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(movie_settings_callback, pattern="^(movie_add|movie_edit|movie_del|movie_stats)$")],
        states={
            ADD_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_add_code)],
            ADD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_add_name)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.ALL & ~filters.COMMAND, receive_add_media)
            ],
            EDIT_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_edit_code)],
            EDIT_NEW_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_new_name)],
            DEL_MOVIE_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_delete_code)]
        },
        fallbacks=[
            CommandHandler("cancel", lambda u, c: ConversationHandler.END),
            MessageHandler(filters.Regex("^❌ Bekor qilish$"), lambda u, c: ConversationHandler.END)
        ]
    )
    application.add_handler(movie_conv)

    add_channel_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(channel_settings_callback, pattern="^addch_")],
        states={
            ADD_CHANNEL_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_new_channel)]
        },
        fallbacks=[
            CommandHandler("cancel", lambda u, c: ConversationHandler.END),
            MessageHandler(filters.Regex("^❌ Bekor qilish$"), lambda u, c: ConversationHandler.END)
        ]
    )
    application.add_handler(add_channel_conv)

    # 2. Kanal postlarini avtomatik o'qish handler'i
    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    # 3. Admin klaviatura menyulari
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.Regex("^(📊 Statistika|🎬 Kino sozlamalari|📡 Kanal sozlamalari|👑 Admin sozlamalari|⚙️ Sozlamalar)$"), admin_menu_handler))
    
    # 4. Eng oxirida oddiy foydalanuvchi kino qidirishi uchun yozilgan handler
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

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
    
