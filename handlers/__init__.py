"""Инициализация обработчиков"""

from aiogram import Dispatcher
from db.database import Database


async def setup_handlers(dp: Dispatcher, db: Database) -> None:
    """Регистрирует все группы обработчиков"""

    # /start и /help — раньше activity, чтобы команды обрабатывались первыми
    from handlers.commands import setup_handlers as setup_commands

    setup_commands(dp, db)

    # Русские команды статистики — до activity, чтобы не гасились логгером
    from handlers.stats import router as stats_router
    from handlers.stats import register_stats_handlers

    dp.include_router(stats_router)
    register_stats_handlers(stats_router, db)

    # Импортируем и регистрируем админские команды
    from handlers.admin import router as admin_router
    from handlers.admin import register_admin_handlers

    dp.include_router(admin_router)
    register_admin_handlers(admin_router, db)

    # Импорт истории чата из экспорта (файл с подписью «парсер»)
    from handlers.parser import router as parser_router
    from handlers.parser import register_parser_handlers

    dp.include_router(parser_router)
    register_parser_handlers(parser_router, db)

    # Импортируем и регистрируем обработчик вызова @all
    # summon — до inactive и activity: текст «@all ...» не должен гаситься catch-all
    from handlers.summon import router as summon_router
    from handlers.summon import register_summon_handlers

    dp.include_router(summon_router)
    register_summon_handlers(summon_router, db)

    # Импортируем и регистрируем обработчики неактивных пользователей
    from handlers.inactive import router as inactive_router
    from handlers.inactive import register_inactive_handlers

    dp.include_router(inactive_router)
    register_inactive_handlers(inactive_router, db)

    # Импортируем и регистрируем обработчики активности
    # activity — ПОСЛЕДНИМ: его catch-all глотает все текстовые сообщения,
    # русские команды должны обрабатываться раньше
    from handlers.activity import router as activity_router
    from handlers.activity import register_activity_handlers

    dp.include_router(activity_router)
    register_activity_handlers(activity_router, db)

