"""Форматеры для вывода данных"""


def truncate_text(text: str, max_len: int = 50) -> str:
    """Обрезает текст и добавляет многоточие если нужно"""
    if not text:
        return ""

    if len(text) <= max_len:
        return text

    return text[:max_len] + "..."


def format_user_info(user_id: int, username: str) -> str:
    """Форматирует информацию о пользователе для логирования"""
    return f"User({user_id}, @{username})"
