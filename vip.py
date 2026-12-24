"""VIP: baza, admin panel, chek va Telegram Stars to'lovlari."""
import html
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, LabeledPrice
from telegram.ext import (ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
                          MessageHandler, PreCheckoutQueryHandler, filters)
from database import get_connection

# kun so'm stars (admin paneldan o'zgartiriladi)
DEFAULT_TARIFFS = "7 5000 25\n30 15000 75\n90 39000 195"
_is_admin, _admin_id, _menu = None, 0, set()


def q(sql, args=()):
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return [dict(r) for r in cur.fetchall()] if cur.description else []
    finally:
        conn.close()


def init():
    q("""CREATE TABLE IF NOT EXISTS vip_users(user_id BIGINT PRIMARY KEY, until TIMESTAMPTZ NOT NULL);
         CREATE TABLE IF NOT EXISTS vip_movies(code TEXT PRIMARY KEY);
         CREATE TABLE IF NOT EXISTS vip_settings(key TEXT PRIMARY KEY, value TEXT);
         CREATE TABLE IF NOT EXISTS vip_payments(id SERIAL PRIMARY KEY, user_id BIGINT, days INT,
             method TEXT, amount INT, status TEXT DEFAULT 'pending', charge_id TEXT UNIQUE,
             created_at TIMESTAMPTZ DEFAULT now());""")


def is_vip(uid):
    return bool(q("SELECT 1 FROM vip_users WHERE user_id=%s AND until>now()", (uid,)))


def vip_codes():
    return {r["code"] for r in q("SELECT code FROM vip_movies")}


def is_vip_movie(code):
    return bool(q("SELECT 1 FROM vip_movies WHERE code=%s", (str(code),)))


def grant(uid, days):
    q("""INSERT INTO vip_users VALUES(%s, now()+make_interval(days=>%s))
         ON CONFLICT(user_id) DO UPDATE SET until=GREATEST(vip_users.until, now())+make_interval(days=>%s)""",
      (uid, days, days))


def setting(key, default=""):
    r = q("SELECT value FROM vip_settings WHERE key=%s", (key,))
    return r[0]["value"] if r else default


def save(key, value):
    q("INSERT INTO vip_settings VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", (key, value))


def parse_tariffs(text):
    out = {}
    for line in text.strip().splitlines():
        days, som, stars = map(int, line.split())
        if not (0 < days <= 3650 and som > 0 and stars > 0):
            raise ValueError
        out[days] = (som, stars)
    if not out:
        raise ValueError
    return out


def tariffs():
    return parse_tariffs(setting("tariffs", DEFAULT_TARIFFS))


async def offer(update, context):
    rows = [[B(f"💎 {d} kun: {s:,} so'm / {st} ⭐".replace(",", " "), callback_data=f"vip:buy:{d}")]
            for d, (s, st) in tariffs().items()]
    await context.bot.send_message(
        update.effective_chat.id,
        "💎 <b>VIP obuna</b>\n\n• Yopiq kino va seriallar\n• Majburiy obunasiz foydalanish\n\nTarifni tanlang:",
        parse_mode="HTML", reply_markup=M(rows))


def panel():
    n = q("SELECT count(*) AS n FROM vip_users WHERE until>now()")[0]["n"]
    items = [("➕ VIP berish", "grant"), ("➖ VIP olish", "revoke"), ("👥 VIP ro'yxati", "users"),
             ("🔒 Kinoni VIP qilish / ochish", "movie"), ("🎬 VIP kinolar", "movies"),
             ("🧾 Kutilayotgan cheklar", "pending"), ("💰 Tariflar", "tariffs"), ("💳 Karta", "card")]
    return f"💎 <b>VIP BOSHQARUVI</b>\nFaol obunachilar: <b>{n}</b>", M([[B(t, callback_data=f"vip:{a}")] for t, a in items])


async def show_panel(update, context):
    text, markup = panel()
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=markup)


async def send_receipt(context, chat_id, p):
    await context.bot.send_photo(
        chat_id, p["charge_id"].split("|")[0],
        caption=f"🧾 Chek #{p['id']}\nID: {p['user_id']}\n{p['days']} kun, {p['amount']} so'm",
        reply_markup=M([[B("✅ Tasdiqlash", callback_data=f"vip:ok:{p['id']}"),
                         B("❌ Rad etish", callback_data=f"vip:no:{p['id']}")]]))


async def on_button(update, context):
    query = update.callback_query
    await query.answer()
    uid, parts = query.from_user.id, query.data.split(":")
    action, chat = parts[1], query.message.chat_id
    say = context.bot.send_message
    context.user_data.pop("vip_wait", None)
    if action == "buy":
        d = int(parts[2])
        if d not in tariffs():
            return await offer(update, context)
        rows = [[B("⭐ Telegram Stars", callback_data=f"vip:stars:{d}")]]
        if setting("card"):
            rows.append([B("💳 Karta (chek yuborish)", callback_data=f"vip:pay:{d}")])
        return await say(chat, "To'lov usulini tanlang:", reply_markup=M(rows))
    if action in ("stars", "pay") and int(parts[2]) not in tariffs():
        return await offer(update, context)
    if action == "stars":
        d = int(parts[2])
        return await context.bot.send_invoice(chat, title=f"VIP {d} kun", description="VIP obuna",
                                              payload=f"vip:{d}", provider_token="", currency="XTR",
                                              prices=[LabeledPrice(f"{d} kun", tariffs()[d][1])])
    if action == "pay":
        d = int(parts[2])
        context.user_data["vip_receipt"] = d
        return await say(chat, f"💳 {setting('card')}\nSumma: {tariffs()[d][0]} so'm\n\nTo'lovdan keyin chek rasmini shu yerga yuboring.")
    if not _is_admin(uid):
        return
    if action in ("ok", "no"):
        status = "paid" if action == "ok" else "rejected"
        r = q("UPDATE vip_payments SET status=%s WHERE id=%s AND status='pending' RETURNING user_id, days",
              (status, int(parts[2])))
        if not r:
            return await say(chat, "Bu chek allaqachon ko'rib chiqilgan.")
        if action == "ok":
            grant(r[0]["user_id"], r[0]["days"])
        await query.edit_message_reply_markup(None)
        await say(chat, "✅ Tasdiqlandi" if action == "ok" else "❌ Rad etildi")
        return await say(r[0]["user_id"], "🎉 VIP faollashtirildi!" if action == "ok" else "❌ Chek rad etildi. Admin bilan bog'laning.")
    if action == "users":
        rows = q("SELECT user_id, until FROM vip_users WHERE until>now() ORDER BY until LIMIT 80")
        return await say(chat, "\n".join(f"{r['user_id']}: {r['until']:%d.%m.%Y} gacha" for r in rows) or "VIP foydalanuvchi yo'q.")
    if action == "movies":
        return await say(chat, "VIP kodlar: " + (", ".join(sorted(vip_codes()))[:3500] or "yo'q"))
    if action == "pending":
        rows = q("SELECT * FROM vip_payments WHERE status='pending' AND method='card' ORDER BY id LIMIT 10")
        for p in rows:
            await send_receipt(context, chat, p)
        if not rows:
            await say(chat, "Kutilayotgan chek yo'q.")
        return
    prompts = {"grant": "ID va kunni yuboring, masalan: 123456789 30", "revoke": "Foydalanuvchi ID sini yuboring:",
               "movie": "Kino kodini yuboring (VIP bo'lsa ochiladi, ochiq bo'lsa VIP bo'ladi):",
               "tariffs": "Har qatorga: kun so'm stars\n\nHozirgi:\n" + setting("tariffs", DEFAULT_TARIFFS),
               "card": "Karta raqami va egasini yuboring:"}
    if action in prompts:
        context.user_data["vip_wait"] = action
        await say(chat, prompts[action])


async def on_text(update, context):
    wait = context.user_data.get("vip_wait")
    if not wait or not _is_admin(update.effective_user.id):
        return
    text = update.message.text.strip()
    context.user_data.pop("vip_wait")
    if text in _menu:
        return
    try:
        if wait == "grant":
            uid, days = map(int, text.split())
            if not 0 < days <= 3650:
                raise ValueError
            grant(uid, days)
        elif wait == "revoke":
            q("DELETE FROM vip_users WHERE user_id=%s", (int(text),))
        elif wait == "movie":
            if is_vip_movie(text):
                q("DELETE FROM vip_movies WHERE code=%s", (text,))
            elif q("SELECT 1 FROM movies WHERE code=%s LIMIT 1", (text,)):
                q("INSERT INTO vip_movies VALUES(%s)", (text,))
            else:
                raise ValueError
        elif wait == "tariffs":
            parse_tariffs(text)
            save("tariffs", text)
        else:
            save("card", html.unescape(text))
        answer = "✅ Saqlandi"
        if wait == "movie":
            answer += ": endi VIP" if is_vip_movie(text) else ": endi hammaga ochiq"
    except ValueError:
        answer = "❌ Noto'g'ri ma'lumot. Tugmani qayta bosib urinib ko'ring."
    await update.message.reply_text(answer)
    raise ApplicationHandlerStop


async def on_photo(update, context):
    days = context.user_data.pop("vip_receipt", None)
    if not days or days not in tariffs():
        return
    uid = update.effective_user.id
    p = q("""INSERT INTO vip_payments(user_id,days,method,amount,charge_id) VALUES(%s,%s,'card',%s,%s) RETURNING *""",
          (uid, days, tariffs()[days][0], f"{update.message.photo[-1].file_id}|{uid}|{update.message.message_id}"))[0]
    await update.message.reply_text("✅ Chek qabul qilindi. Admin tekshirgach VIP yoqiladi.")
    await send_receipt(context, _admin_id, p)
    raise ApplicationHandlerStop


async def pre_checkout(update, context):
    pc = update.pre_checkout_query
    days = int(pc.invoice_payload.split(":")[1])
    ok = days in tariffs() and pc.total_amount == tariffs()[days][1]
    await pc.answer(ok=ok, error_message=None if ok else "Tarif o'zgargan, qaytadan /vip bosing.")


async def paid(update, context):
    pay = update.message.successful_payment
    days = int(pay.invoice_payload.split(":")[1])
    new = q("""INSERT INTO vip_payments(user_id,days,method,amount,status,charge_id) VALUES(%s,%s,'stars',%s,'paid',%s)
               ON CONFLICT(charge_id) DO NOTHING RETURNING id""",
            (update.effective_user.id, days, pay.total_amount, pay.telegram_payment_charge_id))
    if new:
        grant(update.effective_user.id, days)
    await update.message.reply_text("🎉 VIP faollashtirildi!")


def register(app, is_admin, admin_id, menu_texts):
    global _is_admin, _admin_id, _menu
    _is_admin, _admin_id, _menu = is_admin, admin_id, set(menu_texts)
    init()
    private = filters.ChatType.PRIVATE
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text), group=-1)
    app.add_handler(MessageHandler(private & filters.PHOTO, on_photo), group=-1)
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, paid), group=-1)
    app.add_handler(PreCheckoutQueryHandler(pre_checkout))
    app.add_handler(CommandHandler("vip", offer, filters=private))
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^vip:"))
