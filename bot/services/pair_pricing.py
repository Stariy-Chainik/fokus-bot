"""Согласованные доли конкретной пары за занятие или пропорционально времени.

PAIR_LESSON_PRICES: teacher:student1:amount1:student2:amount2:since[:rent].
PAIR_LESSON_RATES: teacher:student1:rate1:student2:rate2:since:teacher_rate — ставки за 45 минут,
доли и зарплата педагога пропорциональны длительности урока.
Состав пары должен совпасть полностью; since — дата YYYY-MM-DD включительно.
Не меняет цену соло, другой пары или занятий до даты соглашения.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from bot.models import Lesson
from bot.models.enums import LessonType
from bot.utils.constants import MINUTES_PER_UNIT
from config.settings import settings

_ANTON = "STU-0030"
_POLINA = "STU-0332"
# Дата перехода на оплату по времени, ставка Антона за 45 минут, аренда за начатый час.
_PAIR_RATES = {
    "TCH-0001": ("2026-12-14", 1250, None),  # Река
    "TCH-0002": ("2026-12-01", 1000, 800),   # Клецова
    "TCH-0007": ("2026-12-14", 1300, None),  # Хуснутдинов
}


@dataclass(frozen=True)
class PairPrice:
    amounts: dict[str, int]
    rent: int | None = None  # фиксированная аренда за урок из PAIR_LESSON_PRICES
    prorated: bool = False
    hourly_rent: int | None = None
    teacher_rate: int | None = None  # зарплата педагога за 45 минут (PAIR_LESSON_RATES)


def _prorated(rate: int, minutes: int) -> int:
    return round(rate * minutes / MINUTES_PER_UNIT)


def agreement_for(lesson: Lesson) -> PairPrice | None:
    if lesson.type != LessonType.INDIVIDUAL:
        return None
    ids = [s for s in (lesson.student_1_id, lesson.student_2_id, lesson.student_3_id, lesson.student_4_id) if s]
    participants = set(ids)
    if len(ids) != 2 or len(participants) != 2:
        return None
    matches: list[tuple[str, PairPrice]] = []
    for chunk in settings.pair_lesson_prices.replace("|", ",").split(","):
        parts = [p.strip() for p in chunk.split(":")]
        if len(parts) not in (6, 7):
            continue
        teacher, first, amount1, second, amount2, since = parts[:6]
        if (teacher != lesson.teacher_id or {first, second} != participants
                or not amount1.isdigit() or not amount2.isdigit()):
            continue
        try:
            date.fromisoformat(since)
        except ValueError:
            continue
        if since > lesson.date or (len(parts) == 7 and not parts[6].isdigit()):
            continue
        price = PairPrice({first: int(amount1), second: int(amount2)}, int(parts[6]) if len(parts) == 7 else None)
        if price.rent is not None and price.rent > sum(price.amounts.values()):
            continue
        matches.append((since, price))
    for chunk in settings.pair_lesson_rates.replace("|", ",").split(","):
        parts = [p.strip() for p in chunk.split(":")]
        if len(parts) != 7:
            continue
        teacher, first, rate1, second, rate2, since, teacher_rate = parts
        if (teacher != lesson.teacher_id or {first, second} != participants
                or not (rate1.isdigit() and rate2.isdigit() and teacher_rate.isdigit())):
            continue
        try:
            date.fromisoformat(since)
        except ValueError:
            continue
        if since > lesson.date:
            continue
        amounts = {first: _prorated(int(rate1), lesson.duration_min), second: _prorated(int(rate2), lesson.duration_min)}
        matches.append((since, PairPrice(amounts, prorated=True, teacher_rate=int(teacher_rate))))
    rates = _PAIR_RATES.get(lesson.teacher_id)
    if rates is not None and participants == {_ANTON, _POLINA} and lesson.date >= rates[0]:
        start, anton_rate, hourly_rent = rates
        amounts = {sid: round(rate * lesson.duration_min / MINUTES_PER_UNIT)
                   for sid, rate in ((_ANTON, anton_rate), (_POLINA, 1600))}
        matches.append((start, PairPrice(amounts, prorated=True, hourly_rent=hourly_rent)))
    return max(matches, key=lambda row: row[0])[1] if matches else None


def pair_teacher_pay(lesson: Lesson) -> int | None:
    """Зарплата педагога за урок по соглашению пары (PAIR_LESSON_RATES); None — обычный расчёт."""
    agreement = agreement_for(lesson)
    if agreement is None or agreement.teacher_rate is None:
        return None
    return _prorated(agreement.teacher_rate, lesson.duration_min)
