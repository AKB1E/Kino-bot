import os
import json
import psycopg2
from psycopg2.extras import RealDictCursor

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DEFAULT_POSTER_URL = os.getenv("DEFAULT_POSTER_URL", "").strip()


def get_connection():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL environment variable is not set.")
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def init_database():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    referrer_id BIGINT DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS movies (
                    id SERIAL PRIMARY KEY,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    media_type TEXT NOT NULL DEFAULT 'video',
                    file_id TEXT NOT NULL DEFAULT '',
                    caption TEXT DEFAULT '',
                    poster_url TEXT DEFAULT '',
                    genre TEXT DEFAULT '',
                    country TEXT DEFAULT '',
                    year INTEGER,
                    views INTEGER DEFAULT 0,
                    part_order INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS poster_url TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS genre TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS country TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS year INTEGER;")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS quality TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS part_order INTEGER DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS referrer_id BIGINT DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'video';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS file_id TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS caption TEXT DEFAULT '';")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS views INTEGER DEFAULT 0;")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;")
            cur.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS lang TEXT DEFAULT '';")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_movies_code ON movies (code);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_movies_views ON movies (views DESC);")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS channels (
                    id SERIAL PRIMARY KEY,
                    channel_type TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT DEFAULT '',
                    invite_link TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS join_requests (
                    user_id BIGINT NOT NULL,
                    channel_id TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, channel_id)
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS admins (
                    user_id BIGINT PRIMARY KEY,
                    added_by BIGINT NOT NULL,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
        conn.commit()
    finally:
        conn.close()


def save_user(user, referrer_id=0):
    if not user:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO users (user_id, username, first_name, referrer_id)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    username = COALESCE(EXCLUDED.username, users.username),
                    first_name = COALESCE(EXCLUDED.first_name, users.first_name);
            """, (user.id, user.username, user.first_name, int(referrer_id or 0)))
        conn.commit()
    finally:
        conn.close()


def get_user_by_id(user_id):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, username, first_name FROM users WHERE user_id = %s;", (int(user_id),))
            return cur.fetchone()
    finally:
        conn.close()


def get_user_by_username(username):
    clean = str(username or "").lstrip("@").strip()
    if not clean:
        return None
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, username, first_name FROM users WHERE LOWER(username) = LOWER(%s) LIMIT 1;",
                (clean,),
            )
            return cur.fetchone()
    finally:
        conn.close()


def get_all_user_ids():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users;")
            return [row["user_id"] for row in cur.fetchall()]
    finally:
        conn.close()


def get_movies(code, count_view=True):
    code_str = str(code or "").strip()
    if not code_str:
        return []
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if count_view:
                cur.execute(
                    "UPDATE movies SET views = COALESCE(views, 0) + 1 WHERE code = %s;",
                    (code_str,),
                )
            cur.execute("""
                SELECT id, code, name, media_type, file_id, caption, poster_url,
                       genre, country, year, quality, views, part_order, lang
                FROM movies
                WHERE code = %s
                ORDER BY part_order ASC, id ASC;
            """, (code_str,))
            rows = cur.fetchall()
        if count_view:
            conn.commit()
        out = [dict(r) for r in rows]
        lang = next((r["lang"] for r in out if r.get("lang")), "")
        for r in out:
            r["lang"] = lang  # keyin qo'shilgan qismlarda ham til ko'rinsin
        return out
    finally:
        conn.close()


def get_movie_part(code, part_index=0, count_view=True):
    rows = get_movies(code, count_view=False)
    if not rows:
        return None, 0
    total = len(rows)
    idx = min(max(0, int(part_index or 0)), total - 1)
    target = rows[idx]

    if count_view:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE movies SET views = COALESCE(views, 0) + 1 WHERE id = %s RETURNING views;",
                    (target["id"],),
                )
                updated = cur.fetchone()
                cur.execute("INSERT INTO view_log(code) VALUES (%s);", (target["code"],))
                if updated:
                    target["views"] = updated["views"]
            conn.commit()
        finally:
            conn.close()
    return target, total


def extras_init():
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS view_log(code TEXT, at TIMESTAMPTZ DEFAULT now());
                CREATE TABLE IF NOT EXISTS ratings(user_id BIGINT, code TEXT, stars INT, PRIMARY KEY(user_id, code));""")
    finally:
        conn.close()


def run_sql(sql, args=()):
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return [dict(r) for r in cur.fetchall()] if cur.description else []
    finally:
        conn.close()


def get_top_movies(limit=10):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT code, MAX(name) AS name, SUM(COALESCE(views, 0)) AS views
                FROM movies GROUP BY code;
            """)
            rows = [dict(r) for r in cur.fetchall()]
        rows.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
        return rows[:int(limit)]
    finally:
        conn.close()


def save_movies_to_db(code, name, media_list):
    """Save media for a title; photo messages are treated as its poster."""
    code_str = str(code).strip()
    poster_items = [x for x in media_list if x.get("type") == "photo" and x.get("file_id")]
    video_items = [x for x in media_list if x.get("type") != "photo"]
    poster = "tg:" + poster_items[-1]["file_id"] if poster_items else DEFAULT_POSTER_URL
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM movies WHERE code = %s;", (code_str,))
            for idx, item in enumerate(video_items):
                cur.execute("""
                    INSERT INTO movies (code, name, media_type, file_id, caption, poster_url, part_order)
                    VALUES (%s, %s, %s, %s, %s, %s, %s);
                """, (
                    code_str, name, item.get("type", "video"), item.get("file_id", ""),
                    item.get("caption", ""), poster, idx,
                ))
        conn.commit()
    finally:
        conn.close()


def append_movies_to_db(code, name, media_list):
    """Append parts; any photo in the batch updates the title poster, not a playable part."""
    code_str = str(code).strip()
    poster_items = [x for x in media_list if x.get("type") == "photo" and x.get("file_id")]
    part_items = [x for x in media_list if x.get("type") != "photo"]
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(part_order), -1) AS max_order, COALESCE(MAX(poster_url), '') AS poster FROM movies WHERE code = %s;", (code_str,))
            meta = cur.fetchone() or {}
            start_order = int(meta.get("max_order", -1)) + 1
            poster = "tg:" + poster_items[-1]["file_id"] if poster_items else (meta.get("poster") or DEFAULT_POSTER_URL)
            if poster_items:
                cur.execute("UPDATE movies SET poster_url = %s WHERE code = %s;", (poster, code_str))
            for offset, item in enumerate(part_items):
                cur.execute("""
                    INSERT INTO movies (code, name, media_type, file_id, caption, poster_url, part_order)
                    VALUES (%s, %s, %s, %s, %s, %s, %s);
                """, (
                    code_str, name, item.get("type", "video"), item.get("file_id", ""),
                    item.get("caption", ""), poster, start_order + offset,
                ))
        conn.commit()
    finally:
        conn.close()


def update_movie_caption_in_db(code, new_name):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE movies SET name = %s WHERE code = %s;", (new_name, str(code).strip()))
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def update_movie_poster(code, poster_url):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE movies SET poster_url = %s WHERE code = %s;", (poster_url, str(code).strip()))
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def update_movie_info(code, genre, country, year):
    year = int(year) if str(year).isdigit() and 1880 <= int(year) <= 2100 else None
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE movies SET genre = COALESCE(NULLIF(%s, ''), genre), "
                        "country = COALESCE(NULLIF(%s, ''), country), year = COALESCE(%s, year) WHERE code = %s;",
                        (genre, country, year, str(code).strip()))
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def set_movie_quality(code, quality):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE movies SET quality = %s WHERE code = %s;",
                (str(quality or "").strip()[:80], str(code).strip()),
            )
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def set_movie_lang(code, lang):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE movies SET lang = %s WHERE code = %s;", (str(lang).strip()[:40], str(code).strip()))
            updated = cur.rowcount > 0
        conn.commit()
        return updated
    finally:
        conn.close()


def delete_movie_from_db(code):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM movies WHERE code = %s;", (str(code).strip(),))
            deleted = cur.rowcount > 0
            # kod qayta ishlatilganda eski VIP belgisi va baholar o'tib qolmasin
            for table in ("vip_movies", "ratings", "view_log"):
                cur.execute("SELECT to_regclass(%s) AS t;", (table,))
                if cur.fetchone()["t"]:
                    cur.execute(f"DELETE FROM {table} WHERE code = %s;", (str(code).strip(),))
        conn.commit()
        return deleted
    finally:
        conn.close()


def get_catalog_movies_v2(q="", genre="", country="", section="all", limit=150):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    code,
                    MAX(name) AS name,
                    MAX(NULLIF(poster_url, '')) AS poster_url,
                    MAX(NULLIF(genre, '')) AS genre,
                    MAX(NULLIF(country, '')) AS country,
                    MAX(year) AS year,
                    MAX(NULLIF(quality, '')) AS quality,
                    MAX(NULLIF(lang, '')) AS lang,
                    MAX(caption) AS caption,
                    COALESCE(SUM(views), 0) AS views,
                    COUNT(*) AS parts_count,
                    MAX(id) AS latest_id
                FROM movies
                GROUP BY code;
            """)
            rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    q_l = (q or "").strip().lower()
    g_l = (genre or "").strip().lower()
    c_l = (country or "").strip().lower()

    filtered = []
    for r in rows:
        blob = f"{r.get('code', '')} {r.get('name', '')} {r.get('genre', '')} {r.get('country', '')}".lower()
        if q_l and q_l not in blob:
            continue
        if g_l and g_l not in f"{r.get('genre', '')} {r.get('name', '')}".lower():
            continue
        if c_l and c_l not in (r.get("country") or "").lower():
            continue
        filtered.append(r)

    if section == "popular":
        filtered.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
    elif section == "new":
        filtered.sort(key=lambda x: int(x.get("latest_id") or 0), reverse=True)
    else:
        filtered.sort(key=lambda x: int(x.get("latest_id") or 0), reverse=True)

    return filtered[:max(1, min(int(limit or 150), 2000))]


def get_detailed_stats(user_id):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM users;")
            total_users = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(DISTINCT code) AS cnt FROM movies;")
            total_movies = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE referrer_id = %s;", (int(user_id),))
            ref_count = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE created_at >= NOW() - INTERVAL '1 day';")
            today_users = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE created_at >= NOW() - INTERVAL '7 days';")
            week_users = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE created_at >= NOW() - INTERVAL '30 days';")
            month_users = cur.fetchone()["cnt"]

            return total_users, total_movies, ref_count, today_users, week_users, month_users
    finally:
        conn.close()


def get_channels_by_type(channel_type):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, channel_type, channel_id, channel_name, invite_link FROM channels WHERE channel_type = %s ORDER BY id ASC;",
                (channel_type,),
            )
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def add_channel_to_db(channel_type, channel_id, channel_name="", invite_link=""):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO channels (channel_type, channel_id, channel_name, invite_link)
                VALUES (%s, %s, %s, %s);
            """, (channel_type, str(channel_id).strip(), channel_name, invite_link))
        conn.commit()
    finally:
        conn.close()


def delete_channel_by_id(row_id):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM channels WHERE id = %s;", (int(row_id),))
            deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    finally:
        conn.close()


def add_join_request(user_id, channel_ids):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            for cid in channel_ids:
                cur.execute("""
                    INSERT INTO join_requests (user_id, channel_id)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, channel_id) DO NOTHING;
                """, (int(user_id), str(cid).strip()))
        conn.commit()
    finally:
        conn.close()


def has_join_request(user_id, channel_id):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM join_requests WHERE user_id = %s AND channel_id = %s LIMIT 1;",
                (int(user_id), str(channel_id).strip()),
            )
            return cur.fetchone() is not None
    finally:
        conn.close()


def get_admin_ids():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM admins;")
            return [row["user_id"] for row in cur.fetchall()]
    finally:
        conn.close()


def get_admins():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.user_id, a.added_by, a.added_at, u.first_name, u.username
                FROM admins a
                LEFT JOIN users u ON u.user_id = a.user_id
                ORDER BY a.added_at ASC;
            """)
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def add_admin_to_db(user_id, added_by):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO admins (user_id, added_by)
                VALUES (%s, %s)
                ON CONFLICT (user_id) DO NOTHING;
            """, (int(user_id), int(added_by)))
        conn.commit()
    finally:
        conn.close()


def remove_admin_from_db(user_id):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM admins WHERE user_id = %s;", (int(user_id),))
            removed = cur.rowcount > 0
        conn.commit()
        return removed
    finally:
        conn.close()
        


_favorites_ready = False


def init_favorites_table():
    global _favorites_ready
    if _favorites_ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_favorites (
                    user_id BIGINT NOT NULL,
                    movie_code TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, movie_code)
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_watch_history (
                    user_id BIGINT NOT NULL,
                    movie_code TEXT NOT NULL,
                    part_num INTEGER NOT NULL DEFAULT 1,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, movie_code, part_num)
                );
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_fav_user ON user_favorites (user_id);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_hist_user ON user_watch_history (user_id);")
        conn.commit()
        _favorites_ready = True
    finally:
        conn.close()


def get_user_favorites(user_id):
    init_favorites_table()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT movie_code FROM user_favorites WHERE user_id = %s ORDER BY created_at DESC;",
                (int(user_id),),
            )
            return [str(r["movie_code"]) for r in cur.fetchall()]
    finally:
        conn.close()


def toggle_user_favorite(user_id, movie_code):
    init_favorites_table()
    code = str(movie_code).strip()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM user_favorites WHERE user_id = %s AND movie_code = %s;",
                (int(user_id), code),
            )
            exists = cur.fetchone() is not None
            if exists:
                cur.execute(
                    "DELETE FROM user_favorites WHERE user_id = %s AND movie_code = %s;",
                    (int(user_id), code),
                )
                saved = False
            else:
                cur.execute(
                    "INSERT INTO user_favorites (user_id, movie_code) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
                    (int(user_id), code),
                )
                saved = True
        conn.commit()
        return saved
    finally:
        conn.close()


def get_user_watched(user_id):
    init_favorites_table()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT movie_code, part_num FROM user_watch_history WHERE user_id = %s;",
                (int(user_id),),
            )
            out = {}
            for r in cur.fetchall():
                out.setdefault(str(r["movie_code"]), []).append(int(r["part_num"]))
            for k in out:
                out[k] = sorted(set(out[k]))
            return out
    finally:
        conn.close()


def mark_user_watched(user_id, movie_code, part_num):
    init_favorites_table()
    code = str(movie_code).strip()
    p = max(1, int(part_num or 1))
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_watch_history (user_id, movie_code, part_num, updated_at)
                VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (user_id, movie_code, part_num) DO UPDATE SET updated_at = CURRENT_TIMESTAMP;
                """,
                (int(user_id), code, p),
            )
        conn.commit()
    finally:
        conn.close()
