import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", 0))

channels_env = os.getenv("REQUIRED_CHANNELS", "")
REQUIRED_CHANNELS = [ch.strip() for ch in channels_env.split(",") if ch.strip()]
