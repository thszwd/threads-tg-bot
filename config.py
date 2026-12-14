import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# Telegram
BOT_TOKEN = os.getenv("BOT_TOKEN")

# PostgreSQL
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://user:password@localhost/threads_bot"
)

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не установлен в .env файле")

# Параметры бота
INACTIVITY_THRESHOLD_DAYS = int(os.getenv("INACTIVITY_THRESHOLD_DAYS", "7"))
STATS_AGGREGATION_INTERVAL_HOURS = int(os.getenv("STATS_AGGREGATION_INTERVAL_HOURS", "1"))
