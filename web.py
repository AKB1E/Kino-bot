import os, re, json, hmac, hashlib, logging, urllib.request
from urllib.parse import urlsplit, parse_qs, unquote
from database import (
    get_catalog_movies_v2, get_movies, DEFAULT_POSTER_URL,
    get_user_favorites, toggle_user_favorite, get_user_watched, mark_user_watched,
)
from config import BOT_TOKEN

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/music.mp3": ("music.mp3", "audio/mpeg"),
}
_posters = {}


def verify_telegram_init_data(init_data: str):
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = {}
        for part in init_data.split("&"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            pairs[unquote(k)] = unquote(v)
        received_hash = pairs.pop("hash", None)
        if not received_hash:
            return None
        check_str = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc_hash = hmac.new(secret, check_str.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        user_raw = pairs.get("user")
        if not user_raw:
            return None
        user_obj = json.loads(user_raw)
        if not user_obj.get("id"):
            return None
        return user_obj
    except Exception:
        return None


def public_poster(code, url):
    if (url or "").startswith("tg:"):
        tail = hashlib.sha256(url.encode()).hexdigest()[:10]
        return f"/poster/{code}?v={tail}"
    return url


def telegram_file(file_id):
    if file_id not in _posters:
        base = "https://api.telegram.org"
        with urllib.request.urlopen(f"{base}/bot{BOT_TOKEN}/getFile?file_id={file_id}", timeout=15) as r:
            path = json.load(r)["result"]["file_path"]
        with urllib.request.urlopen(f"{base}/file/bot{BOT_TOKEN}/{path}", timeout=20) as r:
            if len(_posters) >= 200:
                _posters.clear()
            _posters[file_id] = r.read()
    return _posters[file_id]


def respond(target, range_header=None, method="GET", body_bytes=b"", init_data_header=""):
    """(status, headers, body) qaytaradi"""
    path = urlsplit(target).path
    cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type, X-Telegram-Init-Data"}
    try:
        if method == "OPTIONS":
            return 204, {**cors, "Access-Control-Allow-Methods": "GET, POST, OPTIONS"}, b""
        if path == "/health":
            return 200, {"Content-Type": "text/plain"}, b"OK"
        if path == "/api/movies":
            params = parse_qs(urlsplit(target).query)
            one = lambda key, default="": (params.get(key) or [default])[0]
            movies = get_catalog_movies_v2(
                q=one("q"), genre=one("genre"), country=one("country"),
                section=one("section", "all"), limit=min(int(one("limit", "2000") or 2000), 2000)
            )
            for m in movies:
                m["poster_url"] = public_poster(m["code"], m.get("poster_url"))
            top = max(movies, key=lambda m: int(m.get("views") or 0), default=None)
            payload = {
                "ok": True,
                "movies": movies,
                "weekly_movie": top,
                "default_poster_url": DEFAULT_POSTER_URL,
            }
            return 200, {**cors, "Content-Type": "application/json"}, json.dumps(payload, default=str).encode()

        if path == "/api/user/sync":
            user = verify_telegram_init_data(init_data_header)
            if not user:
                return 401, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"Unauthorized"}'
            uid = int(user["id"])
            if method == "POST":
                data = json.loads(body_bytes.decode() or "{}")
                action = data.get("action")
                code = str(data.get("code") or "").strip()
                if action == "toggle_favorite" and code:
                    saved = toggle_user_favorite(uid, code)
                    return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True, "saved": saved}).encode()
                if action == "mark_watched" and code:
                    part_num = int(data.get("part") or 1)
                    mark_user_watched(uid, code, part_num)
                    return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True}).encode()
            favs = get_user_favorites(uid)
            watched = get_user_watched(uid)
            return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True, "favorites": favs, "watched": watched}).encode()

        if path.startswith("/poster/"):
            code = path[len("/poster/"):].strip("/")
            parts = get_movies(code, count_view=False)
            url = next((p.get("poster_url") or "" for p in parts if (p.get("poster_url") or "").startswith("tg:")), "")
            if url:
                data = telegram_file(url[3:])
                return 200, {"Content-Type": "image/jpeg", "Cache-Control": "public, max-age=86400"}, data

        if path in FILES:
            name, ctype = FILES[path]
            with open(os.path.join(ROOT, name), "rb") as f:
                data = f.read()
            headers = {"Content-Type": ctype}
            if name.endswith(".mp3"):
                headers["Accept-Ranges"] = "bytes"
                m = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header or "")
                if m and int(m[1]) < len(data):
                    start, end = int(m[1]), min(int(m[2] or len(data) - 1), len(data) - 1)
                    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                    return 206, headers, data[start:end + 1]
            return 200, headers, data
    except Exception:
        logging.exception("Web xatosi: %s", path)
        return 500, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"Server xatosi"}'
    return 404, {"Content-Type": "text/plain"}, b"Not found"
