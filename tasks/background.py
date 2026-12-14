"""Фоновые задачи для периодической агрегации статистики (Phase 5)

Запускается из: main.py:main()
Использует: Database для обновления UserStats
Читает/пишет: UserStats, ActivityLog, AllSummon таблицы
"""

import html
from datetime import datetime, timedelta
from typing import Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_

from db.database import Database
from db.models import UserStats, ActivityLog, ActivityTypeEnum, AllSummon


class BackgroundScheduler:
    """Менеджер фоновых задач"""

    def __init__(self, db: Database, bot: Bot):
        self.db = db
        self.bot = bot

    async def aggregate_daily_stats(self) -> None:
        """Агрегирует суточную статистику (вызывается ежедневно в полночь)"""
        async with self.db.async_session() as session:
            # Сбрасываем daily счётчики для всех пользователей
            stmt = select(UserStats)
            result = await session.execute(stmt)
            stats_list = result.scalars().all()

            for stats in stats_list:
                stats.messages_day = 0
                stats.reactions_day = 0

            await session.commit()

    async def aggregate_weekly_stats(self) -> None:
        """Агрегирует еженедельную статистику (вызывается еженедельно)"""
        async with self.db.async_session() as session:
            # Сбрасываем weekly счётчики для всех пользователей
            stmt = select(UserStats)
            result = await session.execute(stmt)
            stats_list = result.scalars().all()

            for stats in stats_list:
                stats.messages_week = 0

            await session.commit()

    async def aggregate_monthly_stats(self) -> None:
        """Агрегирует ежемесячную статистику (вызывается ежемесячно)"""
        async with self.db.async_session() as session:
            # Сбрасываем monthly счётчики для всех пользователей
            stmt = select(UserStats)
            result = await session.execute(stmt)
            stats_list = result.scalars().all()

            for stats in stats_list:
                stats.messages_month = 0

            await session.commit()

    async def cleanup_old_logs(self, days: int = 30) -> None:
        """Удаляет старые логи активности (старше N дней)

        Args:
            days: количество дней для хранения логов
        """
        async with self.db.async_session() as session:
            threshold = datetime.utcnow() - timedelta(days=days)

            stmt = select(ActivityLog).where(ActivityLog.created_at < threshold)
            result = await session.execute(stmt)
            old_logs = result.scalars().all()

            for log in old_logs:
                await session.delete(log)

            await session.commit()

    async def process_summons(self) -> None:
        """Обрабатывает истёкшие вызовы @all (раз в минуту):
        предложение «кикнуть молчунов?» в ЛС автору, автозакрытие зависших"""
        async with self.db.async_session() as session:
            try:
                expired = await self.db.get_expired_summons(session)
                now = datetime.utcnow()

                for summon in expired:
                    try:
                        # Предложение без решения (или неотправимое) висит сутки —
                        # закрываем, иначе вызов навсегда заблокирует новый @all
                        if now > summon.deadline_at + timedelta(hours=24):
                            await self._close_stale_offer(session, summon)
                        elif not summon.offer_sent:
                            await self._send_kick_offer(session, summon)
                    except Exception as e:
                        print(f"Error processing summon {summon.id}: {e}")
            except Exception as e:
                print(f"Error processing summons: {e}")

    async def _send_kick_offer(self, session: AsyncSession, summon: AllSummon) -> None:
        """Шлёт автору @all в ЛС предложение кикнуть молчунов (фолбэк — в чат)"""
        silent = [t for t in summon.targets if t[0] not in summon.responded]
        silent_names = ", ".join(self._mention(u, n) for u, n in silent) or "—"
        text = (
            f"⏰ Время вышло, братка. Промолчали: {silent_names}.\n"
            f"Откликнулись {len(summon.responded)} из {len(summon.targets)}. Выпроводить лежебок?"
        )
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🚫 Выпроводить лежебок",
                callback_data=f"summon:kick:{summon.id}",
            ),
            InlineKeyboardButton(
                text="✅ Пусть живут",
                callback_data=f"summon:skip:{summon.id}",
            ),
        ]])

        offer_chat_id = summon.author_id
        try:
            message = await self.bot.send_message(
                summon.author_id, text, reply_markup=keyboard
            )
        except Exception as e:
            # Бот пишет в ЛС только тем, кто жал боту /start — фолбэк в чат
            print(f"Error sending summon offer to DM {summon.author_id}: {e}")
            text += "\n(в ЛС не достучаться — автор бота не запускал)"
            message = await self.bot.send_message(
                summon.chat_id, text, reply_markup=keyboard
            )
            offer_chat_id = summon.chat_id

        summon.offer_sent = True
        if message is not None:
            summon.offer_chat_id = offer_chat_id
            summon.offer_message_id = message.message_id
        await session.commit()

    async def _close_stale_offer(self, session: AsyncSession, summon: AllSummon) -> None:
        """Автозакрытие: предложение висит сутки без решения — деактивируем без кика"""
        if summon.offer_chat_id and summon.offer_message_id:
            try:
                await self.bot.edit_message_text(
                    chat_id=summon.offer_chat_id,
                    message_id=summon.offer_message_id,
                    text="⌛ Время вышло, никого не тронул",
                )
            except Exception as e:
                print(f"Error editing stale offer message: {e}")
        await self.db.deactivate_summon(session, summon)
        await session.commit()

    @staticmethod
    def _mention(user_id: int, username: Optional[str]) -> str:
        """HTML-упоминание: @username или ссылка на пользователя"""
        if username:
            return f"@{html.escape(username)}"
        return f'<a href="tg://user?id={user_id}">👤</a>'
