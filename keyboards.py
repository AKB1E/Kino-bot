"""Serial klaviaturalari: bot va web app bir xil ko'rinish ishlatadi."""
import html

PER_PAGE, PER_ROW = 20, 5


def movie_caption(m, idx, total, bot_username=""):
    """Bot va web app yuboradigan to'liq kino ma'lumotlari."""
    esc = lambda v: html.escape(str(v), quote=False)
    lines = [
        f"🎬 <b>{esc(m.get('name', 'Noma’lum kino'))}</b>",
        f"🔢 Kod: <code>{esc(m.get('code', ''))}</code>" + (f" • 🎞 {idx + 1}/{total}-qism" if total > 1 else ""),
    ]
    if m.get("genre"):
        lines.append(f"🎭 Janr: {esc(m['genre'])}")
    if m.get("quality"):
        lines.append(f"🎞 Sifat: {esc(m['quality'])}")
    if m.get("country"):
        lines.append(f"🌍 Davlat: {esc(m['country'])}")
    if m.get("year"):
        lines.append(f"📅 Yil: {esc(m['year'])}")
    if m.get("lang"):
        lines.append(f"🗣 Til: {esc(m['lang'])}")
    lines.append(f"👁 Ko'rildi: {m.get('views', 0)} marta" + (f" • @{bot_username}" if bot_username else ""))
    extra = (m.get("caption") or "").strip()
    if extra and extra != m.get("name"):
        lines.append("\n" + esc(extra[:450]))
    return "\n".join(lines)


def movie_rows(code, total, idx, bot_username=""):
    if total > 1:
        return part_rows(code, total, idx, bot_username)
    return [[_btn("⭐ Baholash", f"rt:{code}:0")]]


def _btn(text, data):
    return {"text": text, "callback_data": data}


def episodes_rows(code, total, page=0, watched=()):
    pages = (total + PER_PAGE - 1) // PER_PAGE
    page = min(max(page, 0), pages - 1)
    rows = []
    if watched:
        last = min(max(watched), total)
        rows.append([_btn(f"▶️ Davom etish: {last}-qism", f"part:{code}:{last - 1}")])
    nums = list(range(page * PER_PAGE + 1, min((page + 1) * PER_PAGE, total) + 1))
    for i in range(0, len(nums), PER_ROW):
        rows.append([_btn(f"✅ {n}" if n in watched else str(n), f"part:{code}:{n - 1}")
                     for n in nums[i:i + PER_ROW]])
    if pages > 1:
        nav = [_btn(f"{page + 1}/{pages}", "noop")]
        if page > 0:
            nav.insert(0, _btn("⬅️", f"pg:{code}:{page - 1}"))
        if page < pages - 1:
            nav.append(_btn("➡️", f"pg:{code}:{page + 1}"))
        rows.append(nav)
    return rows


def part_rows(code, total, idx, bot_username=""):
    nav = [_btn("📁 Qismlar", f"ls:{code}:{idx // PER_PAGE}")]
    if idx > 0:
        nav.insert(0, _btn(f"⬅️ {idx}-qism", f"part:{code}:{idx - 1}"))
    if idx < total - 1:
        nav.append(_btn(f"{idx + 2}-qism ➡️", f"part:{code}:{idx + 1}"))
    rows = [nav, [_btn("⭐ Baholash", f"rt:{code}:0")]]
    if bot_username:
        # Keep the legacy deep-link contract: start=<movie code>.
        # Telegram opens the bot and /start receives the exact code.
        link = f"https://t.me/{bot_username}?start={code}"
        rows.append([{"text": "▶️ Tomosha qilish", "url": link}])
        rows.append([{"text": "↗️ Ulashish", "url": f"https://t.me/share/url?url={link}"}])
    return rows
