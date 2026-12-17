import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2
from psycopg2.extras import RealDictCursor

DATABASE_URL = os.getenv("DATABASE_URL")

# O'zbekiston vaqti (UTC+5, yozgi/qishki vaqt yo'q)
UZ_TZ = timezone(timedelta(hours=5))


def _now_utc_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@contextmanager
def db():
    """Har bir so'rov uchun ulanish: xato bo'lsa rollback, oxirida har doim yopiladi."""
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL o'rnatilmagan (Render Environment ga qo'shing).")
    conn = psycopg2.connect(DATABASE_URL, sslmode="require", cursor_factory=RealDictCursor)
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database():
    with db() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                first_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                referred_by BIGINT DEFAULT 0,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_blocked BOOLEAN DEFAULT FALSE,
                premium_until TIMESTAMP NULL
            )
        """)
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN DEFAULT FALSE")
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS premium_until TIMESTAMP NULL")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                media_type TEXT NOT NULL,
                file_id TEXT DEFAULT '',
                caption TEXT DEFAULT '',
                views INT DEFAULT 0,
                is_premium BOOLEAN DEFAULT FALSE
            )
        """)
        cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS is_premium BOOLEAN DEFAULT FALSE")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_movies_code ON movies (code)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                id SERIAL PRIMARY KEY,
                channel_type TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                channel_name TEXT DEFAULT ''
            )
        """)
        cur.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS invite_link TEXT DEFAULT ''")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id BIGINT PRIMARY KEY,
                added_by BIGINT DEFAULT 0,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS join_requests (
                user_id BIGINT NOT NULL,
                channel_id TEXT NOT NULL,
                PRIMARY KEY (user_id, channel_id)
            )
        """)


# ---------------------------------------------------------------- USERS

def save_user(user, referrer_id=0):
    now_db = _now_utc_naive()
    with db() as cur:
        cur.execute("""
            INSERT INTO users (user_id, first_name, username, referred_by, last_active, is_blocked)
            VALUES (%s, %s, %s, %s, %s, FALSE)
            ON CONFLICT (user_id) DO UPDATE
            SET first_name = EXCLUDED.first_name,
                username = EXCLUDED.username,
                last_active = EXCLUDED.last_active,
                is_blocked = FALSE
        """, (user.id, user.first_name or "", user.username or "", referrer_id, now_db))


def touch_user_activity(user):
    now_db = _now_utc_naive()
    with db() as cur:
        cur.execute("""
            INSERT INTO users (user_id, first_name, username, last_active, is_blocked)
            VALUES (%s, %s, %s, %s, FALSE)
            ON CONFLICT (user_id) DO UPDATE
            SET first_name = EXCLUDED.first_name,
                username = EXCLUDED.username,
                last_active = EXCLUDED.last_active,
                is_blocked = FALSE
        """, (user.id, user.first_name or "", user.username or "", now_db))


def set_user_blocked(user_id, blocked=True):
    with db() as cur:
        cur.execute("UPDATE users SET is_blocked = %s WHERE user_id = %s", (bool(blocked), int(user_id)))


def get_all_user_ids():
    with db() as cur:
        cur.execute("SELECT user_id FROM users")
        return [u["user_id"] for u in cur.fetchall()]


def get_detailed_stats(user_id):
    now_uz = datetime.now(UZ_TZ)
    today_start = now_uz.replace(hour=0, minute=0, second=0, microsecond=0)
    now_db = _now_utc_naive()

    def to_db(dt):
        return dt.astimezone(timezone.utc).replace(tzinfo=None)

    with db() as cur:
        cur.execute("""
            SELECT
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE joined_at >= %s) AS today,
                COUNT(*) FILTER (WHERE joined_at >= %s) AS week,
                COUNT(*) FILTER (WHERE joined_at >= %s) AS month,
                COUNT(*) FILTER (WHERE referred_by = %s) AS refs,
                COUNT(*) FILTER (WHERE is_blocked = TRUE) AS blocked_count,
                COUNT(*) FILTER (WHERE premium_until IS NULL OR premium_until > %s) AS premium_count
            FROM users
        """, (
            to_db(today_start),
            to_db(now_uz - timedelta(days=7)),
            to_db(now_uz - timedelta(days=30)),
            user_id,
            now_db,
        ))
        u = cur.fetchone()

        cur.execute("SELECT COUNT(DISTINCT code) AS c FROM movies")
        total_movies = cur.fetchone()["c"]

    return (
        u["total"],
        total_movies,
        u["refs"],
        u["today"],
        u["week"],
        u["month"],
        u["blocked_count"],
        u["premium_count"],
    )


def get_active_users(limit=15):
    with db() as cur:
        cur.execute("""
            SELECT user_id, first_name, username, last_active, is_blocked, premium_until
            FROM users
            ORDER BY COALESCE(last_active, joined_at) DESC
            LIMIT %s
        """, (int(limit),))
        return cur.fetchall()


# ---------------------------------------------------------------- PREMIUM

def set_user_premium(user_id, days=None):
    """days=None -> cheksiz premium; days>0 -> shuncha kunga premium."""
    until = None if days is None else (_now_utc_naive() + timedelta(days=int(days)))
    with db() as cur:
        cur.execute("""
            INSERT INTO users (user_id, premium_until, last_active)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET premium_until = EXCLUDED.premium_until
        """, (int(user_id), until, _now_utc_naive()))
        return cur.rowcount > 0


def remove_user_premium(user_id):
    with db() as cur:
        cur.execute("UPDATE users SET premium_until = NULL WHERE user_id = %s", (int(user_id),))
        return cur.rowcount > 0


def get_premium_users():
    now_db = _now_utc_naive()
    with db() as cur:
        cur.execute("""
            SELECT user_id, first_name, username, premium_until
            FROM users
            WHERE premium_until IS NULL
               OR premium_until > %s
            ORDER BY premium_until DESC NULLS FIRST, user_id
        """, (now_db,))
        return cur.fetchall()


def is_user_premium(user_id):
    now_db = _now_utc_naive()
    with db() as cur:
        cur.execute("""
            SELECT 1 FROM users
            WHERE user_id = %s
              AND (premium_until IS NULL OR premium_until > %s)
            LIMIT 1
        """, (int(user_id), now_db))
        return cur.fetchone() is not None


# ---------------------------------------------------------------- MOVIES

def get_movies(code, count_view=True):
    """Kod bo'yicha barcha qismlarni (tartib bilan) qaytaradi.
    count_view=False — admin tekshiruvlari uchun (ko'rishlar soni oshmaydi)."""
    code = str(code).strip()
    with db() as cur:
        if count_view:
            cur.execute("UPDATE movies SET views = views + 1 WHERE code = %s", (code,))
        cur.execute("SELECT * FROM movies WHERE code = %s ORDER BY id", (code,))
        return cur.fetchall()


def is_movie_premium(movies):
    return any(bool(m.get("is_premium")) for m in movies)


def get_top_movies():
    with db() as cur:
        cur.execute("""
            SELECT code, MIN(name) AS name, MAX(views) AS views
            FROM movies
            GROUP BY code
            ORDER BY MAX(views) DESC, code
            LIMIT 10
        """)
        return cur.fetchall()


def _current_views(cur, code):
    cur.execute("SELECT COALESCE(MAX(views), 0) AS v FROM movies WHERE code = %s", (code,))
    return cur.fetchone()["v"]


def save_movies_to_db(code, name, media_list, is_premium=False):
    """Kodni to'liq almashtiradi (ko'rishlar soni saqlanadi)."""
    code = str(code).strip()
    prem = bool(is_premium)
    with db() as cur:
        views = _current_views(cur, code)
        cur.execute("DELETE FROM movies WHERE code = %s", (code,))
        for item in media_list:
            cur.execute("""
                INSERT INTO movies (code, name, media_type, file_id, caption, views, is_premium)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (code, name, item["type"], item["file_id"], item["caption"], views, prem))


def append_movies_to_db(code, name, media_list, is_premium=None):
    """Mavjud kodga yangi qismlarni qo'shadi (eskilari o'chmaydi)."""
    code = str(code).strip()
    with db() as cur:
        views = _current_views(cur, code)
        if is_premium is None:
            cur.execute("SELECT COALESCE(BOOL_OR(is_premium), FALSE) AS p FROM movies WHERE code = %s", (code,))
            row = cur.fetchone()
            prem = bool(row["p"]) if row else False
        else:
            prem = bool(is_premium)
        for item in media_list:
            cur.execute("""
                INSERT INTO movies (code, name, media_type, file_id, caption, views, is_premium)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (code, name, item["type"], item["file_id"], item["caption"], views, prem))


def update_movie_caption_in_db(code, new_name):
    with db() as cur:
        cur.execute("UPDATE movies SET name = %s WHERE code = %s", (new_name, str(code).strip()))
        return cur.rowcount > 0


def delete_movie_from_db(code):
    with db() as cur:
        cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
        return cur.rowcount > 0


# ---------------------------------------------------------------- CHANNELS

def get_channels_by_type(ch_type):
    with db() as cur:
        cur.execute("SELECT * FROM channels WHERE channel_type = %s ORDER BY id", (ch_type,))
        return cur.fetchall()


def add_channel_to_db(ch_type, ch_id, ch_name="", invite_link=""):
    ch_id = str(ch_id).strip()
    with db() as cur:
        cur.execute(
            "SELECT id FROM channels WHERE channel_type = %s AND channel_id = %s",
            (ch_type, ch_id),
        )
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE channels SET channel_name = %s, invite_link = %s WHERE id = %s",
                (ch_name, invite_link, row["id"]),
            )
        else:
            cur.execute(
                "INSERT INTO channels (channel_type, channel_id, channel_name, invite_link) "
                "VALUES (%s, %s, %s, %s)",
                (ch_type, ch_id, ch_name, invite_link),
            )


def delete_channel_by_id(row_id):
    with db() as cur:
        cur.execute("DELETE FROM channels WHERE id = %s", (int(row_id),))
        return cur.rowcount > 0


# ---------------------------------------------------------------- JOIN REQUESTS

def add_join_request(user_id, channel_ids):
    with db() as cur:
        for cid in channel_ids:
            cur.execute("""
                INSERT INTO join_requests (user_id, channel_id) VALUES (%s, %s)
                ON CONFLICT DO NOTHING
            """, (user_id, str(cid)))


def has_join_request(user_id, channel_id):
    with db() as cur:
        cur.execute(
            "SELECT 1 FROM join_requests WHERE user_id = %s AND lower(channel_id) = lower(%s) LIMIT 1",
            (user_id, str(channel_id)),
        )
        return cur.fetchone() is not None


# ---------------------------------------------------------------- ADMINS

def get_admin_ids():
    with db() as cur:
        cur.execute("SELECT user_id FROM admins")
        return [r["user_id"] for r in cur.fetchall()]


def get_admins():
    with db() as cur:
        cur.execute("""
            SELECT a.user_id, a.added_by, a.added_at, u.first_name, u.username
            FROM admins a
            LEFT JOIN users u ON u.user_id = a.user_id
            ORDER BY a.added_at
        """)
        return cur.fetchall()


def add_admin_to_db(user_id, added_by):
    with db() as cur:
        cur.execute("""
            INSERT INTO admins (user_id, added_by) VALUES (%s, %s)
            ON CONFLICT (user_id) DO NOTHING
        """, (int(user_id), int(added_by)))
        return cur.rowcount > 0


def remove_admin_from_db(user_id):
    with db() as cur:
        cur.execute("DELETE FROM admins WHERE user_id = %s", (int(user_id),))
        return cur.rowcount > 0


def get_user_by_id(user_id):
    with db() as cur:
        cur.execute("SELECT user_id, first_name, username FROM users WHERE user_id = %s", (int(user_id),))
        return cur.fetchone()


def get_user_by_username(username):
    with db() as cur:
        cur.execute(
            "SELECT user_id, first_name, username FROM users WHERE lower(username) = lower(%s) LIMIT 1",
            (username.lstrip("@"),),
        )
        return cur.fetchone()
        
