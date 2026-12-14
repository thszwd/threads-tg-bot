import asyncio
import logging
from aiogram import Bot, Dispatcher, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Update
from sqlalchemy.ext.asyncio import AsyncSession
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import BOT_TOKEN
from db.database import Database
from tasks.background import BackgroundScheduler

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class DatabaseMiddleware(BaseMiddleware):
    """Middleware для инъекции сессии БД в обработчики"""

    def __init__(self, db: Database):
        self.db = db
        super().__init__()

    async def __call__(self, handler, event, data):
        async with self.db.async_session() as session:
            data["session"] = session
            # Сообщение юзера в групповом чате гасит активный вызов @all.
            # Middleware стоит на dp.update, поэтому event — объект Update,
            # а не Message: достаём message из него
            if isinstance(event, Update) and event.message:
                msg = event.message
                if (
                    msg.from_user
                    and not msg.from_user.is_bot
                    and msg.chat
                    and msg.chat.type in ("group", "supergroup")
                ):
                    await self.db.mark_summon_responded(
                        session, msg.chat.id, msg.from_user.id
                    )
            result = await handler(event, data)
            # Гарантия сохранения метки ответа и логов хендлера
            # (двойной коммит в хендлере безвреден)
            await session.commit()
            return result


async def setup_handlers(dp: Dispatcher, db: Database):
    """Регистрирует все обработчики"""
    from handlers import setup_handlers as setup_all_handlers

    await setup_all_handlers(dp, db)


async def main():
    """Запускает бота"""
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    db = Database()

    # Инициализируем БД
    await db.init_db()

    # Добавляем middleware для БД
    dp.update.middleware(DatabaseMiddleware(db))

    # Регистрируем обработчики
    await setup_handlers(dp, db)

    # Инициализируем фоновый scheduler для агрегации статистики
    scheduler = AsyncIOScheduler()
    background_scheduler = BackgroundScheduler(db, bot)

    scheduler.add_job(
        background_scheduler.aggregate_daily_stats,
        "cron",
        hour=0,
        minute=0,
        id="daily_stats",
    )
    scheduler.add_job(
        background_scheduler.aggregate_weekly_stats,
        "cron",
        day_of_week="mon",
        hour=0,
        minute=0,
        id="weekly_stats",
    )
    scheduler.add_job(
        background_scheduler.aggregate_monthly_stats,
        "cron",
        day=1,
        hour=0,
        minute=0,
        id="monthly_stats",
    )
    scheduler.add_job(
        background_scheduler.cleanup_old_logs,
        "cron",
        hour=2,
        minute=0,
        id="cleanup_logs",
    )
    scheduler.add_job(
        background_scheduler.process_summons,
        "interval",
        minutes=1,
        id="process_summons",
    )

    scheduler.start()

    logger.info("Бот запущен")
    try:
        # allowed_updates: иначе Telegram не шлёт message_reaction-апдейты
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler.shutdown()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
