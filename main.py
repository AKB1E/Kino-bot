import os
import io
import json
import html
import asyncio
import logging
from contextlib import contextmanager
from datetime import datetime

import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extras import RealDictCursor, execute_values

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Forbidden, RetryAfter, TelegramError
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

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
# httpx loglarda bot tokenini ochiq yozib yuboradi, shuning uchun o'chiramiz
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# =========================================================
# HOLATLAR (CONVERSATION STATES)
# =========================================================

ADD_CODE, ADD_NAME, ADD_MEDIA = range(1, 4)
DELETE_CODE = 4
BROADCAST_MSG = 5
RESTORE_FILE = 6

CANCEL_FILTER = filters.Regex("^❌ Bekor qilish$")

# =========================================================
# MA'LUMOTLAR BAZASI (PostgreSQL, connection pool)
# =========================================================

_pool = None


def get_pool():
    global _pool
    if _pool is None:
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL o'rnatilmagan (Render > Environment).")
        _pool = pg_pool.ThreadedConnectionPool(
            1,
            5,
            DATABASE_URL,
            sslmode="require",
            cursor_factory=RealDictCursor,
            connect_timeout=15,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
        )
    return _pool


@contextmanager
def db():
    """Bazaga ulanish va kursor beradi. Oxirida commit qiladi."""
    p = get_pool()
    conn = p.getconn()
    broken = False
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        raise
    except Exception:
        try:
            conn.rollback()
        except Exception:
            broken = True
        raise
    finally:
        p.putconn(conn, close=broken or bool(conn.closed))


def _with_retry(fn, *args):
    # Neon uxlab qolganda eski ulanish uzilgan bo'lishi mumkin: bir marta qayta urinamiz
    for attempt in range(2):
        try:
            return fn(*args)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if attempt == 1:
                raise


async def adb(fn, *args):
    """Sinxron baza funksiyasini botni to'xtatmasdan alohida oqimda ishga tushiradi."""
    return await asyncio.to_thread(_with_retry, fn, *args)


def init_database():
    with db() as cur:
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
                views INT DEFAULT 0
            );
            ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT DEFAULT 0;
            ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS views INT DEFAULT 0;
            CREATE INDEX IF NOT EXISTS idx_movies_code ON movies(code);
        """)


def _save_user(user_id, first_name, username, referrer_id):
    with db() as cur:
        cur.execute("""
            INSERT INTO users (user_id, first_name, username, referred_by)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET first_name = EXCLUDED.first_name, username = EXCLUDED.username;
        """, (user_id, first_name, username, referrer_id))


async def ensure_user(user, context, referrer_id=0):
    """Foydalanuvchini saqlaydi. Allaqachon ko'rilgan bo'lsa, bazaga qayta yozmaydi."""
    seen = context.application.bot_data.setdefault("seen_users", set())
    if referrer_id == 0 and user.id in seen:
        return
    await adb(_save_user, user.id, user.first_name or "", user.username or "", referrer_id)
    seen.add(user.id)


def _get_movies(code):
    with db() as cur:
        cur.execute("SELECT * FROM movies WHERE code = %s ORDER BY id", (str(code).strip(),))
        return cur.fetchall()


def _add_view(code):
    """Ko'rishni faqat kinoning birinchi qatoriga yozadi (post soniga bog'liq emas)."""
    with db() as cur:
        cur.execute("""
            UPDATE movies SET views = views + 1
            WHERE id = (SELECT MIN(id) FROM movies WHERE code = %s)
            RETURNING views;
        """, (str(code).strip(),))
        row = cur.fetchone()
        return row["views"] if row else 0


def _get_top_movies():
    with db() as cur:
        cur.execute("""
            SELECT code, name, views FROM (
                SELECT DISTINCT ON (code) code, name, views
                FROM movies ORDER BY code, id
            ) t
            ORDER BY views DESC
            LIMIT 10;
        """)
        return cur.fetchall()


def _movie_exists(code):
    with db() as cur:
        cur.execute("SELECT 1 FROM movies WHERE code = %s LIMIT 1", (str(code).strip(),))
        return cur.fetchone() is not None


def _save_movies(code, name, media_list):
    code = str(code).strip()
    with db() as cur:
        # Eski kodni almashtirsak, ko'rishlar soni yo'qolmasligi uchun saqlab qo'yamiz
        cur.execute("SELECT views FROM movies WHERE code = %s ORDER BY id LIMIT 1", (code,))
        old = cur.fetchone()
        old_views = old["views"] if old else 0

        cur.execute("DELETE FROM movies WHERE code = %s", (code,))
        for i, item in enumerate(media_list):
            cur.execute("""
                INSERT INTO movies (code, name, media_type, file_id, caption, views)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (code, name, item["type"], item["file_id"], item["caption"],
                  old_views if i == 0 else 0))


def _delete_movie(code):
    with db() as cur:
        cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
        return cur.rowcount > 0


def _get_all_user_ids():
    with db() as cur:
        cur.execute("SELECT user_id FROM users;")
        return [u["user_id"] for u in cur.fetchall()]


def _get_stats(user_id):
    with db() as cur:
        cur.execute("SELECT COUNT(*) FROM users;")
        u_count = cur.fetchone()["count"]
        cur.execute("SELECT COUNT(DISTINCT code) FROM movies;")
        m_count = cur.fetchone()["count"]
        cur.execute("SELECT COUNT(*) FROM users WHERE referred_by = %s;", (user_id,))
        ref_count = cur.fetchone()["count"]
        cur.execute("SELECT COUNT(*) FROM users WHERE joined_at >= CURRENT_DATE;")
        today_count = cur.fetchone()["count"]
    return u_count, m_count, ref_count, today_count


def _export_all():
    with db() as cur:
        cur.execute("SELECT user_id, first_name, username, referred_by, joined_at FROM users ORDER BY joined_at;")
        users = cur.fetchall()
        cur.execute("SELECT code, name, media_type, file_id, caption, views FROM movies ORDER BY id;")
        movies = cur.fetchall()
    return {
        "version": 1,
        "exported_at": datetime.utcnow().isoformat(),
        "users": [dict(u) for u in users],
        "movies": [dict(m) for m in movies],
    }


def _import_all(data):
    users = data.get("users", [])
    movies = data.get("movies", [])
    skipped_codes = set()

    with db() as cur:
        if users:
            rows = [
                (
                    int(u["user_id"]),
                    u.get("first_name") or "",
                    u.get("username") or "",
                    int(u.get("referred_by") or 0),
                    u.get("joined_at"),
                )
                for u in users
            ]
            execute_values(
                cur,
                "INSERT INTO users (user_id, first_name, username, referred_by, joined_at) VALUES %s "
                "ON CONFLICT (user_id) DO NOTHING",
                rows,
                template="(%s, %s, %s, %s, COALESCE(%s::timestamp, CURRENT_TIMESTAMP))",
            )

        cur.execute("SELECT DISTINCT code FROM movies;")
        existing = {r["code"] for r in cur.fetchall()}

        movie_rows = []
        for m in movies:
            code = str(m["code"]).strip()
            if code in existing:
                skipped_codes.add(code)
                continue
            movie_rows.append((
                code,
                m.get("name") or "",
                m.get("media_type") or "text",
                m.get("file_id") or "",
                m.get("caption") or "",
                int(m.get("views") or 0),
            ))
        if movie_rows:
            execute_values(
                cur,
                "INSERT INTO movies (code, name, media_type, file_id, caption, views) VALUES %s",
                movie_rows,
            )

    return len(users), len(movie_rows), len(skipped_codes)


def is_admin(user_id):
    return str(user_id) == str(ADMIN_ID)


# =========================================================
# TUGMALAR
# =========================================================

def main_user_keyboard():
    return ReplyKeyboardMarkup(
        [
            ["🔥 Top Kinolar", "🔗 Taklif havolasi"],
            ["📊 Statistika", "❓ Yordam"],
        ],
        resize_keyboard=True,
    )


def admin_reply_keyboard():
    return ReplyKeyboardMarkup(
        [
            ["➕ Kino qo'shish", "🗑 Kino o'chirish"],
            ["📢 Xabar tarqatish", "📊 Statistika"],
            ["💾 Zaxira nusxa", "♻️ Tiklash"],
            ["❌ Bekor qilish"],
        ],
        resize_keyboard=True,
    )


# =========================================================
# MAJBURIY OBUNA
# =========================================================

async def get_not_joined(context: ContextTypes.DEFAULT_TYPE, user_id):
    not_joined = []
    for channel in REQUIRED_CHANNELS or []:
        try:
            member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
            if member.status in ("left", "kicked"):
                not_joined.append(channel)
        except Exception as e:
            # Odatda bot kanalda admin emas. Foydalanuvchini to'smaymiz, lekin logga yozamiz
            logger.warning(f"Kanal tekshirish xatosi {channel}: {e}")
    return not_joined


async def check_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not REQUIRED_CHANNELS or is_admin(user.id):
        return True

    not_joined = await get_not_joined(context, user.id)
    if not not_joined:
        return True

    buttons = []
    for channel in not_joined:
        clean = str(channel).replace("@", "")
        buttons.append([InlineKeyboardButton(f"📢 {channel}", url=f"https://t.me/{clean}")])
    buttons.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_subscription")])

    text = "📢 <b>Botdan foydalanish uchun quyidagi kanallarga a’zo bo‘ling:</b>"
    await update.effective_message.reply_text(
        text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons)
    )
    return False


async def check_sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user

    if not is_admin(user.id):
        not_joined = await get_not_joined(context, user.id)
        if not_joined:
            await query.answer("❌ Hali barcha kanallarga a’zo bo‘lmadingiz.", show_alert=True)
            return

    await query.answer("✅ A'zolik tasdiqlandi!")
    await query.message.edit_text(
        "✅ <b>A’zolik tasdiqlandi!</b>\n\n🔢 Endi kino kodini yuboring.", parse_mode="HTML"
    )

    # Havola orqali kelgan bo'lsa, kutib turgan kinoni yuboramiz
    pending = context.user_data.pop("pending_code", None)
    if pending:
        movies = await adb(_get_movies, pending)
        if movies:
            await send_movies_to_user(update, context, movies)


# =========================================================
# KINOLARNI YUBORISH
# =========================================================

def build_caption(original, extra, limit):
    original = original or ""
    text = html.escape(original)
    while len(text) + len(extra) > limit and original:
        cut = max(10, len(text) + len(extra) - limit)
        original = original[:-cut]
        text = html.escape(original)
    return (text + extra).strip()


async def send_movies_to_user(update: Update, context: ContextTypes.DEFAULT_TYPE, movies):
    msg = update.effective_message
    bot_username = context.bot.username

    code = movies[0]["code"]
    name = movies[0]["name"]
    views = await adb(_add_view, code)

    extra = (
        f"\n\n🎬 <b>Nomi:</b> {html.escape(name)}\n"
        f"🔢 <b>Kodi:</b> <code>{html.escape(code)}</code>\n"
        f"👁 <b>Ko'rildi:</b> {views} marta\n"
        f"🤖 <b>Botimiz:</b> @{bot_username}"
    )

    for m in movies:
        m_type = m["media_type"]
        f_id = m["file_id"]
        limit = 4096 if m_type == "text" else 1024
        caption = build_caption(m["caption"], extra, limit)

        try:
            if m_type == "video":
                await msg.reply_video(video=f_id, caption=caption, parse_mode="HTML")
            elif m_type == "photo":
                await msg.reply_photo(photo=f_id, caption=caption, parse_mode="HTML")
            elif m_type == "document":
                await msg.reply_document(document=f_id, caption=caption, parse_mode="HTML")
            elif m_type == "animation":
                await msg.reply_animation(animation=f_id, caption=caption, parse_mode="HTML")
            elif m_type == "audio":
                await msg.reply_audio(audio=f_id, caption=caption, parse_mode="HTML")
            elif m_type == "text":
                await msg.reply_text(text=caption, parse_mode="HTML")
        except TelegramError as e:
            logger.warning(f"Kino yuborishda xato (kod {code}): {e}")


# =========================================================
# START VA DEEP LINKING
# =========================================================
# Yangi havolalar:  ?start=kino_5  (kino)  va  ?start=ref_123  (taklif)
# Eski havolalar (?start=5) ham ishlaydi: avval kino kodi deb qaraladi.

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    arg = context.args[0] if context.args else ""

    movie_code = None
    referrer_id = 0

    if arg.startswith("kino_"):
        movie_code = arg[5:]
    elif arg.startswith("ref_"):
        r = arg[4:]
        if r.isdigit() and int(r) != user.id:
            referrer_id = int(r)
    elif arg:
        if await adb(_movie_exists, arg):
            movie_code = arg
        elif arg.isdigit() and int(arg) != user.id:
            referrer_id = int(arg)

    await ensure_user(user, context, referrer_id)

    if movie_code:
        movies = await adb(_get_movies, movie_code)
        if movies:
            if not await check_subscription(update, context):
                context.user_data["pending_code"] = movie_code
                return
            await send_movies_to_user(update, context, movies)
            return

    if not await check_subscription(update, context):
        return

    if is_admin(user.id):
        await update.message.reply_text(
            "👑 <b>Admin paneliga xush kelibsiz!</b>",
            parse_mode="HTML",
            reply_markup=admin_reply_keyboard(),
        )
    else:
        await update.message.reply_text(
            f"🎬 <b>Xush kelibsiz, {html.escape(user.first_name or '')}!</b>\n\n"
            "🔢 Kino <b>kodini</b> (raqamini) yuboring, men sizga kinoni topib beraman.",
            parse_mode="HTML",
            reply_markup=main_user_keyboard(),
        )


# =========================================================
# MATNLI XABARLAR VA KOD ORQALI QIDIRISH
# =========================================================

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user = update.effective_user
    await ensure_user(user, context)

    if not await check_subscription(update, context):
        return

    text = update.message.text.strip()

    if text == "📊 Statistika":
        u_count, m_count, ref_count, today_count = await adb(_get_stats, user.id)
        msg = (
            f"📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{u_count} ta</b>\n"
            f"🎬 Bazadagi kinolar: <b>{m_count} ta</b>\n"
            f"👥 Siz taklif qilgan do'stlar: <b>{ref_count} ta</b>"
        )
        if is_admin(user.id):
            msg += f"\n🆕 Bugun qo'shilganlar: <b>{today_count} ta</b>"
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    elif text == "🔗 Taklif havolasi":
        ref_link = f"https://t.me/{context.bot.username}?start=ref_{user.id}"
        await update.message.reply_text(
            f"🔗 <b>Sizning shaxsiy taklif havolangiz:</b>\n\n<code>{ref_link}</code>\n\n"
            "Ushbu havolani do'stlaringizga yuboring va ularni botga taklif qiling!",
            parse_mode="HTML",
        )
        return

    elif text == "🔥 Top Kinolar":
        top = await adb(_get_top_movies)
        if not top:
            await update.message.reply_text("❌ Hozircha kinolar mavjud emas.")
            return

        msg = "🔥 <b>ENG KO'P KO'RILGAN TOP-10 KINOLAR:</b>\n\n"
        for idx, m in enumerate(top, 1):
            msg += (
                f"{idx}. <b>{html.escape(m['name'])}</b> — Kod: "
                f"<code>{html.escape(m['code'])}</code> (👁 {m['views']} marta)\n"
            )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    elif text == "❓ Yordam":
        await update.message.reply_text(
            "❓ <b>Botdan foydalanish yordami:</b>\n\n"
            "• Kinoni topish uchun uning <b>kodini</b> (masalan: <code>1</code>) yuboring.\n"
            "• Taklif havolasi orqali do'stlaringizni taklif qiling.",
            parse_mode="HTML",
        )
        return

    movies = await adb(_get_movies, text)
    if not movies:
        await update.message.reply_text(
            "❌ <b>Bunday kodli kino topilmadi.</b>\nIltimos, kino kodini to'g'ri yuboring.",
            parse_mode="HTML",
        )
        return

    await send_movies_to_user(update, context, movies)


# =========================================================
# BROADCAST (ADMIN XABAR TARQATISH) - fonda ishlaydi
# =========================================================

async def broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

        await update.message.reply_text(
        "📢 <b>Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni yuboring:</b>",
        parse_mode="HTML",
    )
    return BROADCAST_MSG


async def run_broadcast(bot, admin_chat_id, src_chat_id, src_msg_id):
    users = await adb(_get_all_user_ids)
    sent, failed = 0, 0

    for uid in users:
        for attempt in range(2):
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=src_chat_id, message_id=src_msg_id)
                sent += 1
                break
            except RetryAfter as e:
                wait = e.retry_after
                wait = wait.total_seconds() if hasattr(wait, "total_seconds") else wait
                await asyncio.sleep(wait + 1)
                if attempt == 1:
                    failed += 1
            except Forbidden:
                failed += 1
                break
            except TelegramError:
                failed += 1
                break
        await asyncio.sleep(0.05)  # Telegram limiti: soniyasiga ~30 ta xabar

    await bot.send_message(
        chat_id=admin_chat_id,
        text=(
            f"✅ <b>Xabar tarqatildi!</b>\n\n"
            f"🟢 Muvaffaqiyatli: <b>{sent} ta</b>\n"
            f"🔴 Etib bormadi (bloklagan): <b>{failed} ta</b>"
        ),
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard(),
    )


async def broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    context.application.create_task(
        run_broadcast(context.bot, msg.chat_id, msg.chat_id, msg.message_id)
    )
    await msg.reply_text(
        "⏳ Xabar tarqatish fonda boshlandi. Tugagach, natijani yuboraman.",
        reply_markup=admin_reply_keyboard(),
    )
    return ConversationHandler.END


# =========================================================
# KINO QO'SHISH VA O'CHIRISH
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

    warn = ""
    if await adb(_movie_exists, code):
        warn = ("\n\n⚠️ <b>Diqqat:</b> bu kod band. Davom etsangiz, eski kino "
                "yangisi bilan almashtiriladi (ko'rishlar soni saqlanadi).")

    await update.message.reply_text(
        "🎬 <b>Endi kino nomini yuboring:</b>" + warn, parse_mode="HTML"
    )
    return ADD_NAME


async def receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    context.user_data["temp_name"] = name

    await update.message.reply_text(
        f"🎬 <b>{html.escape(name)}</b>\n\n"
        "Endi ushbu kino uchun video, rasm, fayl yoki post yuboring.\n\n"
        "Tugatgach:\n/tugatish yozing.",
        parse_mode="HTML",
    )
    return ADD_MEDIA


async def receive_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    caption = msg.caption or ""

    if msg.video:
        file_id, media_type = msg.video.file_id, "video"
    elif msg.photo:
        file_id, media_type = msg.photo[-1].file_id, "photo"
    elif msg.document:
        file_id, media_type = msg.document.file_id, "document"
    elif msg.animation:
        file_id, media_type = msg.animation.file_id, "animation"
    elif msg.audio:
        file_id, media_type = msg.audio.file_id, "audio"
    elif msg.text:
        file_id, media_type, caption = "", "text", msg.text
    else:
        await msg.reply_text("❌ Bu turdagi xabar qo'llab-quvvatlanmaydi. Video, rasm, fayl yoki matn yuboring.")
        return ADD_MEDIA

    media_list = context.user_data.setdefault("temp_media_list", [])
    media_list.append({"file_id": file_id, "type": media_type, "caption": caption})

    await msg.reply_text(
        f"🎬 <b>Post/Media qo'shildi: {len(media_list)}</b>\n\nYana yuboring yoki /tugatish yozing.",
        parse_mode="HTML",
    )
    return ADD_MEDIA


async def finish_add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = context.user_data.get("temp_code")
    name = context.user_data.get("temp_name")
    media_list = context.user_data.get("temp_media_list", [])

    if not media_list or not code:
        await update.message.reply_text("❌ Hech qanday media yuborilmadi.", reply_markup=admin_reply_keyboard())
        context.user_data.clear()
        return ConversationHandler.END

    await adb(_save_movies, code, name, media_list)
    count = len(media_list)
    context.user_data.clear()

    await update.message.reply_text(
        f"✅ <b>Kino muvaffaqiyatli saqlandi!</b>\n\n"
        f"🔢 Kod: {html.escape(code)}\n"
        f"🎬 Nomi: {html.escape(name)}\n"
        f"📦 Biriktirilgan postlar: {count}",
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard(),
    )
    return ConversationHandler.END


async def admin_delete_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text("🗑 <b>O'chiriladigan kino kodini yuboring:</b>", parse_mode="HTML")
    return DELETE_CODE


async def admin_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip()
    if await adb(_delete_movie, code):
        await update.message.reply_text(
            f"✅ <code>{html.escape(code)}</code> kodli kino bazadan o'chirildi!",
            parse_mode="HTML",
            reply_markup=admin_reply_keyboard(),
        )
    else:
        await update.message.reply_text("❌ Bunday kodli kino topilmadi.", reply_markup=admin_reply_keyboard())
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "❌ Jarayon bekor qilindi.",
        reply_markup=admin_reply_keyboard() if is_admin(update.effective_user.id) else main_user_keyboard(),
    )
    return ConversationHandler.END


# =========================================================
# ZAXIRA NUSXA (BACKUP) VA TIKLASH (RESTORE)
# =========================================================

async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    await update.message.reply_text("⏳ Zaxira nusxa tayyorlanmoqda...")
    data = await adb(_export_all)
    raw = json.dumps(data, ensure_ascii=False, indent=1, default=str).encode("utf-8")

    filename = f"kino_backup_{datetime.utcnow().strftime('%Y%m%d_%H%M')}.json"
    await update.message.reply_document(
        document=io.BytesIO(raw),
        filename=filename,
        caption=(
            f"💾 Zaxira nusxa tayyor.\n"
            f"👥 Foydalanuvchilar: {len(data['users'])}\n"
            f"🎬 Kino postlari: {len(data['movies'])}\n\n"
            "Faylni xavfsiz joyda saqlang."
        ),
    )


async def restore_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await update.message.reply_text(
        "♻️ <b>Zaxira faylini (.json) yuboring.</b>\n\n"
        "Bazada allaqachon bor kodlar va foydalanuvchilar o'tkazib yuboriladi.\n"
        "Bekor qilish uchun ❌ Bekor qilish tugmasini bosing.",
        parse_mode="HTML",
    )
    return RESTORE_FILE


async def restore_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await update.message.reply_text("❌ Fayl juda katta (20 MB dan oshmasligi kerak).")
        return RESTORE_FILE

    try:
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or ("users" not in data and "movies" not in data):
            raise ValueError("Noto'g'ri format")
    except Exception as e:
        logger.warning(f"Restore faylini o'qishda xato: {e}")
        await update.message.reply_text(
            "❌ Faylni o'qib bo'lmadi. /backup orqali olingan .json faylni yuboring."
        )
        return RESTORE_FILE

    try:
        n_users, n_movies, n_skipped = await adb(_import_all, data)
    except Exception as e:
        logger.exception("Restore xatosi")
        await update.message.reply_text(f"❌ Tiklashda xato: {html.escape(str(e))}")
        return ConversationHandler.END

    await update.message.reply_text(
        f"✅ <b>Tiklash tugadi!</b>\n\n"
        f"👥 Fayldagi foydalanuvchilar: {n_users}\n"
        f"🎬 Qo'shilgan kino postlari: {n_movies}\n"
        f"⏭ O'tkazib yuborilgan kodlar (bazada bor edi): {n_skipped}",
        parse_mode="HTML",
        reply_markup=admin_reply_keyboard(),
    )
    return ConversationHandler.END


async def restore_wrong(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("❌ Iltimos, .json zaxira faylini yuboring yoki ❌ Bekor qilish ni bosing.")
    return RESTORE_FILE


# =========================================================
# XATOLARNI USHLASH
# =========================================================

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Kutilmagan xato:", exc_info=context.error)
    try:
        await context.bot.send_message(
            chat_id=int(ADMIN_ID),
            text=f"⚠️ Botda xato: {html.escape(str(context.error))[:500]}",
            parse_mode="HTML",
        )
    except Exception:
        pass


# =========================================================
# MAIN
# =========================================================

def main():
    init_database()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(check_sub_callback, pattern="^check_subscription$"))

    text_no_cancel = filters.TEXT & ~filters.COMMAND & ~CANCEL_FILTER

    fallbacks = [
        CommandHandler("cancel", cancel),
        MessageHandler(CANCEL_FILTER, cancel),
    ]

    add_movie_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^➕ Kino qo'shish$"), admin_add_start)],
        states={
            ADD_CODE: [MessageHandler(text_no_cancel, receive_code)],
            ADD_NAME: [MessageHandler(text_no_cancel, receive_name)],
            ADD_MEDIA: [
                CommandHandler("tugatish", finish_add_movie),
                MessageHandler(filters.ALL & ~filters.COMMAND & ~CANCEL_FILTER, receive_media),
            ],
        },
        fallbacks=fallbacks,
    )

    delete_movie_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^🗑 Kino o'chirish$"), admin_delete_start)],
        states={DELETE_CODE: [MessageHandler(text_no_cancel, admin_delete_confirm)]},
        fallbacks=fallbacks,
    )

    broadcast_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^📢 Xabar tarqatish$"), broadcast_start)],
        states={
            BROADCAST_MSG: [MessageHandler(filters.ALL & ~filters.COMMAND & ~CANCEL_FILTER, broadcast_send)]
        },
        fallbacks=fallbacks,
    )

    restore_handler = ConversationHandler(
        entry_points=[
            CommandHandler("restore", restore_start),
            MessageHandler(filters.Regex("^♻️ Tiklash$"), restore_start),
        ],
        states={
            RESTORE_FILE: [
                MessageHandler(filters.Document.ALL, restore_receive),
                MessageHandler(filters.ALL & ~filters.COMMAND & ~CANCEL_FILTER, restore_wrong),
            ]
        },
        fallbacks=fallbacks,
    )

    application.add_handler(add_movie_handler)
    application.add_handler(delete_movie_handler)
    application.add_handler(broadcast_handler)
    application.add_handler(restore_handler)

    application.add_handler(CommandHandler("backup", backup_cmd))
    application.add_handler(MessageHandler(filters.Regex("^💾 Zaxira nusxa$"), backup_cmd))

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_error_handler(error_handler)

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
