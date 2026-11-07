import os
import psycopg2
from psycopg2.extras import RealDictCursor
from datetime import datetime, timedelta

DATABASE_URL = os.getenv("DATABASE_URL")

def get_db_connection():
    if DATABASE_URL:
        conn = psycopg2.connect(DATABASE_URL, sslmode='require', cursor_factory=RealDictCursor)
        return conn
    else:
        import sqlite3
        conn = sqlite3.connect("kino_bot.db")
        conn.row_factory = sqlite3.Row
        return conn

def init_database():
    conn = get_db_connection()
    cur = conn.cursor()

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
            id SERIAL PRIMARY KEY,
            channel_type TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            channel_name TEXT DEFAULT ''
        );
    """)
    conn.commit()
    conn.close()

def save_user(user, referrer_id=0):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO users (user_id, first_name, username, referred_by)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (user_id) DO UPDATE SET first_name = EXCLUDED.first_name, username = EXCLUDED.username;
    """, (user.id, user.first_name or "", user.username or "", referrer_id))
    conn.commit()
    conn.close()

def get_movies(code):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM movies WHERE code = %s", (str(code).strip(),))
    movies = cur.fetchall()
    
    if movies:
        cur.execute("UPDATE movies SET views = views + 1 WHERE code = %s", (str(code).strip(),))
        conn.commit()
        
    conn.close()
    return movies

def get_top_movies():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT code, name, views FROM movies ORDER BY views DESC LIMIT 10;")
    top_movies = cur.fetchall()
    conn.close()
    return top_movies

def save_movies_to_db(code, name, media_list):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
    
    for item in media_list:
        cur.execute("""
            INSERT INTO movies (code, name, media_type, file_id, caption)
            VALUES (%s, %s, %s, %s, %s)
        """, (str(code).strip(), name, item['type'], item['file_id'], item['caption']))
    
    conn.commit()
    conn.close()

def append_movies_to_db(code, name, media_list):
    conn = get_db_connection()
    cur = conn.cursor()
    for item in media_list:
        cur.execute("""
            INSERT INTO movies (code, name, media_type, file_id, caption)
            VALUES (%s, %s, %s, %s, %s)
        """, (str(code).strip(), name, item['type'], item['file_id'], item['caption']))
    conn.commit()
    conn.close()

def update_movie_caption_in_db(code, new_name):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE movies SET name = %s WHERE code = %s", (new_name, str(code).strip()))
    updated = cur.rowcount > 0
    conn.commit()
    conn.close()
    return updated

def delete_movie_from_db(code):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM movies WHERE code = %s", (str(code).strip(),))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def get_all_user_ids():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users;")
    users = cur.fetchall()
    conn.close()
    return [u['user_id'] for u in users]

def get_detailed_stats(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("SELECT COUNT(*) FROM users;")
    total_users = cur.fetchone()['count']

    cur.execute("SELECT COUNT(DISTINCT code) FROM movies;")
    total_movies = cur.fetchone()['count']

    cur.execute("SELECT COUNT(*) FROM users WHERE referred_by = %s;", (user_id,))
    ref_count = cur.fetchone()['count']

    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)
    month_start = now - timedelta(days=30)

    cur.execute("SELECT COUNT(*) FROM users WHERE joined_at >= %s;", (today_start,))
    today_users = cur.fetchone()['count']

    cur.execute("SELECT COUNT(*) FROM users WHERE joined_at >= %s;", (week_start,))
    week_users = cur.fetchone()['count']

    cur.execute("SELECT COUNT(*) FROM users WHERE joined_at >= %s;", (month_start,))
    month_users = cur.fetchone()['count']

    conn.close()
    return total_users, total_movies, ref_count, today_users, week_users, month_users

def get_channels_by_type(ch_type):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM channels WHERE channel_type = %s;", (ch_type,))
    channels = cur.fetchall()
    conn.close()
    return channels

def add_channel_to_db(ch_type, ch_id, ch_name=""):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("INSERT INTO channels (channel_type, channel_id, channel_name) VALUES (%s, %s, %s);", (ch_type, str(ch_id).strip(), ch_name))
    conn.commit()
    conn.close()

def delete_channel_from_db(ch_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM channels WHERE channel_id = %s;", (str(ch_id).strip(),))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted
    
