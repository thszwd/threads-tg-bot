"""Обработчики администраторских команд (Phase 3)

Вызывается из: main.py:setup_handlers() → handlers/__init__.py:setup_handlers()
Используется с: DatabaseMiddleware для инъекции AsyncSession
Читает/пишет: UserRole, ReminderSettings, UserStats, User таблицы
"""

import html
import re

from aiogram import Router, types, F
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import RoleEnum

router = Router(name="admin")

# Русские названия ролей → RoleEnum
ROLE_MAP = {
    "создатель": RoleEnum.CREATOR,
    "админ": RoleEnum.ADMIN,
    "юзер": RoleEnum.USER,
}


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


async def handle_set_role(
    message: Message,
    db: Database,
    session: AsyncSession,
) -> None:
    """Устанавливает роль пользователю: роль {user_id} {создатель|админ|юзер}"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    # Проверяем права админа
    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ У вас недостаточно прав")
        return

    args = message.text.split()
    if len(args) < 3:
        await message.reply("Использование: роль {id} {создатель|админ|юзер}")
        return

    # args[0] — сама команда «роль»
    raw_id, role_name = args[1], args[2].lower()

    role = ROLE_MAP.get(role_name)
    if role is None:
        await message.reply("❌ Неизвестная роль. Используйте: создатель, админ, юзер")
        return

    try:
        target_user_id = int(raw_id)
    except ValueError:
        await message.reply("❌ Некорректный ID пользователя (укажите числовой id)")
        return

    # Устанавливаем роль
    await db.set_user_role(
        session,
        user_id=target_user_id,
        chat_id=message.chat.id,
        role=role,
        assigned_by=message.from_user.id,
    )
    await session.commit()

    await message.reply(f"✅ Роль {role_name} установлена пользователю {target_user_id}")


async def handle_settings(
    message: Message,
    db: Database,
    session: AsyncSession,
) -> None:
    """Просмотр и изменение настроек: настройки [дней] [вкл|выкл]"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    # Проверяем права админа
    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ У вас недостаточно прав")
        return

    args = message.text.split()

    if len(args) == 1:
        # Показываем текущие настройки
        settings = await db.get_or_create_reminder_settings(session, message.chat.id)
        status = "✅ Включено" if settings.enabled else "❌ Отключено"

        await message.reply(
            f"⚙️ <b>Настройки напоминаний</b>\n"
            f"Статус: {status}\n"
            f"Порог неактивности: {settings.inactivity_days} дней",
        )
        return

    # Обновляем настройки
    inactivity_days = None
    enabled = None

    if len(args) > 1:
        try:
            inactivity_days = int(args[1])
        except ValueError:
            pass

    if len(args) > 2:
        if args[2].lower() == "вкл":
            enabled = True
        elif args[2].lower() == "выкл":
            enabled = False

    settings = await db.update_reminder_settings(
        session, message.chat.id, inactivity_days, enabled
    )
    await session.commit()

    status = "✅ Включено" if settings.enabled else "❌ Отключено"
    await message.reply(
        f"✅ Настройки обновлены\n"
        f"Статус: {status}\n"
        f"Порог неактивности: {settings.inactivity_days} дней"
    )


async def _resolve_target(
    message: Message,
    db: Database,
    session: AsyncSession,
    token: str | None = None,
) -> tuple[int, str | None] | None:
    """Кому выдать/снять награду: ответом на сообщение, @юзернеймом или числовым id"""
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot:
        return reply.from_user.id, reply.from_user.username

    if token is None:
        return None
    if token.isdigit():
        return int(token), None
    if token.startswith("@"):
        user = await db.get_user_by_username(session, token.lstrip("@"))
        if user is not None:
            return user.id, user.username
    return None


_AWARD_USAGE = (
    "Использование: наградить {id|@юзер|ответ на сообщение} {текст до 200 символов}\n"
    "(@юзер должен хоть раз появиться у бота). Награды видны в «моя стата» юзера"
)


async def handle_award(message: Message, db: Database, session: AsyncSession) -> None:
    """«наградить {id|@юзер|ответ} {текст}» — ручная награда с контекстом"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    # Ответом на сообщение цель — автор ответа, остальное текст
    if message.reply_to_message:
        target = await _resolve_target(message, db, session)
        parts = message.text.split(maxsplit=1)
        text = parts[1].strip() if len(parts) > 1 else ""
    else:
        parts = message.text.split(maxsplit=2)
        if len(parts) < 3:
            await message.reply(_AWARD_USAGE)
            return
        target = await _resolve_target(message, db, session, parts[1])
        text = parts[2].strip()

    if target is None:
        await message.reply(_AWARD_USAGE)
        return
    if not text or len(text) > 200:
        await message.reply(_AWARD_USAGE)
        return

    target_id, username = target
    await db.get_or_create_user(session, target_id, username)
    await db.give_custom_award(
        session,
        chat_id=message.chat.id,
        user_id=target_id,
        awarded_by=message.from_user.id,
        text=text,
    )
    await session.commit()

    await message.reply(f"🏅 Награда выдана: {html.escape(text)}")


async def handle_remove_award(message: Message, db: Database, session: AsyncSession) -> None:
    """«снять награду {id|@юзер|ответ} {номер}» — убрать одну награду по номеру"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    if message.reply_to_message:
        target = await _resolve_target(message, db, session)
        parts = message.text.split()  # «снять награду {номер}»
        number = parts[2] if len(parts) > 2 else ""
    else:
        parts = message.text.split()  # «снять награду {цель} {номер}»
        if len(parts) < 4:
            await message.reply("Использование: снять награду {id|@юзер|ответ} {номер}")
            return
        target = await _resolve_target(message, db, session, parts[2])
        number = parts[3]

    if target is None or not number.isdigit():
        await message.reply(
            "Использование: снять награду {id|@юзер|ответ} {номер}\n"
            "Номера — в «моя стата» юзера"
        )
        return

    ok = await db.remove_custom_award(
        session, message.chat.id, target[0], int(number)
    )
    await session.commit()

    if not ok:
        await message.reply(f"Нет награды №{number} — смотри «моя стата» юзера")
        return
    await message.reply(f"✅ Снял награду №{number}")


async def handle_remove_awards(message: Message, db: Database, session: AsyncSession) -> None:
    """«снять награды {id|@юзер|ответ}» — убрать все ручные награды юзера"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    if message.reply_to_message:
        target = await _resolve_target(message, db, session)
    else:
        parts = message.text.split()
        if len(parts) < 2:
            await message.reply("Использование: снять награды {id|@юзер|ответ}")
            return
        target = await _resolve_target(message, db, session, parts[-1])

    if target is None:
        await message.reply("Использование: снять награды {id|@юзер|ответ}")
        return

    removed = await db.remove_custom_awards(session, message.chat.id, target[0])
    await session.commit()

    word = "наград" if removed % 10 == 0 or 5 <= removed % 10 <= 9 or 11 <= removed % 100 <= 14 else (
        "награда" if removed % 10 == 1 else "награды"
    )
    await message.reply(f"✅ Снял {removed} {word}")


def register_admin_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики администраторских команд"""

    @router.message(F.text.regexp(r"^роль\b", flags=re.IGNORECASE))
    async def on_set_role(message: Message, session: AsyncSession):
        try:
            await handle_set_role(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in set_role: {e}")

    @router.message(F.text.regexp(r"^настройки\b", flags=re.IGNORECASE))
    async def on_settings(message: Message, session: AsyncSession):
        try:
            await handle_settings(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in settings: {e}")

    @router.message(F.text.regexp(r"^наградить\b", flags=re.IGNORECASE))
    async def on_award(message: Message, session: AsyncSession):
        try:
            await handle_award(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in award: {e}")

    @router.message(F.text.regexp(r"^снять награду\b", flags=re.IGNORECASE))
    async def on_remove_award(message: Message, session: AsyncSession):
        try:
            await handle_remove_award(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in remove_award: {e}")

    @router.message(F.text.regexp(r"^снять награды\b", flags=re.IGNORECASE))
    async def on_remove_awards(message: Message, session: AsyncSession):
        try:
            await handle_remove_awards(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in remove_awards: {e}")
