import os
import re
import html
import time
import asyncio
import logging
import json
import signal
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

from config import BOT_TOKEN, ADMIN_ID
from database import (
    init_database, save_user, get_movies, get_top_movies,
    save_movies_to_db, append_movies_to_db, update_movie_caption_in_db, delete_movie_from_db,
    get_all_user_ids, get_detailed_stats, get_channels_by_type, add_channel_to_db,
    delete_channel_by_id, add_join_request, has_join_request,
    get_admin_ids, get_admins, add_admin_to_db, remove_admin_from_db,
    get_user_by_id, get_user_by_username,
)

PORT = int(os.getenv("PORT", "10000"))

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

UZ_TZ = timezone(timedelta(hours=5))

# Ish rejimi: "polling" (standart) yoki "webhook".  Render -> Environment -> BOT_MODE
BOT_MODE = os.getenv("BOT_MODE", "polling").strip().lower()
WEBHOOK_PATH = "/telegram"
SUB_CACHE_SECONDS = 120  # obuna tekshiruvi natijasi shuncha soniya eslab qolinadi

ADMIN_ID_INT = int(str(ADMIN_ID).strip())
END = ConversationHandler.END

# ----------------------------------------------------------------------------
# Suhbat holatlari (BITTA ConversationHandler ichida)
# ----------------------------------------------------------------------------
(
    ADD_CODE, ADD_NAME, ADD_MEDIA,
    SERIAL_PART_CODE, SERIAL_PART_MEDIA,
    EDIT_CODE, EDIT_NEW_NAME,
    DEL_MOVIE_CODE,
    ADD_CHANNEL_ID,
    BROADCAST_MSG,
    ADD_ADMIN_ID,
) = range(11)

# ----------------------------------------------------------------------------
# Tugma matnlari
# ----------------------------------------------------------------------------
BTN_STATS = "📊 Statistika"
BTN_MOVIES = "🎬 Kino sozlamalari"
BTN_CHANNELS = "📡 Kanal sozlamalari"
BTN_ADMINS = "👑 Admin sozlamalari"
BTN_BROADCAST = "✉️ Xabar yuborish"
BTN_NOTIFY = "🔔 Bildirishnoma"
BTN_PREMIUM = "💎 Premium obunachilar"
BTN_SETTINGS = "⚙️ Sozlamalar"
BTN_CANCEL = "❌ Bekor qilish"
BTN_FINISH = "✅ Tugatish"

BTN_TOP = "🔥 Top Kinolar"
BTN_REF = "🔗 Taklif havolasi"
BTN_HELP = "❓ Yordam"

ADMIN_MENU = [BTN_STATS, BTN_MOVIES, BTN_CHANNELS, BTN_ADMINS,
              BTN_BROADCAST, BTN_NOTIFY, BTN_PREMIUM, BTN_SETTINGS]


def rx(buttons):
    return "^(" + "|".join(re.escape(b) for b in buttons) + ")$"


# ----------------------------------------------------------------------------
# Filtrlar
# ----------------------------------------------------------------------------


class AdminFilter(filters.MessageFilter):
    """Asosiy admin + bazadagi qo'shimcha adminlar (ro'yxat o'zgarsa darrov yangilanadi)."""

    def filter(self, message):
        return bool(message.from_user) and is_admin(message.from_user.id)


ADMIN_FILTER = AdminFilter()
ADMIN_MENU_RE = filters.Regex(rx(ADMIN_MENU))
CONTROL_RE = filters.Regex(rx(ADMIN_MENU + [BTN_CANCEL, BTN_FINISH]))

# Suhbat ichida matn qabul qilish: menyu/bekor/tugatish tugmalari "ma'lumot" bo'lib ketmasin
TEXT_INPUT = filters.TEXT & ~filters.COMMAND & ~CONTROL_RE
# Media qabul qilish (video, rasm, fayl yoki matn)
MEDIA_INPUT = ~filters.COMMAND & ~CONTROL_RE & (
    filters.TEXT | filters.VIDEO | filters.PHOTO | filters.Document.ALL
)
# Xabar yuborish: istalgan turdagi xabar, lekin boshqaruv tugmalari emas
BROADCAST_INPUT = ~filters.COMMAND & ~CONTROL_RE


# ----------------------------------------------------------------------------
# Yordamchilar
# ----------------------------------------------------------------------------
EXTRA_ADMINS = set()  # bazadagi qo'shimcha adminlar (main() da yuklanadi)


def is_owner(user_id):
    """Asosiy admin (ADMIN_ID) — adminlarni faqat u boshqaradi."""
    try:
        return int(user_id) == ADMIN_ID_INT
    except (TypeError, ValueError):
        return False


def is_admin(user_id):
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid == ADMIN_ID_INT or uid in EXTRA_ADMINS


def esc(text):
    return html.escape(str(text or ""), quote=False)


def chat_ref(channel_id):
    cid = str(channel_id).strip()
    if cid.lstrip("-").isdigit():
        return int(cid)
    return cid


FLOW_KEYS = ("temp_code", "temp_name", "temp_media_list",
             "serial_code", "serial_name", "edit_code", "target_channel_type")


def reset_flow(context):
    for k in FLOW_KEYS:
        context.user_data.pop(k, None)


async def say(update: Update, context: ContextTypes.DEFAULT_TYPE, text, **kwargs):
    """Callback tugmalardan keyin ham, oddiy xabardan keyin ham ishlaydi."""
    return await context.bot.send_message(chat_id=update.effective_chat.id, text=text, **kwargs)


async def safe_edit(query, text, **kwargs):
    try:
        await query.edit_message_text(text, **kwargs)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


def main_user_keyboard():
    return ReplyKeyboardMarkup(
        [[BTN_TOP, BTN_REF], [BTN_STATS, BTN_HELP]],
        resize_keyboard=True,
    )


def admin_reply_keyboard():
    return ReplyKeyboardMarkup(
        [
            [BTN_STATS, BTN_MOVIES],
            [BTN_CHANNELS, BTN_ADMINS],
            [BTN_BROADCAST, BTN_NOTIFY],
            [BTN_PREMIUM, BTN_SETTINGS],
        ],
        resize_keyboard=True,
    )


def cancel_keyboard():
    return ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True)


def finish_keyboard():
    return ReplyKeyboardMarkup([[BTN_FINISH, BTN_CANCEL]], resize_keyboard=True)


def extract_media(msg):
    caption = (msg.caption or "").strip()
    if msg.video:
        return {"file_id": msg.video.file_id, "type": "video", "caption": caption}
    if msg.photo:
        return {"file_id": msg.photo[-1].file_id, "type": "photo", "caption": caption}
    if msg.document:
        return {"file_id": msg.document.file_id, "type": "document", "caption": caption}
    if msg.text:
        return {"file_id": "", "type": "text", "caption": msg.text.strip()}
    return None


# ----------------------------------------------------------------------------
# Majburiy obuna
# ----------------------------------------------------------------------------
def channel_url(ch):
    link = (ch.get("invite_link") or "").strip()
    if link:
        return link
    cid = str(ch["channel_id"]).strip()
    if cid.startswith("@"):
        return f"https://t.me/{cid[1:]}"
    if cid.startswith("-100"):
        return f"https://t.me/c/{cid[4:]}"
    return f"https://t.me/{cid}"


async def get_not_joined(context: ContextTypes.DEFAULT_TYPE, user_id):
    channels = get_channels_by_type("sub") + get_channels_by_type("request")
    not_joined = []
    for ch in channels:
        try:
            member = await context.bot.get_chat_member(chat_id=chat_ref(ch["channel_id"]), user_id=user_id)
            joined = member.status in ("member", "administrator", "creator") or (
                member.status == "restricted" and getattr(member, "is_member", False)
            )
        except TelegramError as e:
            # Bot kanalda admin emas / kanal topilmadi — foydalanuvchini bloklamaymiz
            logger.warning(f"Kanal tekshirish xatosi {ch['channel_id']}: {e}")
            continue

        if not joined and ch["channel_type"] == "request" and has_join_request(user_id, ch["channel_id"]):
            joined = True  # zayafka yuborgan bo'lsa yetarli

        if not joined:
            not_joined.append(ch)
    return not_joined


async def check_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE, pending=None):
    user = update.effective_user
    if is_admin(user.id):
        return True

    now = time.time()
    if context.user_data.get("sub_ok_until", 0) > now:
        return True

    not_joined = await get_not_joined(context, user.id)
    if not not_joined:
        context.user_data["sub_ok_until"] = now + SUB_CACHE_SECONDS
        return True

    buttons = []
    for ch in not_joined:
        ch_name = ch["channel_name"] or ch["channel_id"]
        buttons.append([InlineKeyboardButton(f"📢 {ch_name}", url=channel_url(ch))])

    cb = "check_sub"
    if pending and len(str(pending)) <= 40:
        cb = f"check_sub:{pending}"
    buttons.append([InlineKeyboardButton("✅ Tekshirish", callback_data=cb)])

    await say(
        update, context,
        "📢 <b>Botdan foydalanish uchun quyidagi kanallarga a’zo bo‘ling:</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return False


async def check_sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    pending = query.data.split(":", 1)[1] if ":" in query.data else None

    not_joined = await get_not_joined(context, query.from_user.id)
    if not_joined:
        await query.answer("❌ Hali hamma kanallarga a’zo bo‘lmadingiz!", show_alert=True)
        return

    context.user_data["sub_ok_until"] = time.time() + SUB_CACHE_SECONDS
    await query.answer("✅ Rahmat!")
    try:
        await query.message.delete()
    except TelegramError:
        pass

    if pending:
        movies = get_movies(pending)
        if movies:
            await send_movies_to_user(update, context, movies)
            return
    await say(update, context, "✅ Endi kino <b>kodini</b> yuboring 👇", parse_mode="HTML")


async def join_request_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    req = update.chat_join_request
    if not req:
        return
    ids = [str(req.chat.id)]
    if req.chat.username:
        ids.append("@" + req.chat.username)
    try:
        add_join_request(req.from_user.id, ids)
    except Exception as e:
        logger.error(f"Zayafkani saqlashda xato: {e}")


# ----------------------------------------------------------------------------
# Baza kanaldan avtomatik kino saqlash:  "123 | Kino nomi"
# ----------------------------------------------------------------------------
async def channel_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    ids = {str(msg.chat.id)}
    if msg.chat.username:
        ids.add(("@" + msg.chat.username).lower())
    base_ids = {str(b["channel_id"]).lower() for b in get_channels_by_type("base")}
    if not (ids & base_ids):
        return  # faqat "Baza kanal" sifatida ulangan kanaldagi postlar

    caption = (msg.caption or msg.text or "").strip()
    if "|" not in caption:
        return

    code, rest = [p.strip() for p in caption.split("|", 1)]
    if not code.isdigit() or not rest:
        return

    item = extract_media(msg)
    if not item:
        return
    item["caption"] = rest
    name = rest.splitlines()[0][:100]

    try:
        append_movies_to_db(code, name, [item])  # bir xil kod — serialning keyingi qismi
        logger.info(f"Baza kanaldan saqlandi: kod {code}")
    except Exception as e:
        logger.error(f"Kanal postini saqlashda xatolik: {e}")


# ----------------------------------------------------------------------------
# Kinoni foydalanuvchiga yuborish
# ----------------------------------------------------------------------------
async def send_movies_to_user(update: Update, context: ContextTypes.DEFAULT_TYPE, movies):
    chat_id = update.effective_chat.id
    bot_username = (await context.bot.get_me()).username

    for idx, m in enumerate(movies):
        m_type = m["media_type"]
        f_id = m["file_id"]

        extra = (
            f"\n\n🎬 <b>Nomi:</b> {esc(m['name'])}\n"
            f"🔢 <b>Kodi:</b> <code>{esc(m['code'])}</code>\n"
            f"👁 <b>Ko'rildi:</b> {m['views']} marta\n"
            f"🤖 <b>Botimiz:</b> @{bot_username}"
        )
        raw = (m["caption"] or "").strip()
        original = esc(raw[: (3500 if m_type == "text" else 600)])  # caption limiti 1024
        full_caption = (original + extra) if original else extra.lstrip("\n")

        try:
            if m_type == "video":
                await context.bot.send_video(chat_id=chat_id, video=f_id, caption=full_caption, parse_mode="HTML")
            elif m_type == "photo":
                await context.bot.send_photo(chat_id=chat_id, photo=f_id, caption=full_caption, parse_mode="HTML")
            elif m_type == "document":
                await context.bot.send_document(chat_id=chat_id, document=f_id, caption=full_caption, parse_mode="HTML")
            else:
                await context.bot.send_message(chat_id=chat_id, text=full_caption, parse_mode="HTML")
        except TelegramError as e:
            logger.error(f"Kino yuborishda xato (kod {m['code']}): {e}")
            await context.bot.send_message(chat_id=chat_id, text="⚠️ Fayllardan birini yuborib bo'lmadi.")

        if idx < len(movies) - 1:
            await asyncio.sleep(0.3)


# ----------------------------------------------------------------------------
# /start
# ----------------------------------------------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    referrer_id = 0

    if context.args:
        arg = context.args[0].strip()
        if get_movies(arg, count_view=False):
            save_user(user)
            context.user_data["saved"] = True
            if not await check_subscription(update, context, pending=arg):
                return
            await send_movies_to_user(update, context, get_movies(arg))
            return
        elif arg.isdigit() and int(arg) != user.id:
            referrer_id = int(arg)

    save_user(user, referrer_id)
    context.user_data["saved"] = True

    if not await check_subscription(update, context):
        return

    if is_admin(user.id):
        await update.message.reply_text(
            "👑 <b>Admin paneliga xush kelibsiz!</b>\nBo'limni tanlang 👇",
            parse_mode="HTML",
            reply_markup=admin_reply_keyboard(),
        )
    else:
        await update.message.reply_text(
            f"🎬 <b>Xush kelibsiz, {esc(user.first_name)}!</b>\n\n"
            "🔢 Kino <b>kodini</b> (raqamini) yuboring, men sizga kinoni topib beraman.",
            parse_mode="HTML",
            reply_markup=main_user_keyboard(),
        )


# ----------------------------------------------------------------------------
# ADMIN MENYU (reply tugmalar)
# ----------------------------------------------------------------------------
def build_admin_stats(user_id):
    total_users, total_movies, _, today_users, week_users, month_users = get_detailed_stats(user_id)
    now = datetime.now(UZ_TZ).strftime("%H:%M:%S")
    return (
        f"📊 <b>BOT STATISTIKASI</b>\n\n"
        f"👥 Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
        f"🎬 Bazadagi kinolar: <b>{total_movies} ta</b>\n\n"
        f"📈 <b>Qo'shilishlar:</b>\n"
        f"• Bugun: <b>+{today_users} ta</b>\n"
        f"• 7 kun: <b>+{week_users} ta</b>\n"
        f"• 30 kun: <b>+{month_users} ta</b>\n\n"
        f"🕐 Yangilandi: {now}"
    )


def movies_menu_markup():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Kino qo'shish", callback_data="movie_add")],
        [InlineKeyboardButton("➕ Serial qo'shish", callback_data="serial_add")],
        [InlineKeyboardButton("➕ Serialga qism qo'shish", callback_data="serial_add_part")],
        [InlineKeyboardButton("✏️ Nomini tahrirlash", callback_data="movie_edit")],
        [InlineKeyboardButton("🗑 Kontent o'chirish", callback_data="movie_del")],
        [InlineKeyboardButton("📊 Kontent statistika", callback_data="movie_stats")],
    ])


def channels_menu_markup():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Baza kanal", callback_data="ch_base")],
        [InlineKeyboardButton("🔒 Majburiy obuna kanal", callback_data="ch_sub")],
        [InlineKeyboardButton("📥 Zayafka kanal", callback_data="ch_request")],
    ])


async def admin_menu_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin menyu tugmasi bosilganda: avvalgi jarayon to'xtaydi, yangi bo'lim ochiladi."""
    reset_flow(context)
    text = update.message.text.strip()
    user_id = update.effective_user.id

    if text in (BTN_BROADCAST, BTN_NOTIFY):
        await update.message.reply_text(
            "✉️ Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni (matn, rasm, video yoki fayl) yuboring:",
            reply_markup=cancel_keyboard(),
        )
        return BROADCAST_MSG

    if text == BTN_STATS:
        await update.message.reply_text(
            build_admin_stats(user_id), parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Yangilash", callback_data="refresh_stats")]]),
        )
    elif text == BTN_MOVIES:
        await update.message.reply_text(
            "🎬 <b>KINO SOZLAMALARI</b>\n\nBu bo'limda siz kinolarni qo'shishingiz, tahrirlashingiz yoki o'chirishingiz mumkin:",
            parse_mode="HTML", reply_markup=movies_menu_markup(),
        )
    elif text == BTN_CHANNELS:
        await update.message.reply_text(
            "📡 <b>KANAL SOZLAMALARI</b>\n\nBu bo'limda siz baza kanal, majburiy obuna va zayafka kanallarni boshqarasiz:",
            parse_mode="HTML", reply_markup=channels_menu_markup(),
        )
    elif text == BTN_ADMINS:
        await update.message.reply_text(
            admins_menu_text(), parse_mode="HTML",
            reply_markup=admins_menu_markup(is_owner(user_id)),
        )
    elif text == BTN_PREMIUM:
        await update.message.reply_text("💎 Premium obunachilar bazasi va boshqaruvi shu yerda joylashadi.")
    elif text == BTN_SETTINGS:
        total_users, total_movies, _, _, _, _ = get_detailed_stats(user_id)
        await update.message.reply_text(
            f"⚙️ <b>BOT SOZLAMALARI VA MA'LUMOT</b>\n\n"
            f"• Holat: <b>Faol (Online)</b>\n"
            f"• Ma'lumotlar bazasi: <b>Neon PostgreSQL</b>\n"
            f"• Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
            f"• Jami kinolar: <b>{total_movies} ta</b>",
            parse_mode="HTML",
        )
    return END


# ----------------------------------------------------------------------------
# Xabar yuborish (fon rejimida — bot qotib qolmaydi)
# ----------------------------------------------------------------------------
async def run_broadcast(bot, from_chat_id, message_id, user_ids, status_msg):
    success = failed = 0
    total = len(user_ids)

    for i, uid in enumerate(user_ids, 1):
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=from_chat_id, message_id=message_id)
            success += 1
        except RetryAfter as e:
            delay = e.retry_after
            delay = delay.total_seconds() if hasattr(delay, "total_seconds") else delay
            await asyncio.sleep(delay + 1)
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=from_chat_id, message_id=message_id)
                success += 1
            except Exception:
                failed += 1
        except Exception:
            failed += 1  # bloklaganlar va h.k.

        await asyncio.sleep(0.05)  # Telegram limiti (~30 xabar/soniya)

        if i % 200 == 0:
            try:
                await status_msg.edit_text(f"⏳ Yuborilmoqda... {i}/{total}")
            except TelegramError:
                pass

    try:
        await status_msg.edit_text(
            f"✅ <b>Xabar yuborish yakunlandi!</b>\n\n"
            f"• Muvaffaqiyatli: <b>{success} ta</b>\n"
            f"• Xatolik (bloklaganlar): <b>{failed} ta</b>",
            parse_mode="HTML",
        )
    except TelegramError:
        pass


async def receive_broadcast_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user_ids = get_all_user_ids()
    status_msg = await msg.reply_text(
        f"⏳ Xabar yuborish boshlandi ({len(user_ids)} ta foydalanuvchi)...",
        reply_markup=admin_reply_keyboard(),
    )
    context.application.create_task(
        run_broadcast(context.bot, update.effective_chat.id, msg.message_id, user_ids, status_msg),
        update=update,
    )
    reset_flow(context)
    return END


# ----------------------------------------------------------------------------
# KINO sozlamalari (inline tugmalar) — suhbat kirish nuqtasi
# ----------------------------------------------------------------------------
async def movie_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return END
    await query.answer()
    reset_flow(context)
    data = query.data

    if data in ("movie_add", "serial_add"):
        context.user_data["temp_media_list"] = []
        await say(update, context, "🔢 <b>Yangi kino/serial kodini yuboring</b> (faqat raqam):",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return ADD_CODE

    if data == "serial_add_part":
        context.user_data["temp_media_list"] = []
        await say(update, context, "🔢 Qism qo'shmoqchi bo'lgan serial yoki kino <b>kodini</b> yuboring:",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return SERIAL_PART_CODE

    if data == "movie_edit":
        await say(update, context, "✏️ Nomini o'zgartirmoqchi bo'lgan kino <b>kodini</b> yuboring:",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return EDIT_CODE

    if data == "movie_del":
        await say(update, context, "🗑 O'chirmoqchi bo'lgan kino <b>kodini</b> yuboring:",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return DEL_MOVIE_CODE

    return END


# ---- Kino qo'shish
async def receive_add_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if not code.isdigit():
        await update.message.reply_text("❌ Kod faqat raqam bo'lishi kerak. Qaytadan kiriting:", reply_markup=cancel_keyboard())
        return ADD_CODE

    existing = get_movies(code, count_view=False)
    if existing:
        await update.message.reply_text(
            f"⚠️ <code>{esc(code)}</code> kodi band: <b>{esc(existing[0]['name'])}</b>.\n"
            "Boshqa kod yuboring (qism qo'shish uchun «Serialga qism qo'shish» ni ishlating).",
            parse_mode="HTML", reply_markup=cancel_keyboard(),
        )
        return ADD_CODE

    context.user_data["temp_code"] = code
    await update.message.reply_text("🎬 <b>Kino yoki serial nomini yuboring:</b>", parse_mode="HTML", reply_markup=cancel_keyboard())
    return ADD_NAME


async def receive_add_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()[:200]
    context.user_data["temp_name"] = name
    context.user_data["temp_media_list"] = []
    await update.message.reply_text(
        f"🎬 <b>{esc(name)}</b>\n\n"
        "Endi ushbu kino uchun video, rasm yoki fayl yuboring.\n"
        "Tugatgach '✅ Tugatish' ni bosing.",
        parse_mode="HTML",
        reply_markup=finish_keyboard(),
    )
    return ADD_MEDIA


async def receive_add_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    item = extract_media(update.message)
    if not item:
        await update.message.reply_text("❌ Faqat video, rasm, fayl yoki matn yuboring.")
        return ADD_MEDIA

    media_list = context.user_data.setdefault("temp_media_list", [])
    media_list.append(item)
    await update.message.reply_text(f"📦 Media qo'shildi: {len(media_list)} ta.\nYana yuboring yoki '✅ Tugatish' ni bosing.")
    return ADD_MEDIA


async def finish_add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("temp_code")
    name = context.user_data.get("temp_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media yuborilmadi.", reply_markup=admin_reply_keyboard())
        reset_flow(context)
        return END

    save_movies_to_db(code, name, media_list)
    reset_flow(context)
    await update.message.reply_text(
        f"✅ <code>{esc(code)}</code> kodli kino/serial saqlandi! ({len(media_list)} ta qism)",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


# ---- Serialga qism qo'shish
async def receive_serial_part_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code, count_view=False)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino/serial topilmadi. Qaytadan kodni kiriting:", reply_markup=cancel_keyboard())
        return SERIAL_PART_CODE

    context.user_data["serial_code"] = code
    context.user_data["serial_name"] = movies[0]["name"]
    context.user_data["temp_media_list"] = []

    await update.message.reply_text(
        f"🎬 Topildi: <b>{esc(movies[0]['name'])}</b> (hozir {len(movies)} ta qism)\n\n"
        "Ushbu serialga qo'shmoqchi bo'lgan yangi qismni (video/fayl) yuboring.\n"
        "Tugatgach '✅ Tugatish' ni bosing.",
        parse_mode="HTML",
        reply_markup=finish_keyboard(),
    )
    return SERIAL_PART_MEDIA


async def receive_serial_part_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    item = extract_media(update.message)
    if not item:
        await update.message.reply_text("❌ Faqat video, rasm, fayl yoki matn yuboring.")
        return SERIAL_PART_MEDIA

    media_list = context.user_data.setdefault("temp_media_list", [])
    media_list.append(item)
    await update.message.reply_text(f"📦 Qism qo'shildi: {len(media_list)} ta.\nYana qism yuboring yoki '✅ Tugatish' ni bosing.")
    return SERIAL_PART_MEDIA


async def finish_serial_part(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("serial_code")
    name = context.user_data.get("serial_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media qo'shilmadi.", reply_markup=admin_reply_keyboard())
        reset_flow(context)
        return END

    append_movies_to_db(code, name, media_list)
    reset_flow(context)
    await update.message.reply_text(
        f"✅ <code>{esc(code)}</code> kodli serialga {len(media_list)} ta yangi qism qo'shildi!",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


# ---- Tahrirlash
async def receive_edit_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code, count_view=False)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi. Qaytadan kiriting:", reply_markup=cancel_keyboard())
        return EDIT_CODE

    context.user_data["edit_code"] = code
    await update.message.reply_text(
        f"🎬 Hozirgi nom: <b>{esc(movies[0]['name'])}</b>\n<code>{esc(code)}</code> uchun yangi nomni yuboring:",
        parse_mode="HTML", reply_markup=cancel_keyboard(),
    )
    return EDIT_NEW_NAME


async def receive_new_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()[:200]
    code = context.user_data.get("edit_code")
    ok = update_movie_caption_in_db(code, new_name) if code else False
    reset_flow(context)
    if ok:
        await update.message.reply_text(f"✅ <code>{esc(code)}</code> tahrirlandi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    else:
        await update.message.reply_text("❌ Kino topilmadi.", reply_markup=admin_reply_keyboard())
    return END


# ---- O'chirish
async def receive_delete_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    deleted = delete_movie_from_db(code)
    reset_flow(context)
    if deleted:
        await update.message.reply_text(f"✅ <code>{esc(code)}</code> o'chirildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    else:
        await update.message.reply_text(f"❌ <code>{esc(code)}</code> kodli kino topilmadi.", reply_markup=admin_reply_keyboard())
    return END


# ----------------------------------------------------------------------------
# KANAL qo'shish (suhbat) — qolgan kanal amallari oddiy callback
# ----------------------------------------------------------------------------
async def channel_add_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return END
    await query.answer()
    reset_flow(context)

    context.user_data["target_channel_type"] = query.data.split("_", 1)[1]
    await say(
        update, context,
        "✍️ Kanal ID yoki username yuboring (masalan: <code>-100123456789</code> yoki <code>@kanal_username</code>).\n"
        "⚠️ Bot avval kanalga <b>admin</b> qilib qo'shilgan bo'lishi kerak.",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    return ADD_CHANNEL_ID


async def receive_new_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    ch_type = context.user_data.get("target_channel_type", "sub")

    try:
        chat = await context.bot.get_chat(chat_ref(raw))
    except TelegramError as e:
        await update.message.reply_text(
            f"❌ Kanal topilmadi. ID/username to'g'riligini va bot kanalga admin qilinganini tekshiring.\n{e}\n\n"
            "Qaytadan yuboring yoki ❌ Bekor qilish ni bosing.",
            reply_markup=cancel_keyboard(),
        )
        return ADD_CHANNEL_ID

    ch_name = chat.title or raw

    # Bot adminmi?
    warn = ""
    try:
        me = await context.bot.get_chat_member(chat.id, context.bot.id)
        if me.status not in ("administrator", "creator"):
            warn = "\n⚠️ Bot bu kanalda admin emas — obunani tekshira olmaydi."
    except TelegramError:
        warn = "\n⚠️ Bot kanalda admin ekanini tekshirib bo'lmadi."

    # Qo'shilish havolasi
    link = ""
    if ch_type == "request":
        try:
            inv = await context.bot.create_chat_invite_link(chat.id, creates_join_request=True)
            link = inv.invite_link
        except TelegramError as e:
            logger.warning(f"Zayafka havolasi yaratilmadi: {e}")
    if not link and chat.username:
        link = f"https://t.me/{chat.username}"
    if not link and ch_type != "base":
        try:
            link = await context.bot.export_chat_invite_link(chat.id)
        except TelegramError as e:
            logger.warning(f"Havola yaratilmadi: {e}")
            warn += "\n⚠️ Qo'shilish havolasi yaratilmadi (botga «havola yaratish» huquqini bering)."

    add_channel_to_db(ch_type, str(chat.id), ch_name, link)
    reset_flow(context)
    await update.message.reply_text(
        f"✅ Kanal qo'shildi: <b>{esc(ch_name)}</b>{warn}",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


TYPE_NAMES = {
    "base": "Baza kanal (Kontent ombori)",
    "sub": "Majburiy obuna kanal",
    "request": "Zayafka (so'rovnomali) kanal",
}


async def render_channel_list(query, ch_type):
    channels = get_channels_by_type(ch_type)
    msg = f"📂 <b>{TYPE_NAMES.get(ch_type, 'Kanal')}</b>\n\nUlangan kanallar:\n"
    if channels:
        for c in channels:
            msg += f"• {esc(c['channel_name'])} (<code>{esc(c['channel_id'])}</code>)\n"
    else:
        msg += "<i>Hozircha kanallar ulanmagan.</i>\n"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Kanal qo'shish", callback_data=f"addch_{ch_type}")],
        [InlineKeyboardButton("🗑 Kanal o'chirish", callback_data=f"delch_{ch_type}")],
        [InlineKeyboardButton("📊 Kanal statistika", callback_data=f"statch_{ch_type}")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="back_to_channels")],
    ])
    await safe_edit(query, msg, parse_mode="HTML", reply_markup=keyboard)


async def channel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return
    data = query.data

    if data.startswith("ch_"):
        await query.answer()
        await render_channel_list(query, data.split("_", 1)[1])

    elif data == "back_to_channels":
        await query.answer()
        await safe_edit(query, "📡 <b>KANAL SOZLAMALARI</b>\n\nKerakli kanal turini tanlang:",
                        parse_mode="HTML", reply_markup=channels_menu_markup())

    elif data.startswith("delch_"):
        ch_type = data.split("_", 1)[1]
        channels = get_channels_by_type(ch_type)
        if not channels:
            await query.answer("Bu turda kanal yo'q", show_alert=True)
            return
        await query.answer()
        rows = [[InlineKeyboardButton(f"🗑 {c['channel_name'] or c['channel_id']}",
                                      callback_data=f"rmch_{ch_type}_{c['id']}")] for c in channels]
        rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data=f"ch_{ch_type}")])
        await safe_edit(query, "🗑 <b>O'chirmoqchi bo'lgan kanalni tanlang:</b>",
                        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))

    elif data.startswith("rmch_"):
        _, ch_type, row_id = data.split("_", 2)
        deleted = delete_channel_by_id(row_id)
        await query.answer("✅ O'chirildi" if deleted else "❌ Topilmadi")
        await render_channel_list(query, ch_type)

    elif data.startswith("statch_"):
        ch_type = data.split("_", 1)[1]
        channels = get_channels_by_type(ch_type)
        if not channels:
            await query.answer("Bu turdagi kanallar ulanmagan", show_alert=True)
            return
        await query.answer()

        stat_text = "📊 <b>Kanal statistikalari:</b>\n\n"
        for c in channels:
            try:
                count = await context.bot.get_chat_member_count(chat_id=chat_ref(c["channel_id"]))
                stat_text += f"• <b>{esc(c['channel_name'])}</b>: {count} ta obunachi\n"
            except TelegramError as e:
                stat_text += f"• <b>{esc(c['channel_name'])}</b>: aniqlab bo'lmadi ({esc(e)})\n"
        await say(update, context, stat_text, parse_mode="HTML")


# ----------------------------------------------------------------------------
# ADMINLARNI BOSHQARISH (qo'shish / o'chirish / ro'yxat)
# ----------------------------------------------------------------------------
def admins_menu_text():
    return (
        "👑 <b>ADMIN SOZLAMALARI</b>\n\n"
        f"🔑 Asosiy admin ID: <code>{ADMIN_ID_INT}</code>\n"
        f"👥 Qo'shimcha adminlar: <b>{len(EXTRA_ADMINS)} ta</b>"
    )


def admins_menu_markup(owner):
    rows = []
    if owner:
        rows.append([InlineKeyboardButton("➕ Admin qo'shish", callback_data="adm_add")])
        rows.append([InlineKeyboardButton("➖ Admin o'chirish", callback_data="adm_del")])
    rows.append([InlineKeyboardButton("📋 Adminlar ro'yxati", callback_data="adm_list")])
    return InlineKeyboardMarkup(rows)


def person_label(user_id, first_name=None, username=None):
    label = esc(first_name) if first_name else "Noma'lum"
    if username:
        label += f" (@{esc(username)})"
    return f"{label} — <code>{user_id}</code>"


def fmt_added_at(dt):
    if not dt:
        return "—"
    return dt.replace(tzinfo=timezone.utc).astimezone(UZ_TZ).strftime("%d.%m.%Y %H:%M")


def build_admins_list():
    owner = get_user_by_id(ADMIN_ID_INT)
    text = "📋 <b>ADMINLAR RO'YXATI</b>\n\n"
    text += "🔑 <b>Asosiy admin:</b>\n" + person_label(
        ADMIN_ID_INT, owner["first_name"] if owner else None, owner["username"] if owner else None
    ) + "\n\n"

    admins = get_admins()
    if not admins:
        return text + "<i>Qo'shimcha adminlar yo'q.</i>"

    text += "👥 <b>Qo'shimcha adminlar:</b>\n"
    for i, a in enumerate(admins, 1):
        text += f"{i}. " + person_label(a["user_id"], a["first_name"], a["username"]) + "\n"
        text += f"    📅 Qo'shilgan: {fmt_added_at(a['added_at'])} · ➕ Qo'shgan ID: <code>{a['added_by']}</code>\n"
    return text


async def admin_add_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer("⛔ Adminlarni faqat asosiy admin boshqaradi", show_alert=True)
        return END
    await query.answer()
    reset_flow(context)
    await say(
        update, context,
        "➕ Yangi adminning <b>Telegram ID</b> raqamini yoki <b>@username</b> ini yuboring.\n\n"
        "ℹ️ @username bilan qo'shish uchun u odam botga kamida bir marta /start bosgan bo'lishi kerak. "
        "ID ni masalan @userinfobot orqali bilib olish mumkin.",
        parse_mode="HTML", reply_markup=cancel_keyboard(),
    )
    return ADD_ADMIN_ID


async def receive_new_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    target = None  # {"user_id", "first_name", "username"}

    if raw.isdigit():
        uid = int(raw)
        target = get_user_by_id(uid) or {"user_id": uid, "first_name": None, "username": None}
    else:
        username = raw.lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
            target = get_user_by_username(username)
        if not target:
            await update.message.reply_text(
                "❌ Foydalanuvchi topilmadi. ID raqam yuboring yoki u botga /start bosganini tekshiring.\n"
                "Qaytadan yuboring yoki ❌ Bekor qilish ni bosing.",
                reply_markup=cancel_keyboard(),
            )
            return ADD_ADMIN_ID

    uid = target["user_id"]
    if uid <= 0:
        await update.message.reply_text("❌ Noto'g'ri ID. Qaytadan yuboring:", reply_markup=cancel_keyboard())
        return ADD_ADMIN_ID
    if is_owner(uid):
        await update.message.reply_text("ℹ️ Bu asosiy admin — uni qo'shish shart emas.", reply_markup=cancel_keyboard())
        return ADD_ADMIN_ID
    if uid in EXTRA_ADMINS:
        await update.message.reply_text("ℹ️ Bu foydalanuvchi allaqachon admin.", reply_markup=admin_reply_keyboard())
        reset_flow(context)
        return END

    add_admin_to_db(uid, update.effective_user.id)
    EXTRA_ADMINS.add(uid)
    reset_flow(context)

    note = ""
    try:
        await context.bot.send_message(
            chat_id=uid,
            text="👑 <b>Siz botda admin etib tayinlandingiz!</b>\nBo'limni tanlang 👇",
            parse_mode="HTML", reply_markup=admin_reply_keyboard(),
        )
    except TelegramError:
        note = "\n⚠️ Unga xabar yuborib bo'lmadi (botga hali /start bosmagan). U /start bosgach admin menyusi chiqadi."

    await update.message.reply_text(
        f"✅ Admin qo'shildi: {person_label(uid, target['first_name'], target['username'])}{note}",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


async def render_admin_delete_list(query):
    admins = get_admins()
    if not admins:
        await safe_edit(query, admins_menu_text(), parse_mode="HTML", reply_markup=admins_menu_markup(True))
        return
    rows = []
    for a in admins:
        name = a["first_name"] or (f"@{a['username']}" if a["username"] else str(a["user_id"]))
        rows.append([InlineKeyboardButton(f"🗑 {name} ({a['user_id']})", callback_data=f"rmadm_{a['user_id']}")])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="adm_menu")])
    await safe_edit(query, "➖ <b>O'chirmoqchi bo'lgan adminni tanlang:</b>",
                    parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id

    if not is_admin(user_id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return

    if data == "adm_list":
        await query.answer()
        await say(update, context, build_admins_list(), parse_mode="HTML")
        return

    if data == "adm_menu":
        await query.answer()
        await safe_edit(query, admins_menu_text(), parse_mode="HTML",
                        reply_markup=admins_menu_markup(is_owner(user_id)))
        return

    # Qolganlari faqat asosiy admin uchun
    if not is_owner(user_id):
        await query.answer("⛔ Adminlarni faqat asosiy admin boshqaradi", show_alert=True)
        return

    if data == "adm_del":
        if not EXTRA_ADMINS:
            await query.answer("Qo'shimcha adminlar yo'q", show_alert=True)
            return
        await query.answer()
        await render_admin_delete_list(query)

    elif data.startswith("rmadm_"):
        uid = int(data.split("_", 1)[1])
        removed = remove_admin_from_db(uid)
        EXTRA_ADMINS.discard(uid)
        await query.answer("✅ Admin o'chirildi" if removed else "❌ Topilmadi")
        if removed:
            try:
                await context.bot.send_message(
                    chat_id=uid, text="ℹ️ Sizning adminlik huquqingiz olib tashlandi.",
                    reply_markup=main_user_keyboard(),
                )
            except TelegramError:
                pass
        await render_admin_delete_list(query)


# ----------------------------------------------------------------------------
# Statistika tugmalari
# ----------------------------------------------------------------------------
async def refresh_stats_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return
    await query.answer("🔄 Yangilandi")
    await safe_edit(
        query, build_admin_stats(query.from_user.id), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Yangilash", callback_data="refresh_stats")]]),
    )


async def movie_stats_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("⛔ Ruxsat yo'q", show_alert=True)
        return
    await query.answer()

    _, total_movies, _, _, _, _ = get_detailed_stats(query.from_user.id)
    msg = f"📊 <b>KONTENT STATISTIKASI</b>\n\nBazadagi jami kinolar: <b>{total_movies} ta</b>\n"
    top = get_top_movies()
    if top:
        msg += "\n🔥 <b>Eng ko'p ko'rilganlar:</b>\n"
        for idx, m in enumerate(top, 1):
            msg += f"{idx}. {esc(m['name'])} — <code>{esc(m['code'])}</code> (👁 {m['views']})\n"
    await say(update, context, msg, parse_mode="HTML")


# ----------------------------------------------------------------------------
# Bekor qilish / boshqa boshqaruv
# ----------------------------------------------------------------------------
async def cancel_conversation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reset_flow(context)
    await update.message.reply_text("❌ Amal bekor qilindi.", reply_markup=admin_reply_keyboard())
    return END


async def start_and_end(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reset_flow(context)
    await start(update, context)
    return END


async def finish_not_applicable(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ℹ️ Avval so'ralgan ma'lumotni yuboring yoki ❌ Bekor qilish ni bosing.")
    # holat o'zgarmaydi: hozirgi holatni qaytaramiz
    return None


async def stray_control(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Faol amal yo'q paytda eski «Bekor qilish»/«Tugatish» tugmasi bosilsa."""
    await update.message.reply_text("ℹ️ Hozir faol amal yo'q.", reply_markup=admin_reply_keyboard())


async def stale_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("Bu tugma eskirgan. Menyudan qaytadan oching.", show_alert=True)


# ----------------------------------------------------------------------------
# Oddiy foydalanuvchi xabarlari
# ----------------------------------------------------------------------------
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    if not context.user_data.get("saved"):
        save_user(user)
        context.user_data["saved"] = True

    if not await check_subscription(update, context):
        return

    text = update.message.text.strip()

    if text == BTN_STATS:
        total_users, total_movies, ref_count, today_users, week_users, month_users = get_detailed_stats(user.id)
        await update.message.reply_text(
            f"📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
            f"🎬 Bazadagi kinolar: <b>{total_movies} ta</b>\n"
            f"👥 Siz taklif qilgan do'stlar: <b>{ref_count} ta</b>\n\n"
            f"📈 <b>Qo'shilishlar:</b>\n"
            f"• Bugun: <b>+{today_users} ta</b>\n"
            f"• 7 kun: <b>+{week_users} ta</b>\n"
            f"• 30 kun: <b>+{month_users} ta</b>",
            parse_mode="HTML",
        )
        return

    if text == BTN_REF:
        bot_username = (await context.bot.get_me()).username
        await update.message.reply_text(
            f"🔗 <b>Sizning shaxsiy taklif havolangiz:</b>\n\n<code>https://t.me/{bot_username}?start={user.id}</code>",
            parse_mode="HTML",
        )
        return

    if text == BTN_TOP:
        top = get_top_movies()
        if not top:
            await update.message.reply_text("❌ Hozircha kinolar mavjud emas.")
            return
        msg = "🔥 <b>ENG KO'P KO'RILGAN TOP-10 KINOLAR:</b>\n\n"
        for idx, m in enumerate(top, 1):
            msg += f"{idx}. <b>{esc(m['name'])}</b> — Kod: <code>{esc(m['code'])}</code> (👁 {m['views']} marta)\n"
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    if text == BTN_HELP:
        await update.message.reply_text("❓ Kinoni topish uchun uning kodini yuboring.")
        return

    movies = get_movies(text) if len(text) <= 64 else []
    if not movies:
        await update.message.reply_text("❌ <b>Bunday kodli kino topilmadi.</b>", parse_mode="HTML")
        return

    await send_movies_to_user(update, context, movies)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Kutilmagan xato:", exc_info=context.error)


# ----------------------------------------------------------------------------
class HealthHandler(BaseHTTPRequestHandler):
    """UptimeRobot / Render uchun: GET va HEAD so'roviga 200 OK qaytaradi."""

    def _respond(self, with_body):
        body = b"OK"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self):
        self._respond(True)

    def do_HEAD(self):
        self._respond(False)

    def log_message(self, *args):
        pass  # har bir ping logni to'ldirmasin


def start_health_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info(f"Health server {PORT}-portda ishga tushdi")


async def post_init(application: Application):
    # Eski webhook qolib ketgan bo'lsa, polling ishlashi uchun o'chiramiz
    await application.bot.delete_webhook(drop_pending_updates=False)


# ----------------------------------------------------------------------------
# WEBHOOK rejimi: bitta portda ham Telegram (/telegram), ham UptimeRobot (/) ishlaydi
# ----------------------------------------------------------------------------
def webhook_secret():
    """Telegram so'rovlarini tekshirish uchun maxfiy kalit (token'dan hosil qilinadi)."""
    return hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:48]


async def run_webhook_mode(application: Application):
    import tornado.web  # `python-telegram-bot[webhooks]` bilan birga o'rnatiladi

    render_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not render_url:
        raise RuntimeError("Webhook rejimi uchun RENDER_EXTERNAL_URL kerak (Render buni o'zi beradi).")
    secret = webhook_secret()

    class HealthHandler(tornado.web.RequestHandler):
        def get(self):
            self.write("OK")

        def head(self):
            self.set_status(200)

    class TelegramHandler(tornado.web.RequestHandler):
        async def post(self):
            if self.request.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
                self.set_status(403)
                return
            try:
                update = Update.de_json(json.loads(self.request.body), application.bot)
            except Exception:
                self.set_status(400)
                return
            await application.update_queue.put(update)
            self.set_status(200)

    web = tornado.web.Application([
        (r"/", HealthHandler),
        (r"/health", HealthHandler),
        (WEBHOOK_PATH, TelegramHandler),
    ])

    await application.initialize()
    await application.start()
    web.listen(PORT, address="0.0.0.0")
    await application.bot.set_webhook(
        url=f"{render_url}{WEBHOOK_PATH}",
        allowed_updates=Update.ALL_TYPES,
        secret_token=secret,
    )
    logger.info(f"Webhook rejimi ishga tushdi: {render_url}{WEBHOOK_PATH} (port {PORT})")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    try:
        await stop.wait()
    finally:
        await application.stop()
        await application.shutdown()


def build_application():
    builder = Application.builder().token(BOT_TOKEN)
    if BOT_MODE != "webhook":
        builder = builder.post_init(post_init)  # polling: eski webhook'ni o'chiradi
    application = builder.build()

    # BITTA suhbat: admin bir vaqtda faqat bitta jarayonda bo'ladi.
    # allow_reentry=True — jarayon o'rtasida boshqa tugma bosilsa, eskisi to'xtab yangisi boshlanadi.
    admin_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(movie_entry, pattern=r"^(movie_add|serial_add|serial_add_part|movie_edit|movie_del)$"),
            CallbackQueryHandler(channel_add_entry, pattern=r"^addch_(base|sub|request)$"),
            CallbackQueryHandler(admin_add_entry, pattern=r"^adm_add$"),
            MessageHandler(ADMIN_FILTER & ADMIN_MENU_RE, admin_menu_entry),
        ],
        states={
            # Kino / serial qo'shish
            ADD_CODE: [MessageHandler(TEXT_INPUT, receive_add_code)],
            ADD_NAME: [MessageHandler(TEXT_INPUT, receive_add_name)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.Regex(rx([BTN_FINISH])), finish_add_movie),
                MessageHandler(MEDIA_INPUT, receive_add_media),
            ],
            # Serialga qism qo'shish
            SERIAL_PART_CODE: [MessageHandler(TEXT_INPUT, receive_serial_part_code)],
            SERIAL_PART_MEDIA: [
                CommandHandler("tugatish", finish_serial_part),
                MessageHandler(filters.Regex(rx([BTN_FINISH])), finish_serial_part),
                MessageHandler(MEDIA_INPUT, receive_serial_part_media),
            ],
            # Tahrirlash
            EDIT_CODE: [MessageHandler(TEXT_INPUT, receive_edit_code)],
            EDIT_NEW_NAME: [MessageHandler(TEXT_INPUT, receive_new_name)],
            # O'chirish
            DEL_MOVIE_CODE: [MessageHandler(TEXT_INPUT, receive_delete_code)],
            # Kanal qo'shish
            ADD_CHANNEL_ID: [MessageHandler(TEXT_INPUT, receive_new_channel)],
            # Xabar yuborish
            BROADCAST_MSG: [MessageHandler(BROADCAST_INPUT, receive_broadcast_message)],
            # Admin qo'shish
            ADD_ADMIN_ID: [MessageHandler(TEXT_INPUT, receive_new_admin)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conversation),
            CommandHandler("start", start_and_end),
            MessageHandler(filters.Regex(rx([BTN_CANCEL])), cancel_conversation),
            MessageHandler(filters.Regex(rx([BTN_FINISH])), finish_not_applicable),
        ],
        allow_reentry=True,
        per_message=False,
    )
    application.add_handler(admin_conv)

    application.add_handler(CommandHandler("start", start))

    # Suhbatdan tashqari tugmalar
    application.add_handler(CallbackQueryHandler(
        channel_callback, pattern=r"^(ch_(base|sub|request)|back_to_channels|delch_|rmch_|statch_)"))
    application.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^(adm_list|adm_menu|adm_del|rmadm_\d+)$"))
    application.add_handler(CallbackQueryHandler(refresh_stats_callback, pattern=r"^refresh_stats$"))
    application.add_handler(CallbackQueryHandler(movie_stats_callback, pattern=r"^movie_stats$"))
    application.add_handler(CallbackQueryHandler(check_sub_callback, pattern=r"^check_sub(:.*)?$"))

    application.add_handler(ChatJoinRequestHandler(join_request_handler))
    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    # Faol amal yo'q paytda eski "Bekor qilish"/"Tugatish" tugmalari
    application.add_handler(MessageHandler(ADMIN_FILTER & filters.Regex(rx([BTN_CANCEL, BTN_FINISH])), stray_control))

    # Oddiy foydalanuvchi (va adminning kino kodi qidiruvi)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Eskirgan inline tugmalar
    application.add_handler(CallbackQueryHandler(stale_callback))

    application.add_error_handler(error_handler)

    return application


def main():
    if BOT_MODE == "webhook":
        init_database()
        EXTRA_ADMINS.update(get_admin_ids())
        application = build_application()
        asyncio.run(run_webhook_mode(application))
    else:
        start_health_server()  # avval port ochiladi — Render va UptimeRobot darrov javob oladi
        init_database()
        EXTRA_ADMINS.update(get_admin_ids())
        application = build_application()
        application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
    
