"""Обработчики сообщений и реакций (Phase 2)

Вызывается из: main.py:setup_handlers()
Используется с: DatabaseMiddleware для инъекции AsyncSession
Читает/пишет: ActivityLog, UserStats, User, Topic таблицы
"""

from aiogram import Router, types, F
from aiogram.types import Message, MessageReactionUpdated
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import ActivityTypeEnum

router = Router(name="activity")


async def handle_message(
    message: Message,
    db: Database,
    session: AsyncSession,
) -> None:
    """Логирует входящее сообщение"""

    if not message.from_user or message.from_user.is_bot:
        return

    chat_id = message.chat.id
    topic_id = message.message_thread_id or 0

    # Получаем или создаём пользователя
    await db.get_or_create_user(
        session,
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )

    # Получаем или создаём топик
    await db.get_or_create_topic(
        session,
        chat_id=chat_id,
        topic_id=topic_id,
        title=message.chat.title or "General",
    )

    # Логируем активность
    await db.log_activity(
        session,
        user_id=message.from_user.id,
        chat_id=chat_id,
        topic_id=topic_id,
        activity_type=ActivityTypeEnum.MESSAGE,
        message_id=message.message_id,
    )

    # Увеличиваем счётчик сообщений
    await db.increment_message_count(
        session,
        user_id=message.from_user.id,
        chat_id=chat_id,
        topic_id=topic_id,
    )

    await session.commit()


def register_activity_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики активности"""

    @router.message(
        # не перехватываем команды — их обрабатывают admin/inactive/commands роутеры
        F.content_type.in_(["text", "photo", "video", "document", "audio"])
        & ~F.text.startswith("/")
    )
    async def on_message(message: Message, session: AsyncSession):
        try:
            await handle_message(message, db, session)
        except Exception as e:
            print(f"Error logging message activity: {e}")

    # Сервис-сообщения: кто пришёл
    @router.message(F.new_chat_members)
    async def on_member_join(message: Message, session: AsyncSession):
        try:
            if not message.chat or message.chat.type not in ("group", "supergroup"):
                return
            for u in message.new_chat_members:
                if u.is_bot:
                    continue
                await db.get_or_create_user(
                    session,
                    user_id=u.id,
                    username=u.username,
                    first_name=u.first_name,
                    last_name=u.last_name,
                )
                await db.upsert_chat_member(session, message.chat.id, u.id)
            await session.commit()
        except Exception as e:
            print(f"Error tracking member join: {e}")

    # Сервис-сообщения: кто ушёл
    @router.message(F.left_chat_member)
    async def on_member_left(message: Message, session: AsyncSession):
        try:
            u = message.left_chat_member
            if not message.chat or u is None or u.is_bot:
                return
            await db.mark_member_left(session, message.chat.id, u.id)
            await session.commit()
        except Exception as e:
            print(f"Error tracking member left: {e}")

    # Смена реакции на сообщении (апдейты приходят только если бот — админ чата)
    @router.message_reaction()
    async def on_reaction(event: MessageReactionUpdated, session: AsyncSession):
        try:
            if event.user is None or event.user.is_bot:
                return

            # Юзер снял реакцию — считать нечего
            if not event.new_reaction:
                return

            chat_id = event.chat.id

            # Реакция не привязана к топику — пишем в общий раздел (topic_id=0)
            await db.get_or_create_user(
                session,
                user_id=event.user.id,
                username=event.user.username,
                first_name=event.user.first_name,
                last_name=event.user.last_name,
            )

            await db.log_activity(
                session,
                user_id=event.user.id,
                chat_id=chat_id,
                topic_id=0,
                activity_type=ActivityTypeEnum.REACTION,
                message_id=event.message_id,
            )

            await db.increment_reaction_count(session, event.user.id, chat_id, topic_id=0)
            await session.commit()
        except Exception as e:
            print(f"Error logging reaction: {e}")
