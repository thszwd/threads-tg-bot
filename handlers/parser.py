"""Импорт истории чата из экспорта Telegram (команда «парсер»)

Вызывается из: handlers/__init__.py:setup_handlers()
Читает: JSON-файл экспорта (Telegram Desktop → Export chat history)
Пишет: activity_logs (с реальными датами), users, user_stats (пересборка)
"""

import html
import json
import re
from datetime import datetime

from aiogram import Bot, Router, F
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import ActivityLog, ActivityTypeEnum, RoleEnum
from handlers.admin import check_user_role

router = Router(name="parser")

HOW_TO = (
    "📦 Как восстановить историю:\n\n"
    "1. Telegram Desktop → чат → меню → Export chat history\n"
    "2. Формат: Machine-readable JSON, без фото и видео\n"
    "   (файл должен быть меньше 20 МБ — иначе разбей на периоды)\n"
    "3. Скинь файл сюда с подписью «парсер»\n\n"
    "Бот сам читать прошлое не может — Telegram его ботам не отдаёт, "
    "поэтому только через экспорт."
)


def _parse_export(data: dict) -> list[tuple[int, str, datetime, int, int]]:
    """Достаёт (user_id, имя, дата, message_id, thread_id) из сообщений экспорта"""
    rows: list[tuple[int, str, datetime, int, int]] = []
    for msg in data.get("messages", []):
        if msg.get("type") != "message":
            continue
        from_id = msg.get("from_id") or ""
        match = re.fullmatch(r"user(\d+)", from_id)
        if not match:
            continue  # сервисные, каналы, анонимные админы
        try:
            date = datetime.fromisoformat(msg["date"])
        except (KeyError, ValueError):
            continue
        # thread_id — топик сообщения (в новых экспортах); без него — общий поток
        thread_id = int(msg.get("thread_id") or 0)
        rows.append((
            int(match.group(1)),
            (msg.get("from") or "").strip()[:255],
            date,
            int(msg.get("id", 0)),
            thread_id,
        ))
    return rows


def _topic_titles(data: dict) -> dict[int, str]:
    """Заголовки топиков из сервис-сообщений создания топика (если есть)"""
    titles: dict[int, str] = {}
    for msg in data.get("messages", []):
        if msg.get("type") == "service" and msg.get("action") == "create_topic":
            thread_id = int(msg.get("thread_id") or msg.get("id") or 0)
            title = (msg.get("title") or "").strip()
            if thread_id and title:
                titles[thread_id] = title[:255]
    return titles


async def handle_parser_file(
    message: Message, db: Database, session: AsyncSession, bot: Bot
) -> None:
    """Файл экспорта с подписью «парсер» — восстановление истории чата"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    document = message.document
    if document is None or not (document.file_name or "").lower().endswith(".json"):
        await message.reply("Жду JSON-файл экспорта (Machine-readable JSON из Telegram Desktop)")
        return

    # Боты качают файлы до 20 МБ — лимит Telegram
    try:
        file = await bot.get_file(document.file_id)
        buf = await bot.download_file(file.file_path)
        data = json.loads(buf.read().decode("utf-8"))
    except Exception as e:
        await message.reply(f"❌ Файл не прочитался: {html.escape(str(e))}\n(файлы больше 20 МБ боты качать не умеют)")
        return

    # Экспорт должен быть из этого же чата
    export_chat_id = data.get("id")
    if isinstance(export_chat_id, int) and export_chat_id != message.chat.id:
        await message.reply(
            f"❌ Это экспорт другого чата ({export_chat_id}), а мы в {message.chat.id}"
        )
        return

    rows = _parse_export(data)
    if not rows:
        await message.reply("В экспорте не нашёл сообщений от юзеров — точно тот файл?")
        return

    # Идемпотентность: пропускаем сообщения, которые уже импортировали
    # (message_id уникален в чате) — так можно лить историю кусками и повторно
    existing = await db.get_existing_message_ids(session, message.chat.id)
    rows = [r for r in rows if not r[3] or r[3] not in existing]
    if not rows:
        await message.reply("Всё это уже в базе — дублей не нашёл, ничего нового не добавил")
        return
    skipped = len(_parse_export(data)) - len(rows)

    # Юзеры + логи с реальными датами и топиками
    names: dict[int, str] = {}
    for user_id, name, _, _, _ in rows:
        if name:
            names[user_id] = name
    for user_id, name in names.items():
        await db.get_or_create_user(session, user_id, None, first_name=name or None)

    # Топики: thread_id сообщения + заголовок из сервис-сообщений (или «Топик N»)
    titles = _topic_titles(data)
    threads = {r[4] for r in rows if r[4]}
    for thread_id in sorted(threads):
        await db.get_or_create_topic(
            session, message.chat.id, thread_id, titles.get(thread_id, f"Топик {thread_id}")
        )

    session.add_all(
        ActivityLog(
            user_id=user_id,
            chat_id=message.chat.id,
            topic_id=thread_id,
            activity_type=ActivityTypeEnum.MESSAGE,
            message_id=message_id,
            created_at=date,
        )
        for user_id, _, date, message_id, thread_id in rows
    )
    await session.flush()

    stats_rows = await db.rebuild_chat_stats(session, message.chat.id)
    await session.commit()

    dates = [date for _, _, date, _, _ in rows]
    note = f" (пропущено дублей: {skipped})" if skipped else ""
    topics_note = f"\nТопиков: {len(threads) or '—'}" if threads else ""
    await message.reply(
        f"✅ История восстановлена: {len(rows)} сообщений от {len(names)} юзеров{note}\n"
        f"Период: {min(dates):%d.%m.%Y} — {max(dates):%d.%m.%Y}\n"
        f"Строк статистики пересобрано: {stats_rows}{topics_note}"
    )


async def handle_parser_info(message: Message, db: Database, session: AsyncSession) -> None:
    """«парсер» без файла — инструкция"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    await message.reply(HOW_TO)


def register_parser_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики парсера"""

    # Файл экспорта с подписью «парсер»
    @router.message(F.document, F.caption.regexp(r"^парсер\b", flags=re.IGNORECASE))
    async def on_parser_file(message: Message, session: AsyncSession, bot: Bot):
        try:
            await handle_parser_file(message, db, session, bot)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in parser: {e}")

    # Просто «парсер» — инструкция
    @router.message(F.text.regexp(r"^парсер\b", flags=re.IGNORECASE))
    async def on_parser_info(message: Message, session: AsyncSession):
        try:
            await handle_parser_info(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in parser info: {e}")
