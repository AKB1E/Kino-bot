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

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, WebAppInfo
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

from config import BOT_TOKEN, ADMIN_ID, REQUIRED_CHANNELS
from web import respond
import vip
from database import extras_init, run_sql, DEFAULT_POSTER_URL
from keyboards import episodes_rows, movie_caption, movie_rows, PER_PAGE
from database import mark_user_watched, get_user_watched
from database import (
    init_database, save_user, get_movies, get_movie_part, get_top_movies,
    save_movies_to_db, append_movies_to_db, update_movie_caption_in_db,
    update_movie_poster, delete_movie_from_db,
    get_all_user_ids, get_detailed_stats, get_channels_by_type, add_channel_to_db,
    delete_channel_by_id, add_join_request, has_join_request,
    get_admin_ids, get_admins, add_admin_to_db, remove_admin_from_db,
    get_user_by_id, get_user_by_username, update_movie_info, set_movie_lang, set_movie_quality,
)

PORT = int(os.getenv("PORT", "10000"))

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

UZ_TZ = timezone(timedelta(hours=5))

BOT_MODE = os.getenv("BOT_MODE", "polling").strip().lower()
WEBHOOK_PATH = "/telegram"
SUB_CACHE_SECONDS = 120
WEBAPP_URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip()

ADMIN_ID_INT = int(str(ADMIN_ID).strip())
END = ConversationHandler.END

(
    ADD_CODE, ADD_NAME, ADD_MEDIA,
    SERIAL_PART_CODE, SERIAL_PART_MEDIA,
    EDIT_CODE, EDIT_NEW_NAME,
    POSTER_CODE, POSTER_URL,
    DEL_MOVIE_CODE,
    ADD_CHANNEL_ID,
    BROADCAST_MSG,
    ADD_ADMIN_ID,
    ADD_LANG,
) = range(14)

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


class AdminFilter(filters.MessageFilter):
    def filter(self, message):
        return bool(message.from_user) and is_admin(message.from_user.id)


ADMIN_FILTER = AdminFilter()
ADMIN_MENU_RE = filters.Regex(rx(ADMIN_MENU))
CONTROL_RE = filters.Regex(rx(ADMIN_MENU + [BTN_CANCEL, BTN_FINISH]))

TEXT_INPUT = filters.TEXT & ~filters.COMMAND & ~CONTROL_RE
MEDIA_INPUT = ~filters.COMMAND & ~CONTROL_RE & (
    filters.TEXT | filters.VIDEO | filters.PHOTO | filters.Document.ALL
)
BROADCAST_INPUT = ~filters.COMMAND & ~CONTROL_RE

EXTRA_ADMINS = set()
_BOT_USERNAME_CACHE = None


def is_owner(user_id):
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


FLOW_KEYS = (
    "temp_code", "temp_name", "temp_lang", "temp_media_list",
    "serial_code", "serial_name", "edit_code", "poster_code", "target_channel_type",
)


def reset_flow(context):
    for k in FLOW_KEYS:
        context.user_data.pop(k, None)


async def say(update: Update, context: ContextTypes.DEFAULT_TYPE, text, **kwargs):
    return await context.bot.send_message(chat_id=update.effective_chat.id, text=text, **kwargs)


async def safe_edit(query, text, **kwargs):
    try:
        await query.edit_message_text(text, **kwargs)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def get_bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    global _BOT_USERNAME_CACHE
    if not _BOT_USERNAME_CACHE:
        me = await context.bot.get_me()
        _BOT_USERNAME_CACHE = me.username or ""
    return _BOT_USERNAME_CACHE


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


LANG_SKIP = "⏭ O'tkazib yuborish"


def lang_keyboard():
    return ReplyKeyboardMarkup(
        [["O'zbek", "Rus"], ["Ingliz", "Turk"], [LANG_SKIP, BTN_CANCEL]], resize_keyboard=True)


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
            logger.warning(f"Kanal tekshirish xatosi {ch['channel_id']}: {e}")
            continue

        if not joined and ch["channel_type"] == "request" and has_join_request(user_id, ch["channel_id"]):
            joined = True

        if not joined:
            not_joined.append(ch)
    return not_joined


async def check_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE, pending=None):
    user = update.effective_user
    if is_admin(user.id) or vip.is_vip(user.id):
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
    if pending:
        pending_str = str(pending).strip()
        if len(f"check_sub:{pending_str}") <= 64:
            cb = f"check_sub:{pending_str}"
    buttons.append([InlineKeyboardButton("✅ Tekshirish", callback_data=cb)])

    await say(
        update, context,
        "📢 <b>Botdan foydalanish uchun quyidagi kanallarga a’zo bo‘ling:</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return False


def kb(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(**b) for b in row] for row in rows])


async def show_episodes(update, context, code, parts, page=None):
    """Serial posteri va qismlar ro'yxati."""
    seen = get_user_watched(update.effective_user.id).get(str(code), [])
    if page is None:
        page = (max(seen) - 1) // PER_PAGE if seen else 0
    head = parts[0]
    text = f"🎬 <b>{esc(head['name'])}</b>\n🎞 {len(parts)} qism\n\n📂 Qismni tanlang:"
    markup = kb(episodes_rows(code, len(parts), page, seen))
    chat_id = update.effective_chat.id
    poster = (head.get("poster_url") or "").removeprefix("tg:")
    if poster:
        try:
            await context.bot.send_photo(chat_id=chat_id, photo=poster, caption=text, parse_mode="HTML", reply_markup=markup)
            return
        except TelegramError as e:
            logger.warning(f"Poster yuborilmadi ({code}): {e}")
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=markup)


async def episodes_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.data == "noop":
        await query.answer()
        return
    kind, code, page = query.data.split(":", 2)
    parts = get_movies(code, count_view=False)
    await query.answer(None if parts else "❌ Kino topilmadi")
    if not parts:
        return
    if kind == "ls":
        await show_episodes(update, context, code, parts, int(page))
        return
    seen = get_user_watched(query.from_user.id).get(code, [])
    try:
        await query.edit_message_reply_markup(kb(episodes_rows(code, len(parts), int(page), seen)))
    except TelegramError:
        pass


async def rate_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, code, stars = query.data.split(":")
    if stars == "0":
        row = [InlineKeyboardButton(f"{n}⭐", callback_data=f"rt:{code}:{n}") for n in range(1, 6)]
        await query.answer()
        await query.message.reply_text("Kinoni baholang:", reply_markup=InlineKeyboardMarkup([row]))
        return
    run_sql("""INSERT INTO ratings VALUES (%s,%s,%s)
               ON CONFLICT (user_id, code) DO UPDATE SET stars = EXCLUDED.stars""",
            (query.from_user.id, code, min(5, max(1, int(stars)))))
    await query.answer("✅ Rahmat!")
    await query.edit_message_text(f"Bahoyingiz: {stars}⭐")


async def send_movie_part(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str, part_index: int = 0, explicit: bool = False):
    locked, uid = vip.is_vip_movie(code), update.effective_user.id
    if locked and not (is_admin(uid) or vip.is_vip(uid)):
        await vip.offer(update, context)
        return
    if not explicit and not part_index:
        parts = get_movies(code, count_view=False)
        if len(parts) > 1:
            await show_episodes(update, context, code, parts)
            return
    chat_id = update.effective_chat.id
    bot_username = await get_bot_username(context)
    m, total = get_movie_part(code, part_index=part_index, count_view=True)
    if not m:
        await context.bot.send_message(chat_id=chat_id, text="❌ Bunday kodli kino topilmadi.")
        return

    current_idx = min(max(0, int(part_index or 0)), total - 1)
    full_caption = movie_caption(m, current_idx, total, bot_username)
    markup = kb(movie_rows(m["code"], total, current_idx, bot_username))
    if total > 1:
        mark_user_watched(update.effective_user.id, m["code"], current_idx + 1)

    m_type, f_id = m["media_type"], m["file_id"]
    try:
        if m_type == "video":
            sent = await context.bot.send_video(chat_id=chat_id, video=f_id, protect_content=locked, caption=full_caption, parse_mode="HTML", reply_markup=markup)
            thumb = sent.video and sent.video.thumbnail
            if thumb and m.get("poster_url") in ("", None, DEFAULT_POSTER_URL):
                update_movie_poster(m["code"], "tg:" + thumb.file_id)
        elif m_type == "photo":
            await context.bot.send_photo(chat_id=chat_id, photo=f_id, protect_content=locked, caption=full_caption, parse_mode="HTML", reply_markup=markup)
        elif m_type == "document":
            await context.bot.send_document(chat_id=chat_id, document=f_id, protect_content=locked, caption=full_caption, parse_mode="HTML", reply_markup=markup)
        else:
            await context.bot.send_message(chat_id=chat_id, text=full_caption, parse_mode="HTML", reply_markup=markup)
    except TelegramError as e:
        logger.error(f"Kino yuborishda xato (kod {m['code']}): {e}")
        await context.bot.send_message(chat_id=chat_id, text="⚠️ Faylni yuborib bo'lmadi.")


async def next_part_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    _, code, idx_str = query.data.split(":", 2)
    idx = max(0, int(idx_str))
    if not await check_subscription(update, context, pending=f"movie_{code}_p{idx + 1}"):
        await query.answer("📢 Avval kanalga a'zo bo'ling.")
        return
    await query.answer("⏭ Keyingi qism...")
    await send_movie_part(update, context, code, idx, explicit=True)


async def check_sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    pending = query.data.split(":", 1)[1].strip() if ":" in query.data else None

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
        m_part = re.fullmatch(r"(?:movie_)?(.+)_p(\d+)", pending)
        if m_part:
            code = m_part.group(1).strip()
            idx = max(0, int(m_part.group(2)) - 1)
            if get_movies(code, count_view=False):
                await send_movie_part(update, context, code, idx)
                return

        code = pending[6:].strip() if pending.startswith("movie_") else pending
        if get_movies(code, count_view=False):
            await send_movie_part(update, context, code, 0)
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


async def channel_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.channel_post
    if not msg:
        return

    ids = {str(msg.chat.id)}
    if msg.chat.username:
        ids.add(("@" + msg.chat.username).lower())
    base_ids = {str(b["channel_id"]).lower() for b in get_channels_by_type("base")}
    if not (ids & base_ids):
        return

    caption = (msg.caption or msg.text or "").strip()
    if not caption:
        return

    # New readable format: a standalone poster message linked by the movie code.
    if msg.photo and caption.upper().startswith("#POSTER"):
        fields = {}
        for line in caption.splitlines()[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip().lower()] = value.strip()
        code = fields.get("kodi") or fields.get("kod") or fields.get("code")
        if code:
            try:
                ok = update_movie_poster(code, "tg:" + msg.photo[-1].file_id)
                if ok:
                    logger.info("Baza kanaldan poster yangilandi: kod %s", code)
                else:
                    logger.warning("Poster uchun kino kodi topilmadi: %s", code)
            except Exception:
                logger.exception("Baza kanaldan poster saqlashda xato")
        return

    item = extract_media(msg)
    if not item or item.get("type") == "photo":
        return

    # Backward compatibility: old caption format: code|name|genre|country|year
    if "|" in caption and caption.split("|", 1)[0].strip().isdigit():
        code, rest = [p.strip() for p in caption.split("|", 1)]
        first, _, description = rest.partition("\n")
        fields = [x.strip() for x in first.split("|")] + ["", "", ""]
        name, genre, country, year = fields[:4]
        quality = ""
        lang_value = ""
    else:
        # New labelled format: #KINO / #SERIAL / #QISM followed by key:value lines.
        lines = caption.splitlines()
        tag = lines[0].strip().upper() if lines else ""
        if tag not in ("#KINO", "#SERIAL", "#QISM"):
            return
        fields = {}
        description_lines = []
        for line in lines[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip().lower()] = value.strip()
            elif line.strip():
                description_lines.append(line.strip())
        code = fields.get("kodi") or fields.get("kod") or fields.get("code")
        name = fields.get("nomi") or fields.get("name") or ""
        genre = fields.get("janr") or fields.get("janri") or fields.get("genre") or ""
        country = fields.get("davlat") or fields.get("davlati") or fields.get("country") or ""
        year = fields.get("yil") or fields.get("year") or ""
        quality = fields.get("sifat") or fields.get("quality") or fields.get("format") or ""
        lang_value = fields.get("til") or fields.get("tili") or fields.get("language") or ""
        description = fields.get("tavsif") or fields.get("tavsifi") or "\n".join(description_lines)
        if code and not name and tag == "#QISM":
            existing = get_movies(code, count_view=False)
            name = existing[0]["name"] if existing else ""
        if not code or not name:
            logger.warning("Baza kanal posti: Kodi yoki nomi yo'q yoki serial avval ro'yxatdan o'tmagan")
            return

    if not str(code).strip() or not str(name).strip():
        return
    item["caption"] = description.strip()

    try:
        known = {p["file_id"] for p in get_movies(code, count_view=False)}
        if not item["file_id"] or item["file_id"] not in known:
            append_movies_to_db(code, name, [item])
        if genre or country or year:
            update_movie_info(code, genre, country, year)
        if quality:
            set_movie_quality(code, quality)
        if lang_value:
            set_movie_lang(code, lang_value)
        else:
            lang = re.search(r"^\s*tili?\s*:\s*(.+)$", msg.caption or msg.text or "", re.I | re.M)
            if lang:
                set_movie_lang(code, lang.group(1).strip())

        # Every playable post in the base channel gets the legacy start=<code> button.
        # This works for both a one-part movie and a serial (which opens its episode list).
        bot_username = await get_bot_username(context)
        if bot_username and str(code).strip() and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(code).strip()):
            watch_url = f"https://t.me/{bot_username}?start={str(code).strip()}"
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Tomosha qilish", url=watch_url)]])
            try:
                await context.bot.edit_message_reply_markup(
                    chat_id=msg.chat.id,
                    message_id=msg.message_id,
                    reply_markup=markup,
                )
            except TelegramError as e:
                logger.warning("Kino postiga tomosha tugmasi qo'shilmadi (%s): %s", code, e)

        logger.info("Baza kanaldan saqlandi: kod %s", code)
    except Exception:
        logger.exception("Kanal postini saqlashda xatolik")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    referrer_id = 0

    if context.args:
        arg = context.args[0].strip()
        if arg == "vip":
            save_user(user)
            await vip.offer(update, context)
            return

        matched_code = None
        start_part_index = 0

        m_part = re.fullmatch(r"movie_(.+)_p(\d+)", arg)
        if m_part:
            code_try = m_part.group(1).strip()
            idx_try = max(0, int(m_part.group(2)) - 1)
            if code_try and len(code_try) <= 64 and get_movies(code_try, count_view=False):
                matched_code = code_try
                start_part_index = idx_try

        if not matched_code:
            candidates = []
            if arg.startswith("movie_") and len(arg) > 6:
                candidates.append(arg[6:].strip())
            candidates.append(arg)
            for code in candidates:
                if code and len(code) <= 64 and get_movies(code, count_view=False):
                    matched_code = code
                    break

        if matched_code:
            save_user(user)
            context.user_data["saved"] = True
            pending_param = f"movie_{matched_code}_p{start_part_index + 1}" if start_part_index > 0 else matched_code
            if not await check_subscription(update, context, pending=pending_param):
                return
            await send_movie_part(update, context, matched_code, start_part_index)
            return

        if arg.isdigit() and int(arg) != user.id:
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
        [InlineKeyboardButton("🖼 Poster qo'shish / o'zgartirish", callback_data="movie_poster")],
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
        await vip.show_panel(update, context)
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
            failed += 1

        await asyncio.sleep(0.05)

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

    if data == "movie_poster":
        await say(update, context, "🖼 Poster qo'shmoqchi bo'lgan kino <b>kodini</b> yuboring:",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return POSTER_CODE

    if data == "movie_del":
        await say(update, context, "🗑 O'chirmoqchi bo'lgan kino <b>kodini</b> yuboring:",
                  parse_mode="HTML", reply_markup=cancel_keyboard())
        return DEL_MOVIE_CODE

    return END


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
    await update.message.reply_text(
        "🗣 <b>Kino tilini tanlang</b> (yoki o'zingiz yozing):",
        parse_mode="HTML", reply_markup=lang_keyboard(),
    )
    return ADD_LANG


async def receive_add_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = update.message.text.strip()[:40]
    context.user_data["temp_lang"] = "" if lang == LANG_SKIP else lang
    name = context.user_data.get("temp_name", "")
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

    parts_count = sum(1 for x in media_list if x["type"] != "photo")
    if not parts_count:
        await update.message.reply_text(
            "❌ Faqat rasm yuborildi (u poster bo'ladi). Video yoki faylni ham yuboring, keyin '✅ Tugatish'.",
            reply_markup=finish_keyboard())
        return ADD_MEDIA

    lang = context.user_data.get("temp_lang", "")
    save_movies_to_db(code, name, media_list)
    if lang:
        set_movie_lang(code, lang)
    reset_flow(context)
    await update.message.reply_text(
        f"✅ <code>{esc(code)}</code> kodli kino/serial saqlandi! ({parts_count} ta qism)",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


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
        f"✅ <code>{esc(code)}</code> kodli serialga {sum(1 for x in media_list if x['type'] != 'photo')} ta yangi qism qo'shildi!",
        parse_mode="HTML", reply_markup=admin_reply_keyboard(),
    )
    return END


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


async def receive_poster_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    movies = get_movies(code, count_view=False)
    if not movies:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi. Qaytadan kiriting:", reply_markup=cancel_keyboard())
        return POSTER_CODE

    context.user_data["poster_code"] = code
    await update.message.reply_text(
        f"🎬 <b>{esc(movies[0]['name'])}</b> (<code>{esc(code)}</code>)\n"
        "Poster rasmini yoki URL manzilini yuboring (<code>https://...</code>):",
        parse_mode="HTML", reply_markup=cancel_keyboard(),
    )
    return POSTER_URL


async def receive_poster_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.photo:
        url = "tg:" + update.message.photo[-1].file_id
    else:
        url = (update.message.text or "").strip()
    if not (url.startswith("https://") or url.startswith("http://") or url.startswith("tg:")):
        await update.message.reply_text("❌ URL <code>https://</code> bilan boshlanishi kerak.", parse_mode="HTML", reply_markup=cancel_keyboard())
        return POSTER_URL

    code = context.user_data.get("poster_code")
    ok = update_movie_poster(code, url) if code else False
    reset_flow(context)
    if ok:
        await update.message.reply_text(f"✅ <code>{esc(code)}</code> posteri yangilandi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    else:
        await update.message.reply_text("❌ Kino topilmadi.", reply_markup=admin_reply_keyboard())
    return END


async def receive_delete_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    deleted = delete_movie_from_db(code)
    reset_flow(context)
    if deleted:
        await update.message.reply_text(f"✅ <code>{esc(code)}</code> o'chirildi!", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    else:
        await update.message.reply_text(f"❌ <code>{esc(code)}</code> kodli kino topilmadi.", parse_mode="HTML", reply_markup=admin_reply_keyboard())
    return END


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
    warn = ""
    try:
        me = await context.bot.get_chat_member(chat.id, context.bot.id)
        if me.status not in ("administrator", "creator"):
            warn = "\n⚠️ Bot bu kanalda admin emas — obunani tekshira olmaydi."
    except TelegramError:
        warn = "\n⚠️ Bot kanalda admin ekanini tekshirib bo'lmadi."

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
        "ℹ️ @username bilan qo'shish uchun u odam botga kamida bir marta /start bosgan bo'lishi kerak.",
        parse_mode="HTML", reply_markup=cancel_keyboard(),
    )
    return ADD_ADMIN_ID


async def receive_new_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    target = None

    if raw.isdigit():
        uid = int(raw)
        target = get_user_by_id(uid) or {"user_id": uid, "first_name": None, "username": None}
    else:
        username = raw.lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
            target = get_user_by_username(username)
        if not target:
            await update.message.reply_text(
                "❌ Foydalanuvchi topilmadi. ID raqam yuboring yoki u botga /start bosganini tekshiring.",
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
        note = "\n⚠️ Unga xabar yuborib bo'lmadi (botga hali /start bosmagan)."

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


async def top_movie_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return

    code = query.data.split(":", 1)[1].strip()
    if not code:
        await query.answer("❌ Kod noto'g'ri.", show_alert=True)
        return

    if not await check_subscription(update, context, pending=code):
        await query.answer("📢 Avval kanalga a'zo bo'ling.")
        return

    if not get_movies(code, count_view=False):
        await query.answer("❌ Kino topilmadi.", show_alert=True)
        return

    await query.answer("🎬 Yuborilmoqda...")
    await send_movie_part(update, context, code, 0)


async def info_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    fields = [x.strip() for x in update.message.text.partition(" ")[2].split("|")]
    if len(fields) not in (4, 5) or not update_movie_info(*fields[:4]):
        await update.message.reply_text("Format: /info 12 | jangari | AQSh | 2024 | O'zbek")
        return
    if len(fields) == 5 and fields[4]:
        set_movie_lang(fields[0], fields[4])
    await update.message.reply_text("✅ Ma'lumot saqlandi.")


async def set_menu(bot):
    if WEBAPP_URL.startswith("https://"):
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp("🎬 Katalog", WebAppInfo(WEBAPP_URL)))
        except TelegramError as e:
            logger.warning(f"Menu tugmasi o'rnatilmadi: {e}")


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
    return None


async def stray_control(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ℹ️ Hozir faol amal yo'q.", reply_markup=admin_reply_keyboard())


async def stale_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("Bu tugma eskirgan. Menyudan qaytadan oching.", show_alert=True)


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
        bot_username = await get_bot_username(context)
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
        keyboard = []
        row = []
        seen_codes = set()
        idx_num = 0

        for m in top:
            code = str(m["code"]).strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            idx_num += 1
            msg += f"{idx_num}. <b>{esc(m['name'])}</b> — Kod: <code>{esc(code)}</code> (👁 {m['views']} marta)\n"

            cb = f"top_movie:{code}"
            if len(cb.encode("utf-8")) <= 64:
                row.append(InlineKeyboardButton(f"🎬 #{code}", callback_data=cb))
                if len(row) == 5:
                    keyboard.append(row)
                    row = []

        if row:
            keyboard.append(row)

        await update.message.reply_text(
            msg,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
        )
        return

    if text == BTN_HELP:
        await update.message.reply_text("❓ Kinoni topish uchun uning kodini yuboring.")
        return

    if len(text) > 64 or not get_movies(text, count_view=False):
        await update.message.reply_text("❌ <b>Bunday kodli kino topilmadi.</b>", parse_mode="HTML")
        return

    await send_movie_part(update, context, text, 0)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Kutilmagan xato:", exc_info=context.error)


class HealthHandler(BaseHTTPRequestHandler):
    def _respond(self, with_body, method="GET"):
        length = int(self.headers.get("Content-Length", "0") or 0)
        req_body = self.rfile.read(length) if length > 0 else b""
        status, headers, body = respond(
            self.path,
            self.headers.get("Range"),
            method=method,
            body_bytes=req_body,
            init_data_header=self.headers.get("X-Telegram-Init-Data", ""),
        )
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self):
        self._respond(True, "GET")

    def do_POST(self):
        self._respond(True, "POST")

    def do_OPTIONS(self):
        self._respond(False, "OPTIONS")

    def do_HEAD(self):
        self._respond(False, "HEAD")

    def log_message(self, *args):
        pass


def start_health_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info(f"Health server {PORT}-portda ishga tushdi")


async def post_init(application: Application):
    await application.bot.delete_webhook(drop_pending_updates=False)
    await set_menu(application.bot)


def webhook_secret():
    return hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:48]


async def run_webhook_mode(application: Application):
    import tornado.web

    render_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not render_url:
        raise RuntimeError("Webhook rejimi uchun RENDER_EXTERNAL_URL kerak.")
    secret = webhook_secret()

    class SiteHandler(tornado.web.RequestHandler):
        async def _handle(self, method):
            status, headers, body = await asyncio.to_thread(
                respond,
                self.request.uri,
                self.request.headers.get("Range"),
                method,
                self.request.body or b"",
                self.request.headers.get("X-Telegram-Init-Data", ""),
            )
            self.set_status(status)
            for k, v in headers.items():
                self.set_header(k, v)
            if method != "HEAD":
                self.write(body)

        async def get(self):
            await self._handle("GET")

        async def post(self):
            await self._handle("POST")

        async def options(self):
            await self._handle("OPTIONS")

        async def head(self):
            await self._handle("HEAD")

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
        (WEBHOOK_PATH, TelegramHandler),
        (r"/.*", SiteHandler),
    ])

    await application.initialize()
    await application.start()
    await set_menu(application.bot)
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
        builder = builder.post_init(post_init)
    application = builder.build()

    admin_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(movie_entry, pattern=r"^(movie_add|serial_add|serial_add_part|movie_edit|movie_poster|movie_del)$"),
            CallbackQueryHandler(channel_add_entry, pattern=r"^addch_(base|sub|request)$"),
            CallbackQueryHandler(admin_add_entry, pattern=r"^adm_add$"),
            MessageHandler(filters.UpdateType.MESSAGE & ADMIN_FILTER & ADMIN_MENU_RE, admin_menu_entry),
        ],
        states={
            ADD_CODE: [MessageHandler(TEXT_INPUT, receive_add_code)],
            ADD_NAME: [MessageHandler(TEXT_INPUT, receive_add_name)],
            ADD_LANG: [MessageHandler(TEXT_INPUT, receive_add_lang)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.Regex(rx([BTN_FINISH])), finish_add_movie),
                MessageHandler(MEDIA_INPUT, receive_add_media),
            ],
            SERIAL_PART_CODE: [MessageHandler(TEXT_INPUT, receive_serial_part_code)],
            SERIAL_PART_MEDIA: [
                CommandHandler("tugatish", finish_serial_part),
                MessageHandler(filters.Regex(rx([BTN_FINISH])), finish_serial_part),
                MessageHandler(MEDIA_INPUT, receive_serial_part_media),
            ],
            EDIT_CODE: [MessageHandler(TEXT_INPUT, receive_edit_code)],
            EDIT_NEW_NAME: [MessageHandler(TEXT_INPUT, receive_new_name)],
            POSTER_CODE: [MessageHandler(TEXT_INPUT, receive_poster_code)],
            POSTER_URL: [MessageHandler(TEXT_INPUT | filters.PHOTO, receive_poster_url)],
            DEL_MOVIE_CODE: [MessageHandler(TEXT_INPUT, receive_delete_code)],
            ADD_CHANNEL_ID: [MessageHandler(TEXT_INPUT, receive_new_channel)],
            BROADCAST_MSG: [MessageHandler(BROADCAST_INPUT, receive_broadcast_message)],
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
    extras_init()
    application.add_handler(CallbackQueryHandler(rate_callback, pattern=r"^rt:[^:]+:[0-5]$"))
    vip.register(application, is_admin, ADMIN_ID_INT, ADMIN_MENU)

    private = filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE
    application.add_handler(CommandHandler("start", start, filters=private))
    application.add_handler(CommandHandler("info", info_command, filters=private & ADMIN_FILTER))

    application.add_handler(CallbackQueryHandler(
        channel_callback, pattern=r"^(ch_(base|sub|request)|back_to_channels|delch_|rmch_|statch_)"))
    application.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^(adm_list|adm_menu|adm_del|rmadm_\d+)$"))
    application.add_handler(CallbackQueryHandler(refresh_stats_callback, pattern=r"^refresh_stats$"))
    application.add_handler(CallbackQueryHandler(movie_stats_callback, pattern=r"^movie_stats$"))
    application.add_handler(CallbackQueryHandler(top_movie_callback, pattern=r"^top_movie:.+$"))
    application.add_handler(CallbackQueryHandler(next_part_callback, pattern=r"^part:[^:]+:\d+$"))
    application.add_handler(CallbackQueryHandler(episodes_callback, pattern=r"^(noop|(pg|ls):[^:]+:\d+)$"))
    application.add_handler(CallbackQueryHandler(check_sub_callback, pattern=r"^check_sub(:.*)?$"))

    application.add_handler(ChatJoinRequestHandler(join_request_handler))
    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post_handler))

    application.add_handler(MessageHandler(ADMIN_FILTER & filters.Regex(rx([BTN_CANCEL, BTN_FINISH])), stray_control))
    application.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, handle_message))

    application.add_handler(CallbackQueryHandler(stale_callback))
    application.add_error_handler(error_handler)

    return application


def seed_channels():
    if REQUIRED_CHANNELS and not get_channels_by_type("sub"):
        for ch in REQUIRED_CHANNELS:
            add_channel_to_db("sub", ch, ch, "")


def main():
    if BOT_MODE == "webhook":
        init_database()
        seed_channels()
        EXTRA_ADMINS.update(get_admin_ids())
        application = build_application()
        asyncio.run(run_webhook_mode(application))
    else:
        start_health_server()
        init_database()
        seed_channels()
        EXTRA_ADMINS.update(get_admin_ids())
        application = build_application()
        application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
    
