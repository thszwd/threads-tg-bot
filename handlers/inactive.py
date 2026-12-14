"""Обработчики для отправки упоминаний неактивным пользователям (Phase 4)

Вызывается из: main.py:setup_handlers() → handlers/__init__.py:setup_handlers()
Используется с: DatabaseMiddleware для инъекции AsyncSession
Читает/пишет: User, ReminderSettings, UserRole таблицы
"""

import html
import re

from aiogram import Router, types, F
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import RoleEnum

router = Router(name="inactive")


async def check_user_role(
    db: Database,
    session: AsyncSession,
    user_id: int,
    chat_id: int,
    required_role: RoleEnum,
) -> bool:
    """Проверяет, имеет ли пользователь требуемую роль"""
    user_role = await db.get_user_role(session, user_id, chat_id)

    if not user_role:
        return False

    # Иерархия: creator > admin > user
    role_hierarchy = {RoleEnum.CREATOR: 3, RoleEnum.ADMIN: 2, RoleEnum.USER: 1}
    return role_hierarchy.get(user_role, 0) >= role_hierarchy.get(required_role, 0)


async def handle_tag_inactive(
    message: Message,
    db: Database,
    session: AsyncSession,
) -> None:
    """Упоминает неактивных пользователей: неактивы [topic_id]"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    # Проверяем права админа
    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ У вас недостаточно прав")
        return

    # Получаем настройки напоминаний
    settings = await db.get_or_create_reminder_settings(session, message.chat.id)
    if not settings.enabled:
        await message.reply("❌ Система напоминаний отключена")
        return

    # Парсим topic_id если задан
    args = message.text.split()
    topic_id = None
    if len(args) > 1:
        try:
            topic_id = int(args[1])
        except ValueError:
            pass

    # Получаем неактивных пользователей
    inactive_users = await db.get_inactive_users(
        session, message.chat.id, settings.inactivity_days, topic_id
    )

    if not inactive_users:
        await message.reply("✅ Нет неактивных пользователей")
        return

    # Формируем упоминания
    mentions = []
    for user_id, username in inactive_users:
        if username:
            mentions.append(html.escape(f"@{username}"))
        else:
            # Если username недоступен, упоминание-ссылка по user_id
            mentions.append(f'<a href="tg://user?id={user_id}">👤</a>')

    # Разбиваем на части по 50 упоминаний (лимит Telegram)
    chunk_size = 50
    for i in range(0, len(mentions), chunk_size):
        chunk = mentions[i:i + chunk_size]
        text = " ".join(chunk)
        try:
            await message.reply(
                f"🔔 Неактивные пользователи:\n{text}",
            )
        except Exception as e:
            # Если ошибка при отправке, логируем
            print(f"Error sending inactive users mention: {e}")

    await message.reply(
        f"✅ Отправлено упоминаний: {len(inactive_users)}\n"
        f"Порог неактивности: {settings.inactivity_days} дней"
    )


def register_inactive_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики для неактивных пользователей"""

    @router.message(F.text.regexp(r"^неактивы\b", flags=re.IGNORECASE))
    async def on_tag_inactive(message: Message, session: AsyncSession):
        try:
            await handle_tag_inactive(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in tag_inactive: {e}")
