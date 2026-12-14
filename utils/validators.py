"""Валидаторы входных данных"""


def validate_username(username: str) -> str:
    """Валидирует и очищает имя пользователя"""
    if not username:
        return "Unknown"

    # Убираем пробелы и ограничиваем длину
    cleaned = username.strip()[:50]
    return cleaned if cleaned else "Unknown"
