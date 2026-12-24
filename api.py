import os
from flask import Flask, jsonify, request
from database import init_database, get_catalog_movies_v2, get_movies, DEFAULT_POSTER_URL

app = Flask(__name__)

# Fail fast on startup if the database is unavailable; a misleading healthy
# process would otherwise serve requests that can never succeed.
init_database()


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    return response


@app.get("/")
@app.get("/health")
def health():
    return jsonify({"ok": True, "status": "online"}), 200


@app.get("/api/movies")
def api_movies():
    q = (request.args.get("q") or "").strip()
    genre = (request.args.get("genre") or "").strip()
    country = (request.args.get("country") or "").strip()
    section = (request.args.get("section") or "all").strip().lower()
    limit = request.args.get("limit", "150")

    try:
        movies = get_catalog_movies_v2(
            q=q,
            genre=genre,
            country=country,
            section=section,
            limit=max(1, min(int(limit), 2000)),
        )
        popular = get_catalog_movies_v2(section="popular", limit=1)
        weekly_movie = popular[0] if popular else (movies[0] if movies else None)
        return jsonify({
            "ok": True,
            "movies": movies,
            "weekly_movie": weekly_movie,
            "default_poster_url": DEFAULT_POSTER_URL,
        }), 200
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "limit must be an integer"}), 400
    except Exception:
        app.logger.exception("Movie catalog request failed")
        return jsonify({"ok": False, "error": "Internal server error"}), 500


@app.get("/api/movies/<code>")
def api_movie_detail(code):
    parts = get_movies(code, count_view=False)
    if not parts:
        return jsonify({"ok": False, "error": "Not found"}), 404
    head = parts[0]
    return jsonify({
        "ok": True,
        "movie": {
            "code": head["code"],
            "name": head["name"],
            "poster_url": head.get("poster_url") or DEFAULT_POSTER_URL,
            "genre": head.get("genre") or "",
            "country": head.get("country") or "",
            "year": head.get("year"),
            "views": sum(int(p.get("views") or 0) for p in parts),
            "parts_count": len(parts),
        },
    }), 200


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
    
