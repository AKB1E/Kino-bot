import os, re, json, hmac, hashlib, time, logging, urllib.request
from urllib.parse import urlsplit, parse_qs, unquote, quote
from database import (
    get_catalog_movies_v2, get_movies, get_movie_part, DEFAULT_POSTER_URL,
    get_channels_by_type, has_join_request, run_sql, update_movie_poster,
    get_user_favorites, toggle_user_favorite, get_user_watched, mark_user_watched, get_admin_ids,
)
from config import BOT_TOKEN, ADMIN_ID
from keyboards import movie_caption, movie_rows
import vip

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/music.mp3": ("music.mp3", "audio/mpeg"),
}
_posters = {}
_SEND_COOLDOWN = {}
MAX_INIT_DATA_AGE = 86400  # 24 soat


def check_rate_limit(uid: int, seconds: float = 3.0) -> bool:
    now = time.monotonic()
    last = _SEND_COOLDOWN.get(uid, 0.0)
    if now - last < seconds:
        return False
    _SEND_COOLDOWN[uid] = now
    if len(_SEND_COOLDOWN) > 5000:
        cutoff = now - 60.0
        for k in [k for k, v in _SEND_COOLDOWN.items() if v < cutoff]:
            _SEND_COOLDOWN.pop(k, None)
    return True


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
        auth_date = int(pairs.get("auth_date", "0") or 0)
        if auth_date and (time.time() - auth_date) > MAX_INIT_DATA_AGE:
            return None
        check_str = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc_hash = hmac.new(secret, check_str.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        user_obj = json.loads(pairs.get("user") or "{}")
        return user_obj if user_obj.get("id") else None
    except Exception:
        return None


_username = ""


def bot_username():
    global _username
    if not _username:
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{BOT_TOKEN}/getMe", timeout=10) as r:
                _username = json.load(r)["result"].get("username") or ""
        except Exception:
            logging.warning("Bot username olinmadi")
    return _username


def is_admin(user_id):
    return user_id == ADMIN_ID or user_id in get_admin_ids()


def is_subscribed(user_id):
    if vip.is_vip(user_id):
        return True
    for ch in get_channels_by_type("sub") + get_channels_by_type("request"):
        ref = str(ch["channel_id"]).strip()
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/getChatMember?chat_id={quote(ref)}&user_id={int(user_id)}"
            with urllib.request.urlopen(url, timeout=10) as r:
                member = json.load(r)["result"]
        except Exception:
            logging.warning("Kanal tekshirilmadi: %s", ref)
            continue
        joined = member["status"] in ("member", "administrator", "creator") or bool(
            member["status"] == "restricted" and member.get("is_member"))
        if not joined and not (ch["channel_type"] == "request" and has_join_request(user_id, ch["channel_id"])):
            return False
    return True


def enrich(m, stats):
    text = m.pop("caption", "") or ""
    for key, word in (("genre", "Janr"), ("country", "Davlat"), ("year", "Yil"), ("lang", r"\bTil")):
        found = re.search(word + r"[^:\n]{0,6}:\s*([^\n]+)", text, re.I)
        if not m.get(key) and found:
            value = found[1].strip(" ,.#")
            if key == "year":
                digits = re.search(r"(19|20)\d\d", value)
                value = int(digits[0]) if digits else None
            m[key] = value
    m["name"] = re.sub(r"^\W*(nomi\s*:\s*)", "", m["name"] or "", flags=re.I) or m["name"]
    m.update(stats.get(str(m["code"]), {}))


def view_stats():
    stats = {}
    for r in run_sql("""SELECT code, count(*) FILTER (WHERE at > now() - interval '1 day') AS day,
            count(*) FILTER (WHERE at > now() - interval '7 days') AS week, count(*) AS month
            FROM view_log WHERE at > now() - interval '30 days' GROUP BY code"""):
        stats.setdefault(r.pop("code"), {}).update(r)
    for r in run_sql("SELECT code, round(avg(stars), 1)::float AS rating FROM ratings GROUP BY code"):
        stats.setdefault(r.pop("code"), {}).update(r)
    return stats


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


def send_movie_via_bot_api(chat_id: int, code: str, part_num: int = 1):
    idx = max(0, int(part_num or 1) - 1)
    m, total = get_movie_part(code, part_index=idx, count_view=True)
    if not m:
        return False, "Kino topilmadi"
    caption = movie_caption(m, min(idx, total - 1), total, bot_username())
    base = f"https://api.telegram.org/bot{BOT_TOKEN}"
    m_type, f_id = m["media_type"], m["file_id"]
    if m_type == "video" and f_id:
        endpoint, field = "sendVideo", "video"
    elif m_type == "photo" and f_id:
        endpoint, field = "sendPhoto", "photo"
    elif m_type == "document" and f_id:
        endpoint, field = "sendDocument", "document"
    else:
        endpoint, field = "sendMessage", "text"

    payload = {"chat_id": int(chat_id), "parse_mode": "HTML", "protect_content": vip.is_vip_movie(code)}
    if endpoint == "sendMessage":
        payload["text"] = caption
    else:
        payload[field] = f_id
        payload["caption"] = caption

    payload["reply_markup"] = {"inline_keyboard": movie_rows(m["code"], total, min(idx, total - 1), bot_username())}

    req = urllib.request.Request(
        f"{base}/{endpoint}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        res = json.loads(r.read().decode())
        if not res.get("ok"):
            return False, res.get("description") or "Telegram yubora olmadi"
    thumb = (res["result"].get("video") or {}).get("thumbnail")
    if thumb and m.get("poster_url") in ("", None, DEFAULT_POSTER_URL):
        update_movie_poster(code, "tg:" + thumb["file_id"])
    return True, "Yuborildi"


def respond(target, range_header=None, method="GET", body_bytes=b"", init_data_header=""):
    path = urlsplit(target).path
    cors = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Content-Type, X-Telegram-Init-Data",
    }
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
            locked, stats = vip.vip_codes(), view_stats()
            for m in movies:
                enrich(m, stats)
                m["vip"] = str(m["code"]) in locked
                m["poster_url"] = public_poster(m["code"], m.get("poster_url"))
            top = max(movies, key=lambda m: int(m.get("views") or 0), default=None)
            payload = {
                "ok": True,
                "movies": movies,
                "weekly_movie": top,
                "default_poster_url": DEFAULT_POSTER_URL,
                "donate_card": os.getenv("DONATE_CARD", ""),
                "donate_name": os.getenv("DONATE_NAME", ""),
            }
            return 200, {**cors, "Content-Type": "application/json"}, json.dumps(payload, default=str).encode()

        if path.startswith("/api/movies/"):
            code = unquote(path[len("/api/movies/"):].strip("/"))
            parts = get_movies(code, count_view=False)
            if not parts:
                return 404, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"Not found"}'
            head = parts[0]
            payload = {
                "ok": True,
                "movie": {
                    "code": head["code"],
                    "name": head["name"],
                    "poster_url": public_poster(head["code"], head.get("poster_url")) or DEFAULT_POSTER_URL,
                    "genre": head.get("genre") or "",
                    "country": head.get("country") or "",
                    "year": head.get("year"),
                    "quality": head.get("quality") or "",
                    "lang": head.get("lang") or "",
                    "caption": head.get("caption") or "",
                    "views": sum(int(p.get("views") or 0) for p in parts),
                    "parts_count": len(parts),
                },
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
                    part_num = max(1, int(data.get("part") or 1))
                    mark_user_watched(uid, code, part_num)
                    return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True}).encode()
            favs = get_user_favorites(uid)
            watched = get_user_watched(uid)
            return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True, "favorites": favs, "watched": watched}).encode()

        if path == "/api/send-movie" and method == "POST":
            user = verify_telegram_init_data(init_data_header)
            if not user:
                return 401, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"Unauthorized"}'
            uid = int(user["id"])
            if not check_rate_limit(uid, 3.0):
                return 429, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"rate_limit"}'
            data = json.loads(body_bytes.decode() or "{}")
            code = str(data.get("code") or "").strip()
            part_num = max(1, int(data.get("part") or 1))
            if not code:
                return 400, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"Code required"}'
            if not (is_admin(uid) or is_subscribed(uid)):
                return 403, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"subscribe"}'
            if vip.is_vip_movie(code) and not (is_admin(uid) or vip.is_vip(uid)):
                return 403, {**cors, "Content-Type": "application/json"}, b'{"ok":false,"error":"vip"}'
            ok, msg = send_movie_via_bot_api(uid, code, part_num)
            if ok:
                mark_user_watched(uid, code, part_num)
                return 200, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": True, "message": msg}).encode()
            return 400, {**cors, "Content-Type": "application/json"}, json.dumps({"ok": False, "error": msg}).encode()

        if path.startswith("/poster/"):
            code = unquote(path[len("/poster/"):].strip("/"))
            parts = get_movies(code, count_view=False)
            url = next((p.get("poster_url") or "" for p in parts if (p.get("poster_url") or "").startswith("tg:")), "")
            if url:
                data = telegram_file(url[3:])
                return 200, {"Content-Type": "image/jpeg", "Cache-Control": "public, max-age=86400"}, data

        if path in FILES:
            name, ctype = FILES[path]
            file_path = os.path.join(ROOT, name)
            if not os.path.isfile(file_path):
                return 404, {**cors, "Content-Type": "text/plain"}, b"File not found"
            with open(file_path, "rb") as f:
                data = f.read()
            headers = {"Content-Type": ctype}
            if name.endswith(".html"):
                headers["Cache-Control"] = "no-cache"  # yangilanish telefonda darhol ko'rinsin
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
