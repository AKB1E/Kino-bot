import os
from dotenv import load_dotenv

# .env faylini yuklash
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", 0))
CHANNEL_ID = os.getenv("CHANNEL_ID")

# Token mavjudligini tekshirish
if not BOT_TOKEN:
    raise ValueError("Xatolik: BOT_TOKEN topilmadi!")
  
