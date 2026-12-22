from __future__ import annotations
import calendar
from datetime import date, timedelta

from bot.utils.dates import shift_month
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton


_MONTHS_RU = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]
_WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def kb_calendar(
    year: int, month: int, prefix: str,
    min_date: date | None = None, max_date: date | None = None,
    cancel_cb: str = "teacher:menu",
    highlight_dates: set[date] | None = None,
) -> InlineKeyboardMarkup:
    """Inline-календарь на указанный месяц.

    Callbacks:
      - {prefix}_nav:YYYY-MM   — навигация между месяцами
      - {prefix}_pick:YYYY-MM-DD — выбор дня
      - noop — дни вне диапазона и заголовки
    """
    rows: list[list[InlineKeyboardButton]] = []

    prev_y, prev_m = shift_month(year, month, -1)
    next_y, next_m = shift_month(year, month, +1)
    header = f"{_MONTHS_RU[month - 1]} {year}"
    rows.append([
        InlineKeyboardButton(text="‹", callback_data=f"{prefix}_nav:{prev_y}-{prev_m:02d}"),
        InlineKeyboardButton(text=header, callback_data="noop"),
        InlineKeyboardButton(text="›", callback_data=f"{prefix}_nav:{next_y}-{next_m:02d}"),
    ])
    rows.append([InlineKeyboardButton(text=wd, callback_data="noop") for wd in _WEEKDAYS_RU])

    for week in calendar.monthcalendar(year, month):
        row: list[InlineKeyboardButton] = []
        for day in week:
            if day == 0:
                row.append(InlineKeyboardButton(text=" ", callback_data="noop"))
                continue
            d = date(year, month, day)
            if (min_date and d < min_date) or (max_date and d > max_date):
                row.append(InlineKeyboardButton(text=f"·{day}·", callback_data="noop"))
            else:
                has_lesson = highlight_dates and d in highlight_dates
                label = f"• {day}" if has_lesson else str(day)
                row.append(InlineKeyboardButton(
                    text=label, callback_data=f"{prefix}_pick:{d.isoformat()}",
                ))
        rows.append(row)

    rows.append([InlineKeyboardButton(text="« Отмена", callback_data=cancel_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_lesson_date() -> InlineKeyboardMarkup:
    """Первый шаг записи занятия: сегодня / вчера / другая дата."""
    today = date.today()
    yesterday = today - timedelta(days=1)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"Сегодня ({today.strftime('%d.%m')})",
                callback_data=f"lesson_date:{today.isoformat()}",
            ),
            InlineKeyboardButton(
                text=f"Вчера ({yesterday.strftime('%d.%m')})",
                callback_data=f"lesson_date:{yesterday.isoformat()}",
            ),
        ],
        [InlineKeyboardButton(text="📅 Другая дата", callback_data="lesson_date:manual")],
        [InlineKeyboardButton(text="« Отмена", callback_data="teacher:cancel_lesson")],
    ])
