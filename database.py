import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

def get_connection():
    return psycopg2.connect(DATABASE_URL, sslmode='require')

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS movies (
            movie_id TEXT PRIMARY KEY,
            file_id TEXT NOT NULL,
            caption TEXT
        )
    """)
    conn.commit()
    cursor.close()
    conn.close()

def add_movie(movie_id: str, file_id: str, caption: str):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO movies (movie_id, file_id, caption)
        VALUES (%s, %s, %s)
        ON CONFLICT (movie_id) 
        DO UPDATE SET file_id = EXCLUDED.file_id, caption = EXCLUDED.caption
    """, (movie_id, file_id, caption))
    conn.commit()
    cursor.close()
    conn.close()

def get_movie(movie_id: str):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT file_id, caption FROM movies WHERE movie_id = %s
    """, (movie_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    return row
    
