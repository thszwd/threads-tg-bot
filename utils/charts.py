"""PNG-графики статистики (matplotlib, backend Agg)

Используется из: handlers/stats.py
Возвращает PNG bytes через io.BytesIO, на диск ничего не пишет
"""

import io
from datetime import date, datetime

import matplotlib

matplotlib.use("Agg")  # рендер в память, без дисплея

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

# Палитра (проверена, менять только вместе с перегенерацией примеров)
SERIES = "#2a78d6"
SURFACE = "#fcfcfb"
TEXT_PRIMARY = "#0b0b0b"
TEXT_SECONDARY = "#52514e"
TEXT_AXIS = "#898781"
GRID = "#e1e0d9"


def _bar_chart_png(labels: list[str], values: list[int], title: str, label_step: int) -> bytes:
    """Общий рендер: одна серия баров, значение подписано только на пике"""
    fig, ax = plt.subplots(figsize=(10, 4), dpi=100)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)

    ax.bar(range(len(values)), values, width=0.6, color=SERIES, zorder=3)

    # Сетка: только горизонтальные hairline-линии, под барами
    ax.grid(axis="y", color=GRID, linewidth=0.6, zorder=0)
    ax.set_axisbelow(True)

    # Без верхней/правой рамок, остальные — цветом сетки
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)

    # Подписи осей — приглушённым цветом
    ticks = list(range(0, len(labels), max(1, label_step)))
    ax.set_xticks(ticks)
    ax.set_xticklabels([labels[i] for i in ticks], color=TEXT_AXIS, fontsize=8)
    ax.tick_params(axis="x", length=0)
    ax.tick_params(axis="y", labelcolor=TEXT_AXIS, labelsize=8, length=0)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))

    # Заголовок — основным текстом
    ax.set_title(title, color=TEXT_PRIMARY, fontsize=12, loc="left", pad=12)

    # Подпись значения только на пике (selective labels)
    top = max(values) if values else 0
    ax.set_ylim(0, top * 1.15 if top > 0 else 1)
    if top > 0:
        peak = values.index(top)
        ax.annotate(
            str(top),
            (peak, top),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            color=TEXT_SECONDARY,
            fontsize=9,
        )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor=SURFACE, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def daily_activity_png(days: list[tuple[date, int]], title: str) -> bytes:
    """График сообщений по дням; подписи X — даты, ~6 делений"""
    days = sorted(days)
    labels = [d.strftime("%d.%m") for d, _ in days]
    values = [count for _, count in days]
    step = max(1, len(labels) // 6)
    return _bar_chart_png(labels, values, title, step)


def monthly_activity_png(months: list[tuple[date, int]], title: str) -> bytes:
    """График новых участников по месяцам; подписи X — «ММ.ГГ», ~6 делений"""
    months = sorted(months)
    labels = [m.strftime("%m.%y") for m, _ in months]
    values = [count for _, count in months]
    step = max(1, len(labels) // 6)
    return _bar_chart_png(labels, values, title, step)


def hourly_activity_png(hours: list[tuple[datetime, int]], title: str) -> bytes:
    """График сообщений по часам за 24 часа; подписи X — «ЧЧ:00», все 24 бара"""
    hours = sorted(hours)
    labels = [dt.strftime("%H:00") for dt, _ in hours]
    values = [count for _, count in hours]
    return _bar_chart_png(labels, values, title, 1)
