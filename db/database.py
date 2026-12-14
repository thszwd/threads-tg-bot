"""Слой доступа к БД с asyncpg и SQLAlchemy"""

from typing import AsyncGenerator, Optional, List
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncSession,
    async_sessionmaker,
)
from sqlalchemy.pool import NullPool
from sqlalchemy import select, func, and_, desc, asc, cast, Date, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from datetime import datetime, timedelta

from config import DATABASE_URL
from db.models import (
    CustomAward,
    Base,
    User,
    Topic,
    UserRole,
    ActivityLog,
    UserStats,
    ReminderSettings,
    RoleEnum,
    ActivityTypeEnum,
    Achievement,
    ChatMember,
    AchievementKindEnum,
    AllSummon,
)


class Database:
    """Менеджер БД с asyncpg"""

    def __init__(self):
        # asyncpg требует специальный URL формат
        db_url = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql+asyncpg://")

        self.engine = create_async_engine(
            db_url,
            echo=False,
            poolclass=NullPool,  # asyncpg управляет собственным пулом
            future=True,
        )
        self.async_session = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    async def init_db(self) -> None:
        """Инициализирует схему БД (для разработки)"""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def drop_db(self) -> None:
        """Удаляет все таблицы (для тестов)"""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)

    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """Возвращает сессию как context manager"""
        async with self.async_session() as session:
            yield session

    async def close(self) -> None:
        """Закрывает соединения с БД"""
        await self.engine.dispose()

    # === USER OPERATIONS ===

    async def get_or_create_user(
        self,
        session: AsyncSession,
        user_id: int,
        username: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        is_bot: bool = False,
    ) -> User:
        """Получает или создаёт пользователя (безопасно при параллельных апдейтах)"""
        user = await session.get(User, user_id)
        if user:
            return user

        # aiogram обрабатывает апдейты параллельно: два хендлера могут вставить
        # одного юзера разом → ON CONFLICT гасит гонку на users_pkey
        await session.execute(
            pg_insert(User)
            .values(
                id=user_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
                is_bot=is_bot,
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        return await session.get(User, user_id)

    async def get_user(self, session: AsyncSession, user_id: int) -> Optional[User]:
        """Получает пользователя по ID"""
        return await session.get(User, user_id)

    # === TOPIC OPERATIONS ===

    async def get_or_create_topic(
        self,
        session: AsyncSession,
        chat_id: int,
        topic_id: int,
        title: str,
    ) -> Topic:
        """Получает или создаёт тему (топик), безопасно при параллельных апдейтах"""
        topic = await self._get_topic(session, chat_id, topic_id)
        if topic:
            return topic

        # Гонка на уникальном (chat_id, topic_id): первый вставил — остальные no-op
        await session.execute(
            pg_insert(Topic)
            .values(chat_id=chat_id, topic_id=topic_id, title=title)
            .on_conflict_do_nothing(index_elements=["chat_id", "topic_id"])
        )
        return await self._get_topic(session, chat_id, topic_id)

    @staticmethod
    async def _get_topic(
        session: AsyncSession, chat_id: int, topic_id: int
    ) -> Optional[Topic]:
        """Топик по (chat_id, topic_id) или None"""
        stmt = select(Topic).where(
            and_(Topic.chat_id == chat_id, Topic.topic_id == topic_id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_topics_by_chat(
        self, session: AsyncSession, chat_id: int
    ) -> List[Topic]:
        """Получает все темы чата"""
        stmt = select(Topic).where(Topic.chat_id == chat_id)
        result = await session.execute(stmt)
        return result.scalars().all()

    # === ROLE OPERATIONS ===

    async def set_user_role(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        role: RoleEnum,
        assigned_by: Optional[int] = None,
    ) -> UserRole:
        """Устанавливает роль пользователю в чате"""
        stmt = select(UserRole).where(
            and_(UserRole.user_id == user_id, UserRole.chat_id == chat_id)
        )
        result = await session.execute(stmt)
        user_role = result.scalar_one_or_none()

        if user_role:
            user_role.role = role
            user_role.assigned_at = datetime.utcnow()
            user_role.assigned_by = assigned_by
        else:
            user_role = UserRole(
                user_id=user_id,
                chat_id=chat_id,
                role=role,
                assigned_by=assigned_by,
            )
            session.add(user_role)

        await session.flush()
        return user_role

    async def get_user_role(
        self, session: AsyncSession, user_id: int, chat_id: int
    ) -> Optional[RoleEnum]:
        """Получает роль пользователя в чате"""
        stmt = select(UserRole.role).where(
            and_(UserRole.user_id == user_id, UserRole.chat_id == chat_id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_inactive_users(
        self,
        session: AsyncSession,
        chat_id: int,
        inactivity_days: int,
        topic_id: Optional[int] = None,
    ) -> List[tuple]:
        """Получает неактивных пользователей (не было активности N дней)"""
        threshold = datetime.utcnow() - timedelta(days=inactivity_days)

        subquery = (
            select(UserStats.user_id)
            .where(UserStats.chat_id == chat_id)
            .where(
                (UserStats.last_activity_at < threshold)
                | (UserStats.last_activity_at.is_(None))
            )
        )

        if topic_id is not None:
            subquery = subquery.where(UserStats.topic_id == topic_id)

        stmt = select(User.id, User.username).where(User.id.in_(subquery))
        result = await session.execute(stmt)
        return result.all()

    # === ACTIVITY LOG OPERATIONS ===

    async def log_activity(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        topic_id: int,
        activity_type: ActivityTypeEnum,
        message_id: Optional[int] = None,
    ) -> ActivityLog:
        """Логирует активность пользователя"""
        log = ActivityLog(
            user_id=user_id,
            chat_id=chat_id,
            topic_id=topic_id,
            activity_type=activity_type,
            message_id=message_id,
        )
        session.add(log)
        await session.flush()
        return log

    async def get_activity_since(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        days: int,
    ) -> int:
        """Получает количество активностей за N дней"""
        since = datetime.utcnow() - timedelta(days=days)
        stmt = select(func.count(ActivityLog.id)).where(
            and_(
                ActivityLog.user_id == user_id,
                ActivityLog.chat_id == chat_id,
                ActivityLog.created_at >= since,
            )
        )
        result = await session.execute(stmt)
        return result.scalar() or 0

    # === STATS OPERATIONS ===

    async def get_or_create_stats(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        topic_id: int,
    ) -> UserStats:
        """Получает или создаёт запись статистики, безопасно при параллельных апдейтах"""
        stmt = select(UserStats).where(
            and_(
                UserStats.user_id == user_id,
                UserStats.chat_id == chat_id,
                UserStats.topic_id == topic_id,
            )
        )
        stats = (await session.execute(stmt)).scalar_one_or_none()
        if stats:
            return stats

        # Без ON CONFLICT два параллельных апдейта создавали две строки на
        # одного юзера, и scalar_one_or_none() потом падал на MultipleResultsFound
        await session.execute(
            pg_insert(UserStats)
            .values(user_id=user_id, chat_id=chat_id, topic_id=topic_id)
            .on_conflict_do_nothing(
                index_elements=["user_id", "chat_id", "topic_id"]
            )
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def increment_message_count(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        topic_id: int,
    ) -> None:
        """Увеличивает счётчик сообщений"""
        stats = await self.get_or_create_stats(session, user_id, chat_id, topic_id)
        stats.messages_total += 1
        stats.messages_day += 1
        stats.messages_week += 1
        stats.messages_month += 1
        stats.messages_year += 1
        stats.last_activity_at = datetime.utcnow()
        await session.flush()

    async def increment_reaction_count(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
        topic_id: int,
    ) -> None:
        """Увеличивает счётчик реакций"""
        stats = await self.get_or_create_stats(session, user_id, chat_id, topic_id)
        stats.reactions_total += 1
        stats.last_activity_at = datetime.utcnow()
        await session.flush()

    async def get_chat_stats(
        self,
        session: AsyncSession,
        chat_id: int,
        topic_id: Optional[int] = None,
    ) -> List[tuple]:
        """Получает статистику по чату/теме"""
        stmt = select(
            User.username,
            UserStats.messages_total,
            UserStats.reactions_total,
            UserStats.messages_day,
            UserStats.last_activity_at,
        ).select_from(UserStats).join(User, UserStats.user_id == User.id)

        stmt = stmt.where(UserStats.chat_id == chat_id)
        if topic_id:
            stmt = stmt.where(UserStats.topic_id == topic_id)

        stmt = stmt.order_by(desc(UserStats.messages_total))

        result = await session.execute(stmt)
        return result.all()

    # === REMINDER SETTINGS ===

    async def get_or_create_reminder_settings(
        self,
        session: AsyncSession,
        chat_id: int,
    ) -> ReminderSettings:
        """Получает или создаёт настройки напоминаний"""
        stmt = select(ReminderSettings).where(ReminderSettings.chat_id == chat_id)
        result = await session.execute(stmt)
        settings = result.scalar_one_or_none()

        if settings:
            return settings

        settings = ReminderSettings(chat_id=chat_id)
        session.add(settings)
        await session.flush()
        return settings

    async def update_reminder_settings(
        self,
        session: AsyncSession,
        chat_id: int,
        inactivity_days: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> ReminderSettings:
        """Обновляет настройки напоминаний"""
        settings = await self.get_or_create_reminder_settings(session, chat_id)

        if inactivity_days is not None:
            settings.inactivity_days = inactivity_days
        if enabled is not None:
            settings.enabled = enabled

        await session.flush()
        return settings

    # === ANALYTICS OPERATIONS ===

    async def get_top_users(
        self,
        session: AsyncSession,
        chat_id: int,
        period: str,
        limit: int = 10,
    ) -> List[tuple]:
        """Топ пользователей по сообщениям за период (day|yesterday|week|month|all)

        Возвращает строки (user_id, username, first_name, count).
        """
        if period == "yesterday":
            # У счётчиков UserStats нет «вчера» — считаем по логам за прошлые сутки
            today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            start = today - timedelta(days=1)
            count_expr = func.count(ActivityLog.id)
            stmt = (
                select(ActivityLog.user_id, User.username, User.first_name, count_expr)
                .select_from(ActivityLog)
                .join(User, ActivityLog.user_id == User.id)
                .where(
                    and_(
                        ActivityLog.chat_id == chat_id,
                        ActivityLog.activity_type == ActivityTypeEnum.MESSAGE,
                        ActivityLog.created_at >= start,
                        ActivityLog.created_at < today,
                    )
                )
                .group_by(ActivityLog.user_id, User.username, User.first_name)
                .order_by(desc(count_expr))
                .limit(limit)
            )
            result = await session.execute(stmt)
            return result.all()

        columns = {
            "day": UserStats.messages_day,
            "week": UserStats.messages_week,
            "month": UserStats.messages_month,
            "all": UserStats.messages_total,
        }
        column = columns[period]

        stmt = (
            select(UserStats.user_id, User.username, User.first_name, func.sum(column))
            .select_from(UserStats)
            .join(User, UserStats.user_id == User.id)
            .where(UserStats.chat_id == chat_id)
            .group_by(UserStats.user_id, User.username, User.first_name)
            .having(func.sum(column) > 0)
            .order_by(desc(func.sum(column)))
            .limit(limit)
        )
        result = await session.execute(stmt)
        return result.all()

    async def get_daily_activity(
        self,
        session: AsyncSession,
        chat_id: int,
        days: int = 30,
        user_id: Optional[int] = None,
    ) -> List[tuple]:
        """Активность по дням за последние N дней (включая нулевые)"""
        today = datetime.utcnow().date()
        start = today - timedelta(days=days - 1)
        since = datetime.combine(start, datetime.min.time())

        day_expr = cast(ActivityLog.created_at, Date)
        stmt = (
            select(day_expr, func.count(ActivityLog.id))
            .where(and_(ActivityLog.chat_id == chat_id, ActivityLog.created_at >= since))
            .group_by(day_expr)
            .order_by(day_expr)
        )
        if user_id is not None:
            stmt = stmt.where(ActivityLog.user_id == user_id)

        result = await session.execute(stmt)
        counts = dict(result.all())

        # Дополняем календарь нулевыми днями
        day, out = start, []
        while day <= today:
            out.append((day, counts.get(day, 0)))
            day += timedelta(days=1)
        return out

    async def get_hourly_activity(
        self,
        session: AsyncSession,
        chat_id: int,
        hours: int = 24,
        user_id: Optional[int] = None,
    ) -> List[tuple]:
        """Активность по часам за последние N часов (включая нулевые)"""
        now = datetime.utcnow().replace(minute=0, second=0, microsecond=0)
        since = now - timedelta(hours=hours - 1)

        hour_expr = func.date_trunc("hour", ActivityLog.created_at)
        stmt = (
            select(hour_expr, func.count(ActivityLog.id))
            .where(and_(ActivityLog.chat_id == chat_id, ActivityLog.created_at >= since))
            .group_by(hour_expr)
            .order_by(hour_expr)
        )
        if user_id is not None:
            stmt = stmt.where(ActivityLog.user_id == user_id)
        result = await session.execute(stmt)
        counts = dict(result.all())

        # Дополняем нулевыми часами
        hour, out = since, []
        while hour <= now:
            out.append((hour, counts.get(hour, 0)))
            hour += timedelta(hours=1)
        return out

    async def get_chat_totals(
        self,
        session: AsyncSession,
        chat_id: int,
    ) -> Optional[tuple]:
        """Сообщения чата по окнам: сутки/неделя/месяц/всё время"""
        stmt = select(
            func.sum(UserStats.messages_day),
            func.sum(UserStats.messages_week),
            func.sum(UserStats.messages_month),
            func.sum(UserStats.messages_total),
        ).where(UserStats.chat_id == chat_id)
        result = await session.execute(stmt)
        row = result.one_or_none()
        # Пустая агрегация даёт NULL — приравниваем к отсутствию данных
        if row is None or row[3] is None:
            return None
        return row

    async def get_monthly_joins(
        self,
        session: AsyncSession,
        chat_id: int,
        months: int = 12,
    ) -> List[tuple]:
        """Новые участники по месяцам за последние N месяцев (включая нулевые)"""
        today = datetime.utcnow().date()
        first = today.replace(day=1)
        for _ in range(months - 1):
            first = (first - timedelta(days=1)).replace(day=1)
        since = datetime.combine(first, datetime.min.time())

        month_expr = cast(func.date_trunc("month", ChatMember.joined_at), Date)
        stmt = (
            select(month_expr, func.count(ChatMember.id))
            .where(and_(ChatMember.chat_id == chat_id, ChatMember.joined_at >= since))
            .group_by(month_expr)
            .order_by(month_expr)
        )
        result = await session.execute(stmt)
        counts = dict(result.all())

        # Дополняем календарь нулевыми месяцами
        month, out = first, []
        while month <= today:
            out.append((month, counts.get(month, 0)))
            month = (month + timedelta(days=32)).replace(day=1)
        return out

    async def get_lurkers(
        self,
        session: AsyncSession,
        chat_id: int,
        days: int = 7,
    ) -> List[tuple]:
        """Участники без активности: вступили раньше N дней назад и нет записей в ActivityLog"""
        threshold = datetime.utcnow() - timedelta(days=days)

        no_activity = ChatMember.user_id.not_in(
            select(ActivityLog.user_id).where(ActivityLog.chat_id == chat_id)
        )
        stmt = (
            select(ChatMember.user_id, User.username, User.first_name, ChatMember.joined_at)
            .select_from(ChatMember)
            .join(User, ChatMember.user_id == User.id)
            .where(
                and_(
                    ChatMember.chat_id == chat_id,
                    ChatMember.left_at.is_(None),
                    ChatMember.joined_at < threshold,
                    no_activity,
                )
            )
            .order_by(asc(ChatMember.joined_at))
        )
        result = await session.execute(stmt)
        return result.all()

    async def get_user_totals(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
    ) -> Optional[tuple]:
        """Суммарная статистика пользователя по всем темам чата"""
        stmt = select(
            func.sum(UserStats.messages_total),
            func.sum(UserStats.reactions_total),
            func.sum(UserStats.messages_day),
            func.sum(UserStats.messages_week),
            func.sum(UserStats.messages_month),
            func.sum(UserStats.messages_year),
            func.max(UserStats.last_activity_at),
        ).where(and_(UserStats.user_id == user_id, UserStats.chat_id == chat_id))
        result = await session.execute(stmt)
        row = result.one_or_none()
        # Пустая агрегация даёт строку из NULL — приравниваем к отсутствию данных
        if row is None or row[0] is None:
            return None
        return row

    # === CHAT MEMBER OPERATIONS ===

    async def upsert_chat_member(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
    ) -> None:
        """Добавляет участника чата или возвращает покинувшего (left_at -> NULL)"""
        stmt = select(ChatMember).where(
            and_(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
        )
        result = await session.execute(stmt)
        member = result.scalar_one_or_none()

        if member:
            member.left_at = None
        else:
            session.add(ChatMember(chat_id=chat_id, user_id=user_id))
        await session.flush()

    async def mark_member_left(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
    ) -> None:
        """Отмечает участника покинувшим чат (left_at = utcnow)"""
        stmt = select(ChatMember).where(
            and_(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
        )
        result = await session.execute(stmt)
        member = result.scalar_one_or_none()

        if member:
            member.left_at = datetime.utcnow()
            await session.flush()

    async def get_members_by_join(
        self,
        session: AsyncSession,
        chat_id: int,
        order: str = "asc",
        limit: int = 10,
    ) -> List[tuple]:
        """Активные участники чата, отсортированные по дате входа"""
        order_col = ChatMember.joined_at.asc() if order == "asc" else ChatMember.joined_at.desc()
        stmt = (
            select(ChatMember.user_id, User.username, User.first_name, ChatMember.joined_at)
            .select_from(ChatMember)
            .join(User, ChatMember.user_id == User.id)
            .where(and_(ChatMember.chat_id == chat_id, ChatMember.left_at.is_(None)))
            .order_by(order_col)
            .limit(limit)
        )
        result = await session.execute(stmt)
        return result.all()

    async def get_chat_participants(
        self,
        session: AsyncSession,
        chat_id: int,
        limit: int = 10000,
    ) -> List[tuple]:
        """Все известные участники чата: кто писал + кого бот видел входящим.

        chat_members заполняется только событиями входа, которых бот не видел
        до своего добавления в чат, — поэтому объединяем с активностью из логов.
        """
        from sqlalchemy import union

        wrote = (
            select(ActivityLog.user_id.label("user_id"))
            .where(ActivityLog.chat_id == chat_id)
            .distinct()
        )
        joined = (
            select(ChatMember.user_id.label("user_id"))
            .where(
                and_(
                    ChatMember.chat_id == chat_id,
                    ChatMember.left_at.is_(None),
                )
            )
        )
        known = union(wrote, joined).subquery()
        stmt = (
            select(known.c.user_id, User.username)
            .select_from(known)
            .join(User, User.id == known.c.user_id)
            .where(User.is_bot.is_(False))
            .order_by(User.username.nulls_last())
            .limit(limit)
        )
        result = await session.execute(stmt)
        return result.all()

    async def award_top(
        self,
        session: AsyncSession,
        chat_id: int,
        kind: AchievementKindEnum,
        user_ids: List[int],
    ) -> List[tuple]:
        """Медали = текущий топ-3: выдаёт/улучшает, выпавших из топ-3 снимает"""
        result: List[tuple] = []
        for place, user_id in enumerate(user_ids[:3]):
            degree = place + 1
            stmt = select(Achievement).where(
                and_(
                    Achievement.user_id == user_id,
                    Achievement.chat_id == chat_id,
                    Achievement.kind == kind,
                )
            )
            query = await session.execute(stmt)
            achievement = query.scalar_one_or_none()

            if achievement is None:
                session.add(
                    Achievement(
                        user_id=user_id,
                        chat_id=chat_id,
                        kind=kind,
                        degree=degree,
                    )
                )
                result.append((user_id, degree, True))
            else:
                if degree < achievement.degree:
                    achievement.degree = degree
                    achievement.awarded_at = datetime.utcnow()
                result.append((user_id, achievement.degree, False))

        # кто выпал из нового топ-3 — теряет медальку этого вида
        stale = delete(Achievement).where(
            and_(
                Achievement.chat_id == chat_id,
                Achievement.kind == kind,
                Achievement.user_id.not_in(user_ids[:3]),
            )
        )
        await session.execute(stale)

        await session.flush()
        return result

    async def give_custom_award(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
        awarded_by: int,
        text: str,
    ) -> CustomAward:
        """Выдаёт ручную награду с текстом"""
        award = CustomAward(
            chat_id=chat_id, user_id=user_id, awarded_by=awarded_by, text=text
        )
        session.add(award)
        await session.flush()
        return award

    async def get_custom_awards(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
    ) -> List[CustomAward]:
        """Ручные награды пользователя в чате"""
        stmt = (
            select(CustomAward)
            .where(and_(CustomAward.user_id == user_id, CustomAward.chat_id == chat_id))
            .order_by(asc(CustomAward.awarded_at))
        )
        result = await session.execute(stmt)
        return result.scalars().all()

    async def remove_custom_awards(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
    ) -> int:
        """Снимает все ручные награды пользователя, возвращает сколько снял"""
        result = await session.execute(
            delete(CustomAward).where(
                and_(CustomAward.chat_id == chat_id, CustomAward.user_id == user_id)
            )
        )
        return result.rowcount

    async def remove_custom_award(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
        number: int,
    ) -> bool:
        """Снимает одну награду по номеру (1-based, в порядке выдачи)"""
        stmt = (
            select(CustomAward)
            .where(and_(CustomAward.chat_id == chat_id, CustomAward.user_id == user_id))
            .order_by(asc(CustomAward.awarded_at))
        )
        awards = (await session.execute(stmt)).scalars().all()
        if number < 1 or number > len(awards):
            return False
        await session.delete(awards[number - 1])
        return True

    async def get_user_by_username(self, session: AsyncSession, username: str) -> Optional[User]:
        """Пользователь по username (без @) — для команд вида «наградить @вася …»"""
        stmt = select(User).where(User.username == username)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_existing_message_ids(self, session: AsyncSession, chat_id: int) -> set[int]:
        """message_id уже записанных сообщений чата — для идемпотентного импорта"""
        stmt = select(ActivityLog.message_id).where(ActivityLog.chat_id == chat_id)
        return {mid for (mid,) in (await session.execute(stmt)).all() if mid}

    async def rebuild_chat_stats(self, session: AsyncSession, chat_id: int) -> int:
        """Пересобирает UserStats чата из ActivityLog (после импорта истории).

        Возвращает число строк статистики. Postgres-специфичный SQL.
        """
        from sqlalchemy import text

        await session.execute(
            text("DELETE FROM user_stats WHERE chat_id = :cid"), {"cid": chat_id}
        )
        result = await session.execute(
            text("""
                INSERT INTO user_stats
                    (user_id, chat_id, topic_id, messages_total, reactions_total,
                     messages_day, messages_week, messages_month, messages_year,
                     last_activity_at, updated_at)
                SELECT user_id, chat_id, topic_id,
                       count(*),
                       count(*) FILTER (WHERE activity_type::text = 'reaction'),
                       count(*) FILTER (WHERE created_at >= date_trunc('day', now())),
                       count(*) FILTER (WHERE created_at >= date_trunc('week', now())),
                       count(*) FILTER (WHERE created_at >= date_trunc('month', now())),
                       count(*) FILTER (WHERE created_at >= date_trunc('year', now())),
                       max(created_at), now()
                FROM activity_logs
                WHERE chat_id = :cid
                GROUP BY user_id, chat_id, topic_id
            """),
            {"cid": chat_id},
        )
        return result.rowcount

    async def get_user_achievements(
        self,
        session: AsyncSession,
        user_id: int,
        chat_id: int,
    ) -> List[Achievement]:
        """Все достижения пользователя в чате, по kind затем degree"""
        stmt = (
            select(Achievement)
            .where(and_(Achievement.user_id == user_id, Achievement.chat_id == chat_id))
            .order_by(asc(Achievement.kind), asc(Achievement.degree))
        )
        result = await session.execute(stmt)
        return result.scalars().all()

    # === ALL SUMMON OPERATIONS ===

    async def create_summon(
        self,
        session: AsyncSession,
        chat_id: int,
        author_id: int,
        inactivity_days: int,
        deadline_at: datetime,
        targets: list,
    ) -> AllSummon:
        """Создаёт активный вызов @all"""
        summon = AllSummon(
            chat_id=chat_id,
            author_id=author_id,
            inactivity_days=inactivity_days,
            deadline_at=deadline_at,
            targets=targets,
        )
        session.add(summon)
        await session.flush()
        return summon

    async def get_summon(self, session: AsyncSession, summon_id: int) -> Optional[AllSummon]:
        """Вызов @all по id"""
        return await session.get(AllSummon, summon_id)

    async def get_active_summon(
        self,
        session: AsyncSession,
        chat_id: int,
    ) -> Optional[AllSummon]:
        """Активный вызов @all в чате, если есть"""
        stmt = select(AllSummon).where(
            and_(AllSummon.chat_id == chat_id, AllSummon.active.is_(True))
        )
        result = await session.execute(stmt)
        return result.scalars().first()

    async def mark_summon_responded(
        self,
        session: AsyncSession,
        chat_id: int,
        user_id: int,
    ) -> None:
        """Отмечает user_id ответившим во всех активных вызовах @all чата"""
        stmt = select(AllSummon).where(
            and_(AllSummon.chat_id == chat_id, AllSummon.active.is_(True))
        )
        result = await session.execute(stmt)
        for summon in result.scalars().all():
            target_ids = [t[0] for t in summon.targets]
            if user_id in target_ids and user_id not in summon.responded:
                # JSON-колонка замечает только переприсваивание, append невидим
                summon.responded = summon.responded + [user_id]

    async def get_expired_summons(self, session: AsyncSession) -> List[AllSummon]:
        """Истёкшие активные вызовы @all (deadline_at <= utcnow)"""
        stmt = select(AllSummon).where(
            and_(AllSummon.active.is_(True), AllSummon.deadline_at <= datetime.utcnow())
        )
        result = await session.execute(stmt)
        return result.scalars().all()

    async def deactivate_summon(self, session: AsyncSession, summon: AllSummon) -> None:
        """Деактивирует вызов @all (итог подведён)"""
        summon.active = False
        await session.flush()
