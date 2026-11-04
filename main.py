"""
Ma'lumotlar ombori.

PostgreSQL (Neon) asosiy saqlash joyi, lekin bot ishlayotganda hamma narsa
xotirada (kesh) turadi. Shuning uchun baza deyarli uyg'onmaydi va Neon'ning
bepul soatlari tejaladi:

  - o'qish: faqat xotiradan (bot ishga tushganda bir marta yuklanadi)
  - ko'rishlar va yangi foydalanuvchilar: xotirada yig'iladi va har
    FLUSH_MINUTES daqiqada bir marta bazaga yoziladi
  - admin o'zgarishlari (kino, kanal, sozlama): darhol bazaga yoziladi
"""

import os
import random
import asyncio
import logging
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extras import RealDictCursor, execute_values

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL")

MOVIE_COLUMNS = "id, code, name, media_type, file_id, caption, views, src_chat, src_msg"


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# =========================================================
# ULANISH (connection pool)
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


# =========================================================
# JADVALLAR
# =========================================================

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
            CREATE TABLE IF NOT EXISTS channels (
                chat TEXT PRIMARY KEY,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT DEFAULT 0;
            ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS views INT DEFAULT 0;
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS src_chat BIGINT DEFAULT 0;
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS src_msg BIGINT DEFAULT 0;
            CREATE INDEX IF NOT EXISTS idx_movies_code ON movies(code);
        """)


# =========================================================
# BAZA FUNKSIYALARI (sinxron, adb() orqali chaqiriladi)
# =========================================================

def read_all():
    """Hamma narsani bazadan o'qiydi (bot ishga tushganda va tiklashdan keyin)."""
    with db() as cur:
        cur.execute(f"SELECT {MOVIE_COLUMNS} FROM movies ORDER BY id")
        movies = [dict(r) for r in cur.fetchall()]

        users = []
        cur.execute("SELECT user_id, referred_by, joined_at FROM users")
        for r in cur:
            users.append((r["user_id"], r["referred_by"] or 0, r["joined_at"]))

        cur.execute("SELECT chat FROM channels ORDER BY added_at, chat")
        channels = [r["chat"] for r in cur.fetchall()]

        cur.execute("SELECT key, value FROM settings")
        settings = {r["key"]: r["value"] for r in cur.fetchall()}

    return {"movies": movies, "users": users, "channels": channels, "settings": settings}


def _write_pending(snap):
    views, users = snap
    with db() as cur:
        if users:
            execute_values(
                cur,
                "INSERT INTO users (user_id, first_name, username, referred_by, joined_at) VALUES %s "
                "ON CONFLICT (user_id) DO NOTHING",
                list(users.values()),
            )
        for code, delta in views.items():
            cur.execute("""
                UPDATE movies SET views = COALESCE(views, 0) + %s
                WHERE id = (SELECT MIN(id) FROM movies WHERE code = %s)
            """, (delta, code))


def _save_movies(code, name, media_list):
    with db() as cur:
        # Eski kodni almashtirsak, ko'rishlar soni yo'qolmasligi uchun saqlab qo'yamiz
        cur.execute("SELECT views FROM movies WHERE code = %s ORDER BY id LIMIT 1", (code,))
        old = cur.fetchone()
        old_views = (old["views"] or 0) if old else 0

        cur.execute("DELETE FROM movies WHERE code = %s", (code,))
        for i, item in enumerate(media_list):
            cur.execute("""
                INSERT INTO movies (code, name, media_type, file_id, caption, views, src_chat, src_msg)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                code, name, item["type"], item["file_id"], item["caption"],
                old_views if i == 0 else 0,
                int(item.get("src_chat") or 0), int(item.get("src_msg") or 0),
            ))

        cur.execute(f"SELECT {MOVIE_COLUMNS} FROM movies WHERE code = %s ORDER BY id", (code,))
        rows = [dict(r) for r in cur.fetchall()]
    return old_views, rows


def _delete_movie(code):
    with db() as cur:
        cur.execute("DELETE FROM movies WHERE code = %s", (code,))
        return cur.rowcount > 0


def _write_src(updates):
    with db() as cur:
        for row_id, chat, msg in updates:
            cur.execute(
                "UPDATE movies SET src_chat = %s, src_msg = %s WHERE id = %s",
                (chat, msg, row_id),
            )


def _add_channel(chat):
    with db() as cur:
        cur.execute("INSERT INTO channels (chat) VALUES (%s) ON CONFLICT (chat) DO NOTHING", (chat,))


def _remove_channel(chat):
    with db() as cur:
        cur.execute("DELETE FROM channels WHERE chat = %s", (chat,))


def _set_setting(key, value):
    with db() as cur:
        cur.execute("""
            INSERT INTO settings (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (key, str(value)))


def export_all():
    with db() as cur:
        cur.execute("SELECT user_id, first_name, username, referred_by, joined_at FROM users ORDER BY joined_at")
        users = [dict(u) for u in cur.fetchall()]
        cur.execute("SELECT code, name, media_type, file_id, caption, views, src_chat, src_msg FROM movies ORDER BY id")
        movies = [dict(m) for m in cur.fetchall()]
        cur.execute("SELECT chat FROM channels ORDER BY added_at, chat")
        channels = [r["chat"] for r in cur.fetchall()]
        cur.execute("SELECT key, value FROM settings")
        settings = {r["key"]: r["value"] for r in cur.fetchall()}
    return {
        "version": 2,
        "exported_at": utcnow().isoformat(),
        "users": users,
        "movies": movies,
        "channels": channels,
        "settings": settings,
    }


def import_all(data):
    users = data.get("users", [])
    movies = data.get("movies", [])
    channels = data.get("channels", [])
    settings = data.get("settings", {})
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
                int(m.get("src_chat") or 0),
                int(m.get("src_msg") or 0),
            ))
        if movie_rows:
            execute_values(
                cur,
                "INSERT INTO movies (code, name, media_type, file_id, caption, views, src_chat, src_msg) VALUES %s",
                movie_rows,
            )

        for ch in channels:
            cur.execute("INSERT INTO channels (chat) VALUES (%s) ON CONFLICT (chat) DO NOTHING", (str(ch),))
        for k, v in settings.items():
            cur.execute(
                "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                (str(k), str(v)),
            )

    return len(users), len(movie_rows), len(skipped_codes)


# =========================================================
# XOTIRADAGI OMBOR
# =========================================================

class Store:
    def __init__(self):
        self.movies = {}          # kod -> [qator, qator, ...]
        self.views = {}           # kod -> ko'rishlar soni
        self.order = []           # kodlar qo'shilish tartibida
        self.users = {}           # user_id -> (taklif qilgan, qo'shilgan vaqt)
        self.ref_count = Counter()
        self.pending_views = {}   # hali bazaga yozilmagan ko'rishlar
        self.pending_users = {}   # hali bazaga yozilmagan yangi foydalanuvchilar
        self.channels = []        # majburiy obuna kanallari
        self.settings = {}

    # ---------- yuklash ----------

    def apply(self, data):
        movies, views, order = {}, {}, []
        for r in data["movies"]:
            code = r["code"]
            if code not in movies:
                movies[code] = []
                order.append(code)
                views[code] = int(r.get("views") or 0)
            movies[code].append(r)

        users, refs = {}, Counter()
        for uid, ref, joined in data["users"]:
            users[uid] = (ref or 0, joined)
            if ref:
                refs[ref] += 1

        self.movies, self.views, self.order = movies, views, order
        self.users, self.ref_count = users, refs
        self.pending_views, self.pending_users = {}, {}
        self.channels = list(data["channels"])
        self.settings = dict(data["settings"])

    def bootstrap_channels(self, config_channels):
        """Birinchi ishga tushishda config.py dagi kanallarni bazaga ko'chiradi (bir marta)."""
        if self.settings.get("channels_seeded") == "1":
            return
        for ch in config_channels or []:
            ch = str(ch)
            if ch not in self.channels:
                _with_retry(_add_channel, ch)
                self.channels.append(ch)
        _with_retry(_set_setting, "channels_seeded", "1")
        self.settings["channels_seeded"] = "1"

    # ---------- kinolar (faqat xotira) ----------

    def get_movies(self, code):
        return self.movies.get(str(code).strip(), [])

    def has_movie(self, code):
        return str(code).strip() in self.movies

    def add_view(self, code):
        code = str(code).strip()
        if code not in self.movies:
            return 0
        self.views[code] = self.views.get(code, 0) + 1
        self.pending_views[code] = self.pending_views.get(code, 0) + 1
        return self.views[code]

    def top(self, n=10):
        items = sorted(self.views.items(), key=lambda kv: kv[1], reverse=True)
        return [(c, self.movies[c][0]["name"], v) for c, v in items[:n] if c in self.movies]

    def latest(self, n=10):
        codes = self.order[-n:][::-1]
        return [(c, self.movies[c][0]["name"], None) for c in codes if c in self.movies]

    def random_code(self):
        return random.choice(self.order) if self.order else None

    def search(self, query, limit=10):
        query = (query or "").strip().lower()
        words = query.split()
        if len(query) < 2 or not words:
            return []
        found = []
        for code in self.order:
            name = self.movies[code][0]["name"]
            low = name.lower()
            if all(w in low for w in words):
                found.append((code, name, self.views.get(code, 0)))
        found.sort(key=lambda x: x[2], reverse=True)
        return found[:limit]

    # ---------- foydalanuvchilar (faqat xotira, keyin bazaga yoziladi) ----------

    def add_user(self, user, referrer_id=0):
        uid = user.id
        if uid in self.users:
            return False
        now = utcnow()
        referrer_id = referrer_id or 0
        self.users[uid] = (referrer_id, now)
        if referrer_id:
            self.ref_count[referrer_id] += 1
        self.pending_users[uid] = (
            uid, user.first_name or "", user.username or "", referrer_id, now,
        )
        return True

    def stats(self, uid):
        return {
            "users": len(self.users),
            "movies": len(self.movies),
            "refs": self.ref_count.get(uid, 0),
        }

    def admin_stats(self):
        now = utcnow()
        today = now.date()
        week_ago = now - timedelta(days=7)
        today_n = week_n = 0
        for _ref, joined in self.users.values():
            if joined:
                if joined.date() == today:
                    today_n += 1
                if joined >= week_ago:
                    week_n += 1
        return {
            "users": len(self.users),
            "today": today_n,
            "week": week_n,
            "movies": len(self.movies),
            "posts": sum(len(v) for v in self.movies.values()),
            "views": sum(self.views.values()),
            "top": self.top(5),
            "referrers": self.ref_count.most_common(5),
            "pending": len(self.pending_views) + len(self.pending_users),
        }

    # ---------- bazaga yozish (write-behind) ----------

    def take_pending(self):
        snap = (self.pending_views, self.pending_users)
        self.pending_views, self.pending_users = {}, {}
        return snap

    def restore_pending(self, snap):
        views, users = snap
        for code, delta in views.items():
            self.pending_views[code] = self.pending_views.get(code, 0) + delta
        for uid, row in users.items():
            self.pending_users.setdefault(uid, row)

    async def flush(self):
        """To'plangan ko'rishlar va yangi foydalanuvchilarni bazaga yozadi."""
        snap = self.take_pending()
        if not snap[0] and not snap[1]:
            return 0
        try:
            await adb(_write_pending, snap)
        except Exception:
            self.restore_pending(snap)
            raise
        return len(snap[0]) + len(snap[1])

    # ---------- admin o'zgarishlari (darhol bazaga) ----------

    async def save_movies(self, code, name, media_list):
        code = str(code).strip()
        await self.flush()
        old_views, rows = await adb(_save_movies, code, name, media_list)
        is_new = code not in self.movies
        self.movies[code] = rows
        self.views[code] = old_views + self.pending_views.get(code, 0)
        if is_new:
            self.order.append(code)

    async def delete_movie(self, code):
        code = str(code).strip()
        ok = await adb(_delete_movie, code)
        if ok:
            self.movies.pop(code, None)
            self.views.pop(code, None)
            self.pending_views.pop(code, None)
            if code in self.order:
                self.order.remove(code)
        return ok

    async def save_src(self, updates):
        await adb(_write_src, updates)

    async def add_channel(self, chat):
        await adb(_add_channel, chat)
        if chat not in self.channels:
            self.channels.append(chat)

    async def remove_channel(self, chat):
        await adb(_remove_channel, chat)
        if chat in self.channels:
            self.channels.remove(chat)

    async def set_setting(self, key, value):
        await adb(_set_setting, key, value)
        self.settings[key] = str(value)

    def storage_chat(self):
        try:
            return int(self.settings.get("storage_chat") or 0)
        except ValueError:
            return 0


store = Store()
              
