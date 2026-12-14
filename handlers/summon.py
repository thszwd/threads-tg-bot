"""Обработчики вызова @all (Phase 6)

Вызывается из: main.py:setup_handlers() → handlers/__init__.py:setup_handlers()
Используется с: DatabaseMiddleware для инъекции AsyncSession
Читает/пишет: AllSummon, ReminderSettings, UserRole таблицы
"""

import asyncio
import html
import re
import uuid
from datetime import datetime, timedelta
from typing import Optional

from aiogram import Bot, Router, F
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    User,
)
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import RoleEnum
from handlers.admin import check_user_role

router = Router(name="summon")

# Дедлайн на ответ, часы
DEFAULT_HOURS = 24
MIN_HOURS = 1
MAX_HOURS = 168


def mention(user_id: int, username: Optional[str]) -> str:
    """HTML-упоминание: @username или ссылка на пользователя"""
    if username:
        return f"@{html.escape(username)}"
    return f'<a href="tg://user?id={user_id}">👤</a>'


# Telegram: жёсткий лимит — 4096 символов текста. Число mention-entities не
# документировано (эмпирически пачка до ~100 проходит). Упоминания кодируем через
# entities: у кого есть ник — type="mention"; у кого нет — text_mention (1 символ).
MAX_MENTIONS_PER_MSG = 100
MAX_TEXT_UNITS = 4000
BATCH_DELAY = 1.0
# Заглушки для юзеров без ника — разные смайлики, чтобы не было монотонных «• • •»
NO_NAME_EMOJI = ("🐱", "🐶", "🦊", "🐻", "🐼", "🐨", "🐯", "🦁", "🐸", "🐵", "🐰", "🐹")


def _u16(s: str) -> int:
    """Длина в UTF-16 code units — в них Telegram считает offset/length entity."""
    return len(s.encode("utf-16-le")) // 2


def _pack(head: str, pairs: list[tuple[int, Optional[str]]]) -> list[tuple[str, list[MessageEntity]]]:
    """Раскладывает упоминания в пачки (текст, entities). Обычно хватает одной."""
    batches: list[tuple[str, list[MessageEntity]]] = []
    text = head + "\n\n" if head else ""
    cur = _u16(text)
    ents: list[MessageEntity] = []
    for idx, (user_id, username) in enumerate(pairs):
        piece = f"@{username}" if username else NO_NAME_EMOJI[idx % len(NO_NAME_EMOJI)]
        sep = " " if ents else ""
        if ents and (
            cur + _u16(sep) + _u16(piece) > MAX_TEXT_UNITS
            or len(ents) >= MAX_MENTIONS_PER_MSG
        ):
            batches.append((text, ents))
            text, cur, ents, sep = "", 0, [], ""
        offset = cur + _u16(sep)
        text += sep + piece
        cur = offset + _u16(piece)
        if username:
            ents.append(MessageEntity(type="mention", offset=offset, length=_u16(piece)))
        else:
            ents.append(
                MessageEntity(
                    type="text_mention",
                    offset=offset,
                    length=_u16(piece),
                    user=User(id=user_id, is_bot=False, first_name=piece),
                )
            )
    if ents:
        batches.append((text, ents))
    return batches


async def _send_mentions(
    message: Message, head: str, pairs: list[tuple[int, Optional[str]]]
) -> tuple[int, list[int]]:
    """Упоминания через entities: с ником — одним сообщением, без ника — отдельным."""
    tagged = [(u, n) for u, n in pairs if n]
    untagged = [(u, n) for u, n in pairs if not n]

    batches: list[tuple[str, list[MessageEntity]]] = []
    if tagged:
        batches += _pack(head, tagged)
    if untagged:
        # если ников нет вовсе — заголовок уходит на сообщение безников
        batches += _pack("Без ника:" if tagged else head, untagged)

    failed = 0
    sent_ids: list[int] = []
    for i, (text, ents) in enumerate(batches):
        while True:
            try:
                sent = await message.reply(text, entities=ents, parse_mode=None)
                sent_ids.append(sent.message_id)
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Exception as e:
                print(f"Error sending mentions: {e}")
                failed += 1
                break
        if i + 1 < len(batches):
            await asyncio.sleep(BATCH_DELAY)
    return failed, sent_ids


# token -> (chat_id, [message_id, ...]) — сообщения упоминаний, которые можно удалить
# ponytail: в памяти, при рестарте кнопка «отчистить» теряется; при надобности — таблица
PENDING_CLEANUP: dict[str, tuple[int, list[int]]] = {}


async def _offer_cleanup(message: Message, sent_ids: list[int], what: str) -> None:
    """Пишет автору в ЛС кнопки «отчистить сообщения упоминаний»"""
    if not sent_ids or not message.from_user:
        return

    token = uuid.uuid4().hex[:16]
    if len(PENDING_CLEANUP) > 100:
        PENDING_CLEANUP.pop(next(iter(PENDING_CLEANUP)))
    PENDING_CLEANUP[token] = (message.chat.id, sent_ids)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🧹 Отчистить", callback_data=f"cleanup:del:{token}"
                ),
                InlineKeyboardButton(
                    text="Оставить", callback_data=f"cleanup:keep:{token}"
                ),
            ]
        ]
    )
    try:
        await message.bot.send_message(
            message.from_user.id,
            f"📣 «{what}» отправлен: {len(sent_ids)} сообщений с упоминаниями.\n"
            f"Отчистить их из чата?",
            reply_markup=keyboard,
        )
    except Exception as e:
        print(f"Error offering cleanup in DM: {e}")


async def handle_summon(
    message: Message,
    db: Database,
    session: AsyncSession,
) -> None:
    """Вызывает неактивных: @all [дней_неактивности] [часов_на_ответ]"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    # Проверяем права админа
    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    # Парсим аргументы: @all [дней] [часов], оба опциональны
    args = message.text.split()
    days = None
    hours = DEFAULT_HOURS
    if len(args) > 1 and args[1].isdigit():
        days = int(args[1])
    if len(args) > 2 and args[2].isdigit():
        hours = int(args[2])
    hours = max(MIN_HOURS, min(MAX_HOURS, hours))

    # Дефолтный порог неактивности — из настроек напоминаний чата
    settings = await db.get_or_create_reminder_settings(session, message.chat.id)
    if days is None:
        days = settings.inactivity_days

    # В чате уже есть активный вызов — новый отклоняем
    existing = await db.get_active_summon(session, message.chat.id)
    if existing:
        await message.reply(
            f"⏳ Уже висит вызов до {existing.deadline_at:%H:%M %d.%m}, потерпи"
        )
        return

    # Неактивные: дольше N дней без активности; автора не зовём — он же команду пишет
    inactive_users = [
        (user_id, username)
        for user_id, username in await db.get_inactive_users(session, message.chat.id, days)
        if user_id != message.from_user.id
    ]
    if not inactive_users:
        await message.reply("✅ Все живее всех живых, звать некого")
        return

    deadline_at = datetime.utcnow() + timedelta(hours=hours)

    author = message.from_user
    author_name = (
        f"@{author.username}" if author.username else (author.first_name or str(author.id))
    )

    failed, sent_ids = await _send_mentions(
        message,
        f"📣 {author_name} созвал парадную: вякни что угодно "
        f"до {deadline_at:%H:%M %d.%m}.\n"
        f"Дремлющие ({len(inactive_users)}):",
        inactive_users,
    )
    if failed:
        await message.reply(f"⚠️ Не доставлено пачек: {failed}")
    await _offer_cleanup(message, sent_ids, "Вызов @алл")

    # Вызов создаём после успешной отправки, чтобы не было пинга без записи
    await db.create_summon(
        session,
        chat_id=message.chat.id,
        author_id=author.id,
        inactivity_days=days,
        deadline_at=deadline_at,
        targets=[[user_id, username] for user_id, username in inactive_users],
    )
    await session.commit()


async def handle_summon_callback(
    callback: CallbackQuery,
    db: Database,
    session: AsyncSession,
    bot: Bot,
) -> None:
    """Кнопки решения по молчунам: summon:kick:{id} / summon:skip:{id}"""

    # summon:kick:123
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[1] not in ("kick", "skip"):
        await callback.answer("❌ Неизвестная команда")
        return
    action = parts[1]

    try:
        summon_id = int(parts[2])
    except ValueError:
        await callback.answer("❌ Некорректный вызов")
        return

    summon = await db.get_summon(session, summon_id)
    if not summon or not summon.active:
        await callback.answer("Уже решено")
        return

    # Решает автор вызова или админ чата
    may_decide = callback.from_user.id == summon.author_id
    if not may_decide:
        may_decide = await check_user_role(
            db, session, callback.from_user.id, summon.chat_id, RoleEnum.ADMIN
        )
    if not may_decide:
        await callback.answer("Решает автор вызова, братка", show_alert=True)
        return

    if action == "kick":
        # Кик = ban + unban: участник сможет вернуться по ссылке
        responded = set(summon.responded)
        kicked, failed = [], []
        for user_id, username in summon.targets:
            if user_id in responded:
                continue
            try:
                await bot.ban_chat_member(summon.chat_id, user_id)
                await bot.unban_chat_member(summon.chat_id, user_id)
                kicked.append(mention(user_id, username))
            except Exception as e:
                # Кикать админов Telegram не даст — помечаем «не удалось»
                print(f"Error kicking {user_id} in chat {summon.chat_id}: {e}")
                failed.append(mention(user_id, username))

        text = (
            f"⏰ Время вышло. Откликнулись {len(summon.responded)} из {len(summon.targets)}.\n"
            f"Выпроводили: {', '.join(kicked) if kicked else '—'}.\n"
            f"Не удалось выпроводить: {', '.join(failed) if failed else '—'}"
        )
        note = "Сделано"
    else:
        text = "✅ Пусть живут, никого не тронул"
        note = "Ага"

    # Итог — правкой сообщения с кнопками, группу не беспокоим
    if summon.offer_chat_id and summon.offer_message_id:
        try:
            await bot.edit_message_text(
                chat_id=summon.offer_chat_id,
                message_id=summon.offer_message_id,
                text=text,
            )
        except Exception as e:
            print(f"Error editing offer message: {e}")

    await db.deactivate_summon(session, summon)
    await session.commit()
    await callback.answer(note)


async def handle_rally(message: Message, db: Database, session: AsyncSession) -> None:
    """«сбор [текст]» — позвать всех участников чата для объявления"""

    if not message.from_user or not message.chat or message.chat.type != "supergroup":
        return

    has_access = await check_user_role(
        db, session, message.from_user.id, message.chat.id, RoleEnum.ADMIN
    )
    if not has_access:
        await message.reply("❌ Не дорос, братка")
        return

    # Все, кого бот знает в чате: писавшие + входившие. chat_members пуст,
    # пока бот не проживёт в чате достаточно, чтобы увидеть события входа.
    members = await db.get_chat_participants(session, message.chat.id, limit=10000)
    if not members:
        await message.reply("Голяк, никого не вижу")
        return

    # Текст объявления — всё после слова «сбор»
    parts = message.text.split(maxsplit=1)
    announcement = parts[1].strip() if len(parts) > 1 else None

    author = message.from_user
    author_name = (
        f"@{author.username}" if author.username else (author.first_name or str(author.id))
    )

    head = f"📣 {author_name} объявляет сбор"
    if announcement:
        head += f": {announcement}"

    failed, sent_ids = await _send_mentions(message, head, members)
    if failed:
        await message.reply(f"⚠️ Не доставлено пачек: {failed}")
    await _offer_cleanup(message, sent_ids, "Сбор")


async def handle_cleanup_callback(callback: CallbackQuery, bot: Bot) -> None:
    """Кнопки «отчистить/оставить» сообщения упоминаний в ЛС автору"""
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[1] not in ("del", "keep"):
        await callback.answer("❌ Неизвестная команда")
        return
    action, token = parts[1], parts[2]

    entry = PENDING_CLEANUP.pop(token, None)
    if entry is None:
        await callback.answer("Уже неактуально", show_alert=True)
        return
    chat_id, message_ids = entry

    if action == "keep":
        await callback.message.edit_text("👌 Оставил сообщения с упоминаниями")
        await callback.answer()
        return

    # Удаляем свои сообщения. Первый заход — обычный deleteMessage (для свежих
    # своих прав админа не нужно). Второй — только на транзиентных ошибках
    # (429/сеть); Bot API не даёт отдельного «удалить с правами админа».
    deleted, failed, reasons = 0, 0, []
    for message_id in message_ids:
        last_err = None
        for attempt in range(2):
            try:
                await bot.delete_message(chat_id, message_id)
                deleted += 1
                last_err = None
                break
            except TelegramRetryAfter as e:
                last_err = e
                await asyncio.sleep(e.retry_after + 1)
            except Exception as e:
                last_err = e
                break
        if last_err is not None:
            print(f"Error deleting mention message {message_id}: {last_err}")
            failed += 1
            reasons.append(str(last_err))

    note = ""
    if failed:
        joined = " ".join(reasons)
        if "too old" in joined or "message can't be deleted" in joined:
            note = "\n(старые сообщения — боту нужны права админа с «удалять сообщения»)"
        else:
            note = "\n" + reasons[0][:200]
    await callback.message.edit_text(
        f"🧹 Удалено сообщений: {deleted}"
        + (f", не удалось: {failed}" if failed else "")
        + note
    )
    await callback.answer("Готово")


def register_summon_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики вызова @all"""

    # «алл 7», «@алл», «@all» — все варианты триггера
    @router.message(F.text.regexp(r"^@?алл\b|^@all\b", flags=re.IGNORECASE))
    async def on_summon(message: Message, session: AsyncSession):
        try:
            await handle_summon(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in summon: {e}")

    # «сбор», «сбор текст объявления» — позвать всех
    @router.message(F.text.regexp(r"^сбор\b", flags=re.IGNORECASE))
    async def on_rally(message: Message, session: AsyncSession):
        try:
            await handle_rally(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in rally: {e}")

    @router.callback_query(F.data.startswith("summon:"))
    async def on_summon_callback(callback: CallbackQuery, session: AsyncSession, bot: Bot):
        try:
            await handle_summon_callback(callback, db, session, bot)
        except Exception as e:
            await callback.answer(f"❌ Ошибка: {e}", show_alert=True)
            print(f"Error in summon callback: {e}")

    @router.callback_query(F.data.startswith("cleanup:"))
    async def on_cleanup_callback(callback: CallbackQuery, bot: Bot):
        try:
            await handle_cleanup_callback(callback, bot)
        except Exception as e:
            await callback.answer(f"❌ Ошибка: {e}", show_alert=True)
            print(f"Error in cleanup callback: {e}")
