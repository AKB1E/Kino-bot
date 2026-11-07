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
    save_movies_to_db, append_movies_to_db, update_movie_caption_in_db, delete_movie_from_db,
    get_all_user_ids, get_detailed_stats, get_channels_by_type, add_channel_to_db, delete_channel_from_db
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
(
    ADD_CHANNEL_ID, EDIT_CODE, EDIT_NEW_NAME, DEL_MOVIE_CODE, 
    ADD_CODE, ADD_NAME, ADD_MEDIA, DEL_CHANNEL_ID, 
    SERIAL_PART_CODE, SERIAL_PART_MEDIA, BROADCAST_MSG
) = range(11)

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
            ["💎 Premium obunachilar", "⚙️ Sozlamalar"]
        ],
        resize_keyboard=True
    )

def cancel_keyboard():
    return ReplyKeyboardMarkup([["❌ Bekor qilish"]], resize_keyboard=True)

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
            [InlineKeyboardButton("➕ Serial qo'shish", callback_data="movie_add")],
            [InlineKeyboardButton("➕ Serialga qism qo'shish", callback_data="serial_add_part")],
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

    elif text in ("✉️ Xabar yuborish", "🔔 Bildirishnoma"):
        context.user_data.clear()
        await update.message.reply_text(
            "✉️ Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni (matn, rasm yoki video) yuboring:",
            reply_markup=cancel_keyboard()
        )
        return BROADCAST_MSG

    elif text == "💎 Premium obunachilar":
        await update.message.reply_text("💎 Premium obunachilar bazasi va boshqaruvi shu yerda joylashadi.", parse_mode="HTML")

    elif text == "⚙️ Sozlamalar":
        total_users, total_movies, _, _, _, _ = get_detailed_stats(user_id)
        msg = (
            f"⚙️ <b>BOT SOZLAMALARI VA MA'LUMOT</b>\n\n"
            f"• Holat: <b>Faol (Online)</b>\n"
            f"• Ma'lumotlar bazasi: <b>Neon PostgreSQL / SQLite</b>\n"
            f"• Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
            f"• Jami kinolar: <b>{total_movies} ta</b>"
        )
        await update.message.reply_text(msg, parse_mode="HTML")

async def receive_broadcast_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user_ids = get_all_user_ids()
    
    success = 0
    failed = 0
    
    status_msg = await msg.reply_text("⏳ Xabar yuborilmoqda...", reply_markup=admin_reply_keyboard())
    
    for uid in user_ids:
        try:
            if msg.video:
                await context.bot.send_video(chat_id=uid, video=msg.video.file_id, caption=msg.caption, parse_mode="HTML")
            elif msg.photo:
                await context.bot.send_photo(chat_id=uid, photo=msg.photo[-1].file_id, caption=msg.caption, parse_mode="HTML")
            elif msg.document:
                await context.bot.send_document(chat_id=uid, document=msg.document.file_id, caption=msg.caption, parse_mode="HTML")
            else:
                await context.bot.send_message(chat_id=uid, text=msg.text, parse_mode="HTML")
            success += 1
        except Exception:
            failed += 1

    await status_msg.edit_text(
        f"✅ <b>Xabar yuborish yakunlandi!</b>\n\n"
        f"• Muvaffaqiyatli: <b>{success} ta</b>\n"
        f"• Xatolik (bloklaganlar): <b>{failed} ta</b>",
        parse_mode="HTML"
    )
    context.user_data.clear()
    return ConversationHandler.END

async def movie_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    await query.answer()

    if data == "movie_add":
        context.user_data.clear()
        context.user_data["temp_media_list"] = []
        await query.message.reply_text("🔢 <b>Yangi kino/serial kodini yuboring:</b>", parse_mode="HTML", reply_markup=cancel_keyboard())
        return ADD_CODE
    elif data == "serial_add_part":
        context.user_data.clear()
        context.user_data["temp_media_list"] = []
        await query.message.reply_text("🔢 Qism qo'shmoqchi bo'lgan serial yoki kino <b>kodini</b> yuboring:", parse_mode="HTML", reply_markup=cancel_keyboard())
        return SERIAL_PART_CODE
    elif data == "movie_edit":
        await query.message.reply_text("✏️ Tahrirlamoqchi bo'lgan kino **kodini** yuboring:", parse_mode="HTML", reply_markup=cancel_keyboard())
        return EDIT_CODE
    elif data == "movie_del":
        await query.message.reply_text("🗑 O'chirmoqchi bo'lgan kino **kodini** yuboring:", parse_mode="HTML", reply_markup=cancel_keyboard())
        return DEL_MOVIE_CODE
    elif data == "movie_stats":
        _, total_movies, _, _, _, _ = get_detailed_stats(update.effective_user.id)
        await query.message.reply_text(f"📊 Bazadagi jami kinolar soni: <b>{total_movies} ta</b>", parse_mode="HTML")

async def receive_add_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if not code.isdigit():
        await update.message.reply_text("❌ Kod faqat raqam bo'lishi kerak. Qaytadan kiriting:", reply_markup=cancel_keyboard())
        return ADD_CODE
    context.user_data["temp_code"] = code
    await update.message.reply_text("🎬 <b>Kino yoki serial nomini yuboring:</b>", parse_mode="HTML", reply_markup=cancel_keyboard())
    return ADD_NAME

async def receive_add_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    context.user_data["temp_name"] = name
    await update.message.reply_text(
        f"🎬 <b>{name}</b>\n\n"
        "Endi ushbu kino uchun video, rasm yoki fayl yuboring.\n"
        "Tugatgach '✅ Tugatish' ni bosing.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup([["✅ Tugatish", "❌ Bekor qilish"]], resize_keyboard=True)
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
    await msg.reply_text(f"📦 Media qo'shildi: {count} ta.\nYana yuboring yoki '✅ Tugatish' ni bosing.")
    return ADD_MEDIA

async def finish_add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("temp_code")
    name = context.user_data.get("temp_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media yuborilmadi.", reply_markup=admin_reply_keyboard())
        context.user_data.clear()
        return ConversationHandler.END

    save_movies_to_db(code, name, media_list)
    context.user_data.clear()
    await update.message.reply_text(f"✅ <code>{code}</code> kodli kino/serial muvaffaqiyatli saqlandi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def receive_serial_part_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino/serial topilmadi. Qaytadan kodni kiriting:", reply_markup=cancel_keyboard())
        return SERIAL_PART_CODE
    
    context.user_data["serial_code"] = code
    context.user_data["serial_name"] = movies[0]['name']
    context.user_data["temp_media_list"] = []
    
    await update.message.reply_text(
        f"🎬 Topildi: <b>{movies[0]['name']}</b>\n\n"
        "Ushbu serialga qo'shmoqchi bo'lgan yangi qismni (video/fayl) yuboring.\n"
        "Tugatgach '✅ Tugatish' ni bosing.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup([["✅ Tugatish", "❌ Bekor qilish"]], resize_keyboard=True)
    )
    return SERIAL_PART_MEDIA

async def receive_serial_part_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    await msg.reply_text(f"📦 Qism qo'shildi: {count} ta.\nYana qism yuboring yoki '✅ Tugatish' ni bosing.")
    return SERIAL_PART_MEDIA

async def finish_serial_part(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("serial_code")
    name = context.user_data.get("serial_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media qo'shilmadi.", reply_markup=admin_reply_keyboard())
        context.user_data.clear()
        return ConversationHandler.END

    append_movies_to_db(code, name, media_list)
    context.user_data.clear()
    await update.message.reply_text(f"✅ <code>{code}</code> kodli serialga yangi qismlar qo'shildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END

async def receive_edit_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi.", reply_markup=cancel_keyboard())
        return EDIT_CODE
    context.user_data["edit_code"] = code
    await update.message.reply_text(f"🎬 <code>{code}</code> uchun yangi nomni yuboring:", parse_mode="HTML", reply_markup=cancel_keyboard())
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
    context.user_data.clear()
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
            [InlineKeyboardButton("🗑 Kanal o'chirish", callback_data=f"delch_{ch_type}")],
            [InlineKeyboardButton("📊 Kanal statistika", callback_data=f"statch_{ch_type}")],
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
            parse_mode="HTML",
            reply_markup=cancel_keyboard()
        )
        return ADD_CHANNEL_ID

    elif data.startswith("delch_"):
        ch_type = data.split("_")[1]
        context.user_data["target_channel_type"] = ch_type
        await query.message.reply_text(
            "🗑 O'chirmoqchi bo'lgan kanal ID raqamini yuboring (masalan: <code>-100123456789</code>):",
            parse_mode="HTML",
            reply_markup=cancel_keyboard()
        )
        return DEL_CHANNEL_ID

    elif data.startswith("statch_"):
        ch_type = data.split("_")[1]
        channels = get_channels_by_type(ch_type)
        if not channels:
            await query.message.reply_text("❌ Bu turdagi kanallar ulanmagan.")
            return
        
        stat_text = "📊 <b>Kanal statistikalari:</b>\n\n"
        for c in channels:
            try:
                count = await context.bot.get_chat_member_count(chat_id=c['channel_id'])
                stat_text += f"• <b>{c['channel_name']}</b>: {count} ta obunachi\n"
            except Exception as e:
                stat_text += f"• <b>{c['channel_name']}</b>: Obunachilarni aniqlab bo'lmadi ({e})\n"
        
        await query.message.reply_text(stat_text, parse_mode="HTML")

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

async def receive_delete_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ch_id = update.message.text.strip()
    delete_channel_from_db(ch_id)
    await update.message.reply_text(f"✅ <code>{ch_id}</code> ID raqamli kanal bazadan o'chirildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    context.user_data.clear()
    return ConversationHandler.END

async def cancel_conversation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("❌ Amal bekor qilindi.", reply_markup=admin_reply_keyboard())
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
    application.add_handler(CallbackQueryHandler(channel_settings_callback, pattern="^(ch_|back_to_channels|addch_|delch_|statch_|refresh_stats)"))
    application.add_handler(CallbackQueryHandler(lambda u, c: u.callback_query.answer(), pattern="^check_subscription$"))

    common_fallbacks = [
        CommandHandler("cancel", cancel_conversation),
        MessageHandler(filters.Regex("^❌ Bekor qilish$"), cancel_conversation),
        CommandHandler("start", start),
        MessageHandler(filters.Regex("^(📊 Statistika|🎬 Kino sozlamalari|📡 Kanal sozlamalari|👑 Admin sozlamalari|✉️ Xabar yuborish|🔔 Bildirishnoma|💎 Premium obunachilar|⚙️ Sozlamalar)$"), lambda u, c: (admin_menu_handler(u, c), ConversationHandler.END)[1])
    ]

    menu_filter = ~filters.Regex("^(📊 Statistika|🎬 Kino sozlamalari|📡 Kanal sozlamalari|👑 Admin sozlamalari|✉️ Xabar yuborish|🔔 Bildirishnoma|💎 Premium obunachilar|⚙️ Sozlamalar|❌ Bekor qilish)$")

    movie_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(movie_settings_callback, pattern="^(movie_add|movie_edit|movie_del|movie_stats)$")],
        states={
            ADD_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_add_code)],
            ADD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_add_name)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.Regex("^✅ Tugatish$"), finish_add_movie),
                MessageHandler(filters.ALL & ~filters.COMMAND, receive_add_media)
            ],
            EDIT_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_edit_code)],
            EDIT_NEW_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_new_name)],
            DEL_MOVIE_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_delete_code)]
        },
        fallbacks=common_fallbacks,
        per_message=False
    )
    application.add_handler(movie_conv)

    serial_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(movie_settings_callback, pattern="^serial_add_part$")],
        states={
            SERIAL_PART_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_serial_part_code)],
            SERIAL_PART_MEDIA: [
                CommandHandler("tugatish", finish_serial_part),
                MessageHandler(filters.Regex("^✅ Tugatish$"), finish_serial_part),
                MessageHandler(filters.ALL & ~filters.COMMAND, receive_serial_part_media)
            ]
        },
        fallbacks=common_fallbacks,
        per_message=False
    )
    application.add_handler(serial_conv)

    add_channel_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(channel_settings_callback, pattern="^addch_")],
        states={
            ADD_CHANNEL_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_new_channel)]
        },
        fallbacks=common_fallbacks,
        per_message=False
    )
    application.add_handler(add_channel_conv)

    del_channel_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(channel_settings_callback, pattern="^delch_")],
        states={
            DEL_CHANNEL_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND & menu_filter, receive_delete_channel)]
        },
        fallbacks=common_fallbacks,
        per_message=False
    )
    application.add_handler(del_channel_conv)

    broadcast_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.TEXT & ~filters.COMMAND & filters.Regex("^(✉️ Xabar yuborish|🔔 Bildirishnoma)$"), admin_menu_handler)],
        states={
            BROADCAST_MSG: [
                MessageHandler(filters.ALL & ~filters.COMMAND, receive_broadcast_message)
            ]
        },
        fallbacks=common_fallbacks,
        per_message=False
    )
    application.add_handler(broadcast_conv)

    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.Regex("^(📊 Statistika|🎬 Kino sozlamalari|📡 Kanal sozlamalari|👑 Admin sozlamalari|💎 Premium obunachilar|⚙️ Sozlamalar)$"), admin_menu_handler))
    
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
    
