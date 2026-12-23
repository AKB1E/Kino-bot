import os, re, json, logging, urllib.request
from urllib.parse import urlsplit, parse_qs
from database import get_catalog_movies_v2, get_movies, DEFAULT_POSTER_URL
from config import BOT_TOKEN

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/index.html": ("index.html", "text/html; charset=utf-8"),
         "/music.mp3": ("music.mp3", "audio/mpeg")}
_posters = {}


def public_poster(code, url):
    return f"/poster/{code}?v={url[-10:]}" if (url or "").startswith("tg:") else url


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


def respond(target, range_header=None):
    """(status, headers, body) qaytaradi"""
    path = urlsplit(target).path
    try:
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
            body = json.dumps({"ok": True, "movies": movies, "weekly_movie": top,
                               "default_poster_url": DEFAULT_POSTER_URL}, default=str).encode()
            return 200, {"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"}, body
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
                # iPhone audio uchun Range qo'llab-quvvatlashi shart
                headers["Accept-Ranges"] = "bytes"
                m = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header or "")
                if m and int(m[1]) < len(data):
                    start, end = int(m[1]), min(int(m[2] or len(data) - 1), len(data) - 1)
                    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                    return 206, headers, data[start:end + 1]
            return 200, headers, data
    except Exception:
        logging.exception("Web xatosi: %s", path)
        return 500, {"Content-Type": "application/json"}, b'{"ok":false,"error":"Server xatosi"}'
    return 404, {"Content-Type": "text/plain"}, b"Not found"
