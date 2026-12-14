import html
import re

from aiogram import Dispatcher, types, Router, F
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy.ext.asyncio import AsyncSession

from db import Database
from db.models import RoleEnum

# Страницы помощи: 1-я — всем, 2-я — только админам (проверка роли).
# Формат строки: (команда, описание, пример или None)
HELP_PAGES = [
    (
        "📊 Статистика",
        [
            ("моя стата", "твоё досье и график", None),
            ("топ [день|вчера|неделя|месяц|всё] [N]", "топ трепачей", "топ 10 месяц"),
            ("чат стата [дней]", "пульс тусовки", "чат стата 7"),
            ("стата по часам", "часы пик за сутки", None),
            ("население [месяцев]", "пополнение по месяцам", "население 12"),
            ("молчуны [дней]", "кто дремлет в парадной", "молчуны 14"),
            ("олды", "старожилы, 🔥 — активный месяц", None),
            ("новичок", "свежаки, 0️⃣ — ни одного сообщения", None),
        ],
    ),
    (
        "🛠 Админам",
        [
            ("роль {id} {создатель|админ|юзер}", "назначить роль", "роль 123 админ"),
            ("настройки [дней] [вкл|выкл]", "порог напоминаний", "настройки 14 вкл"),
            ("неактивы", "позвать неактивных", None),
            ("алл [дней]", "призыв, кик-кнопка придёт в ЛС", "алл 7"),
            ("сбор [текст]", "позвать всех для объявления", "сбор завтра шаурма на Сенной"),
            ("наградить {@|id|ответ} {текст}", "награда со своим контекстом", "наградить @вася герой парадной"),
            ("снять награду {@|id|ответ} {номер}", "убрать одну награду", "снять награду 123 2"),
            ("снять награды {@|id|ответ}", "убрать все ручные награды", "снять награды 123"),
            ("парсер", "восстановить историю чата из экспорта", None),
        ],
    ),
]


def _render_help(page: int, total: int) -> str:
    """Текст страницы помощи: команды моноширинно, примеры курсивом"""
    title, rows = HELP_PAGES[page]
    lines = [f"🧭 Помощь · {page + 1}/{total}", "", f"<b>{title}</b>", "─" * 18]
    for cmd, desc, example in rows:
        lines.append(f"<code>{cmd}</code>")
        lines.append(f"   {desc}")
        if example:
            lines.append(f"   напр.: <i>{example}</i>")
    if total > 1:
        lines.append("\n⬅️ ➡️ — листать")
    return "\n".join(lines)


def _help_keyboard(page: int, total: int) -> InlineKeyboardMarkup | None:
    """Кнопки листания: появляются только когда страниц больше одной"""
    if total < 2:
        return None
    buttons = []
    if page > 0:
        buttons.append(
            InlineKeyboardButton(text="⬅️", callback_data=f"help:page:{page - 1}")
        )
    if page < total - 1:
        buttons.append(
            InlineKeyboardButton(text="➡️", callback_data=f"help:page:{page + 1}")
        )
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


async def _is_admin(db: Database, session: AsyncSession, user_id: int, chat) -> bool:
    """Админ ли юзер в этом чате (в ЛС ролей нет)"""
    if not chat or chat.type not in ("group", "supergroup"):
        return False
    from handlers.admin import check_user_role

    return await check_user_role(db, session, user_id, chat.id, RoleEnum.ADMIN)


async def cmd_start(message: types.Message, db: Database, session: AsyncSession):
    """Обработчик команды /start"""
    user = message.from_user
    await db.get_or_create_user(
        session,
        user_id=user.id,
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
    )
    await session.commit()

    await message.answer(
        f"👋 Салют, {html.escape(message.from_user.first_name or '')}!\n\n"
        f"Я — питерский трэдс-бот: считаю, кто сколько треплется, "
        f"и зову парадную по делу.\n\n"
        f"Напиши «помощь» — покажу, что умею."
    )


async def cmd_ping(message: types.Message):
    """Обработчик /ping — проверка, что бот жив"""
    await message.answer("🏓 pong")


async def cmd_help(message: types.Message, db: Database, session: AsyncSession):
    """Обработчик /help (и текстовой «помощь») — многостраничный"""
    is_admin = (
        await _is_admin(db, session, message.from_user.id, message.chat)
        if message.from_user
        else False
    )
    # Не-админам админской страницы не показываем вовсе
    total = len(HELP_PAGES) if is_admin else 1
    await message.answer(
        _render_help(0, total),
        reply_markup=_help_keyboard(0, total),
    )


async def on_help_page(callback: CallbackQuery, db: Database, session: AsyncSession):
    """Листание страниц помощи кнопками"""
    try:
        page = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("❌ Некорректная команда")
        return

    chat = callback.message.chat if callback.message else None
    is_admin = await _is_admin(db, session, callback.from_user.id, chat)
    total = len(HELP_PAGES) if is_admin else 1
    if page < 0 or page >= total:
        await callback.answer("Не дорос, братка", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_text(
            _render_help(page, total),
            reply_markup=_help_keyboard(page, total),
        )
    await callback.answer()


def setup_handlers(dp: Dispatcher, db: Database):
    """Регистрирует обработчики команд"""
    router = Router()

    # Слэш-варианты — нужны для PM-кнопки старт
    router.message.register(cmd_start, Command("start"))
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_ping, Command("ping"))

    # Русские текстовые команды
    router.message.register(cmd_start, F.text.regexp(r"^старт\b", flags=re.IGNORECASE))
    router.message.register(cmd_help, F.text.regexp(r"^помощь\b", flags=re.IGNORECASE))

    # Листание страниц помощи
    router.callback_query.register(on_help_page, F.data.startswith("help:page:"))

    dp.include_router(router)

    # Передаём database в контекст для доступа в обработчиках
    dp["db"] = db
