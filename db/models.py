"""SQLAlchemy ORM модели для базы данных threads-tg-bot"""

from datetime import datetime
from enum import Enum
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Integer,
    String,
    DateTime,
    Boolean,
    ForeignKey,
    Index,
    JSON,
    UniqueConstraint,
    Enum as SQLEnum,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Базовый класс для всех моделей"""
    pass


class RoleEnum(str, Enum):
    """Роли пользователей в чате"""
    CREATOR = "creator"
    ADMIN = "admin"
    USER = "user"


class ActivityTypeEnum(str, Enum):
    """Типы активности"""
    MESSAGE = "message"
    REACTION = "reaction"


class User(Base):
    """Таблица пользователей Telegram"""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_bot: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Отношения
    roles: Mapped[list["UserRole"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    activity_logs: Mapped[list["ActivityLog"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    stats: Mapped[list["UserStats"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    __table_args__ = (
        Index("idx_user_username", "username"),
        Index("idx_user_created_at", "created_at"),
    )


class Topic(Base):
    """Таблица тем (топиков) в чатах"""
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # topic_id в activity_logs/user_stats — Telegram thread id, а не FK на topics.id:
    # связи между таблицами не строятся, запросы идут по колонкам напрямую
    __table_args__ = (
        UniqueConstraint("chat_id", "topic_id", name="uq_topic_chat_topic"),
        Index("idx_topic_chat_id", "chat_id"),
        Index("idx_topic_chat_topic", "chat_id", "topic_id"),
    )


class UserRole(Base):
    """Таблица ролей пользователей в чатах"""
    __tablename__ = "user_roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[RoleEnum] = mapped_column(SQLEnum(RoleEnum), default=RoleEnum.USER, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    assigned_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Отношение к пользователю
    user: Mapped["User"] = relationship(back_populates="roles")

    __table_args__ = (
        Index("idx_user_role_composite", "user_id", "chat_id"),
        Index("idx_user_role_chat_id", "chat_id"),
    )


class ActivityLog(Base):
    """Лог активности пользователей (сообщения и реакции)"""
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int] = mapped_column(Integer, nullable=False)
    activity_type: Mapped[ActivityTypeEnum] = mapped_column(SQLEnum(ActivityTypeEnum), nullable=False)
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Отношения
    user: Mapped["User"] = relationship(back_populates="activity_logs")

    __table_args__ = (
        Index("idx_activity_user_chat", "user_id", "chat_id"),
        Index("idx_activity_chat_topic", "chat_id", "topic_id"),
        Index("idx_activity_created_at", "created_at"),
        Index("idx_activity_user_chat_date", "user_id", "chat_id", "created_at"),
    )


class UserStats(Base):
    """Статистика активности пользователей по темам и временным окнам"""
    __tablename__ = "user_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Общие счётчики
    messages_total: Mapped[int] = mapped_column(Integer, default=0)
    reactions_total: Mapped[int] = mapped_column(Integer, default=0)

    # Временные окна
    messages_day: Mapped[int] = mapped_column(Integer, default=0)
    messages_week: Mapped[int] = mapped_column(Integer, default=0)
    messages_month: Mapped[int] = mapped_column(Integer, default=0)
    messages_year: Mapped[int] = mapped_column(Integer, default=0)

    # Последняя активность
    last_activity_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Отношения
    user: Mapped["User"] = relationship(back_populates="stats")

    __table_args__ = (
        UniqueConstraint(
            "user_id", "chat_id", "topic_id", name="uq_stats_user_chat_topic"
        ),
        Index("idx_stats_user_chat_topic", "user_id", "chat_id", "topic_id"),
        Index("idx_stats_chat_topic", "chat_id", "topic_id"),
        Index("idx_stats_last_activity", "last_activity_at"),
    )


class ReminderSettings(Base):
    """Настройки напоминаний для чатов"""
    __tablename__ = "reminder_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    inactivity_days: Mapped[int] = mapped_column(Integer, default=7)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    __table_args__ = (
        Index("idx_reminder_chat_id", "chat_id"),
    )


class AchievementKindEnum(str, Enum):
    """Виды достижений (медалей)"""
    TOP_WEEK = "top_week"
    TOP_MONTH = "top_month"


class Achievement(Base):
    """Медали за призовые места в топах"""
    __tablename__ = "achievements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[AchievementKindEnum] = mapped_column(SQLEnum(AchievementKindEnum), nullable=False)
    degree: Mapped[int] = mapped_column(Integer, nullable=False)  # 1=🥇, 2=🥈, 3=🥉
    awarded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "chat_id", "kind", name="uq_achievement_user_chat_kind"),
        Index("idx_achievement_chat", "chat_id"),
    )


class CustomAward(Base):
    """Ручные награды с текстом (выдаются админами)"""
    __tablename__ = "custom_awards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    awarded_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    text: Mapped[str] = mapped_column(String(255), nullable=False)
    awarded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_award_chat", "chat_id"),
    )


class ChatMember(Base):
    """Участники чатов (по событиям входа/выхода)"""
    __tablename__ = "chat_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    left_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("chat_id", "user_id", name="uq_member_chat_user"),
        Index("idx_member_chat", "chat_id"),
    )


class AllSummon(Base):
    """Активные вызовы @all: кого позвали, кто ответил"""
    __tablename__ = "all_summons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    author_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    inactivity_days: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Предложение «кикнуть молчунов?» после дедлайна (в ЛС автору, при фолбэке — в чат)
    offer_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    offer_chat_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    offer_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # [[user_id, username], ...] и [user_id, ...] — JSON, переписывается целиком
    # ponytail: JSON вместо двух таблиц, при нагрузке перейти на таблицу
    targets: Mapped[list] = mapped_column(JSON, default=list)
    responded: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("idx_summon_chat_active", "chat_id", "active"),)
