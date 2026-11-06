import asyncio
import logging
import os
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from dotenv import load_dotenv
from database import init_db, add_movie, get_movie

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", 0))

# Loggingni sozlash
logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# /start komandasi
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        f"Assalomu alaykum, **{message.from_user.first_name}**!\n\n"
        "🎬 Kino ko'rish uchun menga kino kodini yuboring (masalan: `1`, `5` yoki boshqa kod):",
        parse_mode="Markdown"
    )

# Kino kodini qabul qilish va kinoni yuborish
@dp.message(F.text & ~F.text.startswith("/"))
async def send_cinema(message: types.Message):
    movie_code = message.text.strip()
    movie = get_movie(movie_code)
    
    if movie:
        file_id, caption = movie
        await message.answer_video(
            video=file_id, 
            caption=f"{caption}\n\n🤖 Botimiz manzili: @{message.bot.username}"
        )
    else:
        await message.answer("❌ Bunday kodli kino topilmadi. Iltimos, kodni tekshirib qaytadan yuboring.")

# Admin uchun /add buyrug'i haqida yo'riqnoma
@dp.message(Command("add"))
async def cmd_add(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "📥 **Kinoni qo'shish tartibi:**\n\n"
        "Videoni yuboring va uning izohiga (caption) quyidagi formatni yozing:\n"
        "`kod | Kino nomi va ta'rifi`\n\n"
        "Masalan: `1 | Forsaj 9 (2021) Uzbek tilida`",
        parse_mode="Markdown"
    )

# Videoni qabul qilib bazaga saqlash (Faqat admin uchun)
@dp.message(F.video)
async def save_movie(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    
    if message.caption:
        try:
            parts = message.caption.split("|", 1)
            movie_id = parts[0].strip()
            caption = parts[1].strip() if len(parts) > 1 else ""
            
            add_movie(movie_id, message.video.file_id, caption)
            await message.reply(
                f"✅ **Kino muvaffaqiyatli saqlandi!**\n\n"
                f"📌 Kodi: `{movie_id}`\n"
                f"📝 Nomi: {caption}",
                parse_mode="Markdown"
            )
        except Exception as e:
            await message.reply(f"❌ Xatolik yuz berdi: {e}")
    else:
        await message.reply("❌ Videoga kod yozilmadi! Masalan: `1 | Kino nomi` formatida izoh yozib yuboring.")

async def main():
    # Boshqa joyda bot ishlab turgan bo'lsa, eskisini to'xtatib, yangisini ishga tushiramiz
    await bot.delete_webhook(drop_pending_updates=True)
    
    # Neon bazasini ishga tushirish
    init_db()
    print("🚀 Bot muvaffaqiyatli ishga tushdi va ishlamoqda...")
    
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
    
