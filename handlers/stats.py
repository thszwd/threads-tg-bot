"""Обработчики русских команд статистики (без слэша)

Вызывается из: handlers/__init__.py:setup_handlers()
Используется с: DatabaseMiddleware для инъекции AsyncSession
Читает/пишет: ActivityLog, UserStats, Achievement таблицы (через Database)
"""

import html
import re
from datetime import datetime, timedelta, timezone

from aiogram import Router, F
from aiogram.types import BufferedInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import Database
from db.models import AchievementKindEnum
from utils.charts import daily_activity_png, hourly_activity_png, monthly_activity_png

router = Router(name="stats")

# Команды — скомпилированные паттерны (regexp() не принимает flags аргументом)
RE_MY_STATS = re.compile(r"^моя\s+стата\b", re.IGNORECASE)
RE_TOP = re.compile(r"^топ\b", re.IGNORECASE)
RE_CHAT_STATS = re.compile(r"^чат\s+стата\b", re.IGNORECASE)
RE_HOURLY = re.compile(r"^стата\s+по\s+часам\b", re.IGNORECASE)
RE_POPULATION = re.compile(r"^население\b", re.IGNORECASE)
RE_LURKERS = re.compile(r"^молчуны\b", re.IGNORECASE)
RE_OLDS = re.compile(r"^олды\b", re.IGNORECASE)
RE_NEWCOMERS = re.compile(r"^новичк", re.IGNORECASE)

# Синонимы периодов для «топ»
PERIOD_ALIASES = {
    "день": "day",
    "сегодня": "day",
    "сутки": "day",
    "вчера": "yesterday",
    "неделя": "week",
    "месяц": "month",
    "всё": "all",
    "все": "all",
    "вся": "all",
}

MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
KIND_TITLES = {
    AchievementKindEnum.TOP_WEEK: "топ недели",
    AchievementKindEnum.TOP_MONTH: "топ месяца",
}


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    """Русская плюрализация: _plural(1, ('сообщение', 'сообщения', 'сообщений'))"""
    n = abs(n)
    if 10 <= n % 100 <= 20:
        return forms[2]
    if n % 10 == 1:
        return forms[0]
    if 2 <= n % 10 <= 4:
        return forms[1]
    return forms[2]


def _display_name(
    user_id: int, username: str | None, first_name: str | None = None
) -> str:
    """HTML-ссылка на профиль: в тексте имя (не пингует), в href — ник или user-id"""
    text = first_name or f"id{user_id}"
    href = f"https://t.me/{username}" if username else f"tg://user?id={user_id}"
    return f'<a href="{href}">{html.escape(text)}</a>'


def _period_label(period: str) -> str:
    """Период для заголовка с датами: «день (14.12.2026)», «неделю (08.12.2026 – 14.12.2026)».

    Даты в UTC — в тех же сутках, что созданы записи ActivityLog.
    """
    today = datetime.utcnow().date()
    if period == "day":
        return f"день ({today:%d.%m.%Y})"
    if period == "yesterday":
        return f"вчера ({(today - timedelta(days=1)):%d.%m.%Y})"
    if period == "week":
        start = today - timedelta(days=today.weekday())
        return f"неделю ({start:%d.%m.%Y} – {today:%d.%m.%Y})"
    if period == "month":
        return f"месяц ({today.replace(day=1):%d.%m.%Y} – {today:%d.%m.%Y})"
    return "всё время"


def _days_ago(dt: datetime) -> int:
    """Полных дней с момента dt (наивный UTC или aware)"""
    now = datetime.now(timezone.utc) if dt.tzinfo else datetime.utcnow()
    return max(0, (now - dt).days)


def _parse_int_arg(tokens: list[str], start: int, default: int) -> int:
    """Первый числовой аргумент начиная с позиции start"""
    for token in tokens[start:]:
        if token.isdigit():
            return int(token)
    return default


async def handle_my_stats(message: Message, db: Database, session: AsyncSession) -> None:
    """«моя стата» — личная сводка + график активности за 30 дней"""

    if not message.from_user or not message.chat:
        return

    user_id, chat_id = message.from_user.id, message.chat.id

    totals = await db.get_user_totals(session, user_id, chat_id)
    if totals is None:
        await message.reply("Голяк — данных нет")
        return

    (m_total, r_total, m_day, m_week, m_month, m_year, last_at) = totals

    achievements = await db.get_user_achievements(session, user_id, chat_id)
    medals = [
        f"{MEDALS[a.degree]} {KIND_TITLES.get(a.kind, a.kind.value)}"
        for a in achievements
        if a.degree in MEDALS
    ]

    lines = [
        "<b>🧾 Твоё досье, братка</b>",
        "",
        f"Натрепал: {m_total} (день {m_day} · неделя {m_week} · месяц {m_month} · год {m_year})",
        f"Собрал реакций: {r_total}",
    ]
    if last_at:
        lines.append(f"Последний раз светился: {last_at:%d.%m %H:%M}")
    if medals:
        lines.append("Медальки: " + ", ".join(medals))
    awards = await db.get_custom_awards(session, user_id, chat_id)
    if awards:
        lines.append("🏅 Награды:")
        lines.extend(f"   {i}. {html.escape(a.text)}" for i, a in enumerate(awards, 1))

    daily = await db.get_daily_activity(session, chat_id, days=30, user_id=user_id)
    png = daily_activity_png(daily, "Активность за 30 дней")
    await message.reply_photo(
        BufferedInputFile(png, filename="activity.png"),
        caption="\n".join(lines),
    )


async def handle_top(message: Message, db: Database, session: AsyncSession) -> None:
    """«топ [число] [день|вчера|неделя|месяц|всё|вся]» — рейтинг + медали топ-3"""

    if not message.chat:
        return

    # Порядок аргументов любой: «топ 10 неделя» и «топ неделя 10»
    period = "week"
    limit = 10
    for arg in message.text.split()[1:]:
        key = arg.lower()
        if key in PERIOD_ALIASES:
            period = PERIOD_ALIASES[key]
        elif key.isdigit():
            limit = int(key)
    limit = min(max(limit, 1), 50)

    rows = await db.get_top_users(session, message.chat.id, period, limit)
    if not rows:
        await message.reply("Голяк — данных нет")
        return

    # Медали топ-3 за неделю/месяц
    awarded: list[tuple[int, int, bool]] = []
    if period in ("week", "month"):
        kind = (
            AchievementKindEnum.TOP_WEEK
            if period == "week"
            else AchievementKindEnum.TOP_MONTH
        )
        awarded = await db.award_top(
            session, message.chat.id, kind, [uid for uid, _, _, _ in rows[:3]]
        )
        await session.commit()

    lines = [
        f"<b>🗣 Топ трепачей за {_period_label(period)}</b>"
    ]
    for i, (user_id, username, first_name, count) in enumerate(rows, 1):
        medal = MEDALS.get(i, "") if awarded else ""
        lines.append(
            f"{i}. {_display_name(user_id, username, first_name)} — {count}"
            f"{f' {medal}' if medal else ''}"
        )

    newbies = [uid for uid, _, is_new in awarded if is_new]
    if newbies:
        names = {uid: (username, first_name) for uid, username, first_name, _ in rows}
        mentions = [
            _display_name(uid, *names[uid]) for uid in newbies if uid in names
        ]
        lines.append(f"\nПервую медаль забрали: {', '.join(mentions)}")

    lines.append(f"\nНатрепано всего: {sum(count for *_, count in rows)}")

    await message.reply("\n".join(lines))


async def handle_chat_stats(message: Message, db: Database, session: AsyncSession) -> None:
    """«чат стата [дней]» — итоги чата + график дневной активности"""

    if not message.chat:
        return

    days = _parse_int_arg(message.text.split(), 2, 30)
    days = min(max(days, 1), 5000)

    daily = await db.get_daily_activity(session, message.chat.id, days=days)
    total = sum(count for _, count in daily)
    active = await db.get_top_users(session, message.chat.id, "all", limit=10000)

    if total == 0 and not active:
        await message.reply("Голяк — данных нет")
        return

    days_word = _plural(days, ("день", "дня", "дней"))
    caption = (
        f"🩺 Пульс тусовки — {days} {days_word}\n"
        f"Натрепано: {total} · светились хоть раз: {len(active)}"
    )
    totals = await db.get_chat_totals(session, message.chat.id)
    if totals is not None:
        t_day, t_week, t_month, t_all = totals
        caption += (
            f"\nСутки: {t_day} · неделя: {t_week} · месяц: {t_month} · всё время: {t_all}"
        )
    png = daily_activity_png(daily, f"Активность чата за {days} {days_word}")
    await message.reply_photo(
        BufferedInputFile(png, filename="activity.png"), caption=caption
    )


async def handle_hourly(message: Message, db: Database, session: AsyncSession) -> None:
    """«стата по часам» — график за 24 часа; ответом на сообщение — по его автору"""

    if not message.chat:
        return

    # Ответом на сообщение — график активности автора этого сообщения
    user_id, username, first_name = None, None, None
    if message.reply_to_message and message.reply_to_message.from_user:
        user_id = message.reply_to_message.from_user.id
        username = message.reply_to_message.from_user.username
        first_name = message.reply_to_message.from_user.first_name

    hours = await db.get_hourly_activity(
        session, message.chat.id, hours=24, user_id=user_id
    )
    if not hours or max(count for _, count in hours) == 0:
        await message.reply("Голяк — данных нет")
        return

    peak_dt, peak_count = max(hours, key=lambda row: row[1])
    if user_id is not None:
        caption = f"⏱ Когда {_display_name(user_id, username, first_name)} шумит — сутки по часам\n\n"
        title = "Активность по часам"
    else:
        caption = "⏱ Часы пик за сутки\n\n"
        title = "Сообщения за последние 24 часа"
    caption += (
        f"Громче всего в {peak_dt:%H:00}: "
        f"{peak_count} {_plural(peak_count, ('сообщение', 'сообщения', 'сообщений'))}"
    )
    png = hourly_activity_png(hours, title)
    await message.reply_photo(
        BufferedInputFile(png, filename="activity.png"),
        caption=caption,
    )


async def handle_lurkers(message: Message, db: Database, session: AsyncSession) -> None:
    """«молчуны [дней]» — участники без активности N дней"""

    if not message.chat:
        return

    days = max(1, _parse_int_arg(message.text.split(), 1, 7))
    lurkers = await db.get_lurkers(session, message.chat.id, days=days)
    if not lurkers:
        await message.reply("Все трепятся, молчунов нет")
        return

    days_word = _plural(days, ("день", "дня", "дней"))
    lines = [f"🤫 Дремлют в парадной ({days} {days_word})", ""]
    for i, (user_id, username, first_name, joined_at) in enumerate(lurkers, 1):
        d = _days_ago(joined_at)
        ago = "сегодня" if d == 0 else f"{d} {_plural(d, ('день', 'дня', 'дней'))} назад"
        lines.append(
            f"{i}. {_display_name(user_id, username, first_name)} — засел {ago}"
        )

    await message.reply("\n".join(lines))


async def handle_olds(message: Message, db: Database, session: AsyncSession) -> None:
    """«олды» — топ-10 старейших участников, [N] сообщений, 🔥 активный месяц"""

    if not message.chat:
        return

    rows = await db.get_members_by_join(session, message.chat.id, order="asc", limit=10)
    if not rows:
        await message.reply("Голяк, никого не вижу")
        return

    # Сообщения за всё время и активные за месяц — для пометок
    totals = {
        uid: count
        for uid, _, _, count in await db.get_top_users(
            session, message.chat.id, "all", limit=10000
        )
    }
    monthly = {
        uid
        for uid, _, _, count in await db.get_top_users(
            session, message.chat.id, "month", limit=10000
        )
        if count > 0
    }

    lines = ["👴 Олды парадной", ""]
    for i, (user_id, username, first_name, joined_at) in enumerate(rows, 1):
        # 🔥 — олд, писавший в последний месяц
        fire = " 🔥" if user_id in monthly else ""
        lines.append(
            f"{i}. {_display_name(user_id, username, first_name)} — "
            f"с {joined_at:%d.%m.%Y} [{totals.get(user_id, 0)}]{fire}"
        )

    await message.reply("\n".join(lines))


async def handle_newcomers(message: Message, db: Database, session: AsyncSession) -> None:
    """«новичк…» — последние 10 присоединившихся, [N] сообщений, 0️⃣ молчун"""

    if not message.chat:
        return

    rows = await db.get_members_by_join(session, message.chat.id, order="desc", limit=10)
    if not rows:
        await message.reply("Голяк, никого не вижу")
        return

    totals = {
        uid: count
        for uid, _, _, count in await db.get_top_users(
            session, message.chat.id, "all", limit=10000
        )
    }

    lines = ["🌱 Свежаки в тусовке", ""]
    for i, (user_id, username, first_name, joined_at) in enumerate(rows, 1):
        # 0️⃣ — ни одного сообщения
        count = totals.get(user_id, 0)
        mark = " 0️⃣" if count == 0 else f" [{count}]"
        lines.append(
            f"{i}. {_display_name(user_id, username, first_name)} — "
            f"с {joined_at:%d.%m.%Y}{mark}"
        )

    await message.reply("\n".join(lines))


async def handle_population(message: Message, db: Database, session: AsyncSession) -> None:
    """«население [месяцев]» — новые участники по месяцам (график)"""

    if not message.chat:
        return

    months = min(max(_parse_int_arg(message.text.split(), 1, 12), 1), 60)
    rows = await db.get_monthly_joins(session, message.chat.id, months=months)
    total = sum(count for _, count in rows)
    if total == 0:
        await message.reply("Голяк, никого не вижу")
        return

    months_word = _plural(months, ("месяц", "месяца", "месяцев"))
    caption = f"Пополнение за {months} {months_word}: {total}"
    png = monthly_activity_png(rows, "Пополнение по месяцам")
    await message.reply_photo(
        BufferedInputFile(png, filename="members.png"), caption=caption
    )


def register_stats_handlers(router: Router, db: Database) -> None:
    """Регистрирует обработчики русских команд статистики"""

    @router.message(F.text.regexp(RE_MY_STATS))
    async def on_my_stats(message: Message, session: AsyncSession):
        try:
            await handle_my_stats(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in my_stats: {e}")

    @router.message(F.text.regexp(RE_TOP))
    async def on_top(message: Message, session: AsyncSession):
        try:
            await handle_top(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in top: {e}")

    @router.message(F.text.regexp(RE_CHAT_STATS))
    async def on_chat_stats(message: Message, session: AsyncSession):
        try:
            await handle_chat_stats(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in chat_stats: {e}")

    @router.message(F.text.regexp(RE_HOURLY))
    async def on_hourly(message: Message, session: AsyncSession):
        try:
            await handle_hourly(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in hourly: {e}")

    @router.message(F.text.regexp(RE_POPULATION))
    async def on_population(message: Message, session: AsyncSession):
        try:
            await handle_population(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in population: {e}")

    @router.message(F.text.regexp(RE_LURKERS))
    async def on_lurkers(message: Message, session: AsyncSession):
        try:
            await handle_lurkers(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in lurkers: {e}")

    @router.message(F.text.regexp(RE_OLDS))
    async def on_olds(message: Message, session: AsyncSession):
        try:
            await handle_olds(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in olds: {e}")

    @router.message(F.text.regexp(RE_NEWCOMERS))
    async def on_newcomers(message: Message, session: AsyncSession):
        try:
            await handle_newcomers(message, db, session)
        except Exception as e:
            await message.reply(f"❌ Ошибка: {html.escape(str(e))}")
            print(f"Error in newcomers: {e}")
