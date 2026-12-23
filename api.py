import os
from flask import Flask, jsonify, request

from database import DEFAULT_POSTER_URL, get_catalog_movies, init_database

app = Flask(__name__)
_db_ready = False


def ensure_db_ready():
    global _db_ready
    if not _db_ready:
        init_database()
        _db_ready = True


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


@app.get("/health")
def health():
    return jsonify({"ok": True})


@app.get("/api/movies")
def api_movies():
    try:
        ensure_db_ready()
        search = request.args.get("q", "", type=str)
        limit = request.args.get("limit", 100, type=int)
        movies = get_catalog_movies(search=search, limit=limit)
        return jsonify({
            "ok": True,
            "count": len(movies),
            "default_poster_url": DEFAULT_POSTER_URL,
            "movies": movies,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
    
