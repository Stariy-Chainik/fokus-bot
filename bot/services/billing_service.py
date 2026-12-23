"""
Расчёт сумм по занятиям. Чистые функции, без обращения к БД.
Billing-строки больше не хранятся: счёт ученика и зарплата педагога считаются on-demand.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date

from bot.models import Lesson, Billing, Teacher
from bot.models.enums import LessonType
from bot.utils import parse_attendees
from bot.utils.constants import MINUTES_PER_UNIT
from bot.services.rate_history import effective_rates


@dataclass(frozen=True)
class SalaryRule:
    """Как посчитана зарплата за занятие (`salary_rule`): правило, ставка и минуты.

    Из него считает `calc_earned`, а сводка «по ставкам» на экранах зарплаты
    (bot/services/salary_summary.py) пишет правило словами — одна точка истины.
    """
    kind: str                 # rate | share | sub_share | shift | direct
    amount: int
    rate: int = 0             # ₽ за 45 мин (kind=rate)
    minutes: int = 0          # зарплатные минуты (kind=rate; SALARY_DURATION_GROUPS может отличаться от занятия)
    fixed: bool = False       # минуты заданы SALARY_DURATION_GROUPS
    group_rate: bool = False  # ставка группы (GROUP_SALARY_RATES), а не карточки педагога
    percent: int = 0          # kind=share — процент от сбора
    revenue: int = 0          # kind=share — сбор с посетивших
    headcount: int = 0        # детей на занятии (kind=rate, у группы с GROUP_HEADCOUNT_RATES)
    headcount_min: int = 0    # от скольких детей действует повышенная ставка (0 — правила нет)
    headcount_rate: int = 0   # повышенная ставка за 45 мин


def salary_rule(
    lesson_type: LessonType, duration_min: int, teacher: Teacher,
    group_id: str = "", attendees: str | None = None, period: str | None = None,
) -> SalaryRule:
    """Правило зарплаты за занятие — см. `calc_earned` (та же логика, но с расшифровкой)."""
    from config.settings import settings
    is_group = lesson_type == LessonType.GROUP
    share = settings.revenue_share_group_map.get(group_id) if group_id else None
    if share is not None and is_group:
        revenue = sum(
            e.amount for e in parse_attendees(attendees or "", default_duration=duration_min)
        )
        return SalaryRule("share", round(revenue * share / 100), percent=share, revenue=revenue)
    # Процент от абонементов группы (SUBSCRIPTION_SHARE_GROUPS): зарплата за месяц целиком (salary_service).
    if group_id and is_group and period and settings.subscription_share(group_id, period) is not None:
        return SalaryRule("sub_share", 0)
    # Группы смены (SHIFT_GROUPS): зарплата считается за день целиком (salary_service).
    if group_id and is_group and group_id in settings.shift_group_map:
        return SalaryRule("shift", 0)
    # Фиксированная зарплатная длительность группы (SALARY_DURATION_GROUPS):
    # пересекающиеся по времени группы (ВБ ХГ Средняя/Старшая) считаются по 90 мин.
    fixed = False
    if group_id and is_group and group_id in settings.salary_duration_group_map:
        duration_min, fixed = settings.salary_duration_group_map[group_id], True
    # Прямая оплата педагогу (DIRECT_PAY_TEACHER_IDS): школа зарплату не платит.
    if lesson_type == LessonType.INDIVIDUAL and teacher.teacher_id in settings.direct_pay_teacher_id_set:
        return SalaryRule("direct", 0)
    # Ставки на период занятия (история ставок: старые цены для прошлых месяцев)
    rate_group, rate_for_teacher, _ = effective_rates(teacher, period)
    rate = rate_group if is_group else rate_for_teacher
    # Своя ставка группы (GROUP_SALARY_RATES) — вместо ставки из карточки педагога.
    own = settings.group_salary_rate(group_id, period) if group_id and is_group else None
    if own is not None:
        rate = own
    # Ставка по числу пришедших детей (GROUP_HEADCOUNT_RATES): от N детей — повышенная ставка,
    # меньше — обычная (сад ЮБ у Яковлевой: от 12 детей 2000 ₽ вместо 1700, решение владельца 02.11.2026).
    headcount = headcount_min = headcount_rate = 0
    hc = settings.group_headcount_rate(group_id, period) if group_id and is_group else None
    if hc is not None:
        headcount_min, headcount_rate = hc
        headcount = len(parse_attendees(attendees or "", default_duration=duration_min))
        if headcount >= headcount_min:
            rate = headcount_rate
    return SalaryRule("rate", round(rate * duration_min / MINUTES_PER_UNIT), rate=rate, minutes=duration_min,
                      fixed=fixed, group_rate=own is not None,
                      headcount=headcount, headcount_min=headcount_min, headcount_rate=headcount_rate)


def calc_earned(
    lesson_type: LessonType, duration_min: int, teacher: Teacher,
    group_id: str = "", attendees: str | None = None, period: str | None = None,
) -> int:
    # period — дата занятия (YYYY-MM-DD) или его месяц; дата точнее, когда цена
    # менялась в середине месяца.
    """earned = ставка × (duration_min / 45). Количество учеников не влияет.

    Ставка — из карточки педагога на месяц занятия, но у групп из
    GROUP_SALARY_RATES своя (напр. «БП Джаз» 1500 ₽/45 мин → 2000 ₽ за час).
    Исключение — группы из REVENUE_SHARE_GROUPS (например, индивидуальные
    Яковлевой): педагог получает процент от сбора с посетивших занятие,
    длительность на зарплату не влияет. Расшифровка правила — `salary_rule`.
    """
    return salary_rule(lesson_type, duration_min, teacher, group_id, attendees, period).amount


def student_rate(teacher_id: str, student_id: str, date: str, default: int) -> int:
    """Персональная цена ученика у педагога (STUDENT_LESSON_RATES) или обычная ставка.

    Ставка за 45 минут, как rate_for_student: 60-минутное занятие дороже
    пропорционально. Действует с месяца (`YYYY-MM`) или дня (`YYYY-MM-DD`), указанного в настройке
    (пусто — всегда), поэтому уже оплаченные месяцы и занятия по старой цене не пересчитываются.
    Зарплату не меняет.
    """
    from config.settings import settings
    row = settings.student_rate_map.get((teacher_id, student_id))
    if row is None:
        return default
    rate, since = row
    if not since or date[:len(since)] >= since:
        return rate
    return default


def student_discount(student_id: str, date_or_period: str) -> int:
    """Процент постоянной скидки ученика (STUDENT_DISCOUNTS) на дату/месяц; 0 — скидки нет."""
    from config.settings import settings
    row = settings.student_discount_map.get(student_id)
    if row is None:
        return 0
    pct, since = row
    return 0 if since and date_or_period[:7] < since else pct


def discounted(amount: int, student_id: str, date_or_period: str) -> int:
    pct = student_discount(student_id, date_or_period)
    return round(amount * (100 - pct) / 100) if pct else amount


@dataclass(frozen=True)
class PersonalTariff:
    student_id: str
    rate_per_45: int
    hourly_rent: int | None = None


def personal_tariff_for(lesson: Lesson) -> PersonalTariff | None:
    """Личная доля по составу урока. Для пары с Зотовым действует отдельное соглашение."""
    if lesson.type != LessonType.INDIVIDUAL or lesson.date < "2026-12-01":
        return None
    if lesson.teacher_id not in {"TCH-0001", "TCH-0002", "TCH-0007"}:
        return None
    polina = "STU-0332"
    slots = (lesson.student_1_id, lesson.student_2_id, lesson.student_3_id, lesson.student_4_id)
    ids = [sid for sid in slots if sid]
    rent = 800 if lesson.teacher_id == "TCH-0002" else None
    if ids == [polina]:
        return PersonalTariff(polina, rate_per_45=3200, hourly_rent=rent)
    if len(ids) != 2 or ids.count(polina) != 1 or "STU-0030" in ids:
        return None
    if lesson.teacher_id in {"TCH-0001", "TCH-0007"} and lesson.date < "2026-12-14":
        return None
    return PersonalTariff(polina, rate_per_45=1600, hourly_rent=rent)


def student_lesson_price(teacher_id: str, student_id: str, lesson_date: str) -> int | None:
    """Согласованная личная цена за целый урок (STUDENT_LESSON_PRICES), без деления на участников."""
    from config.settings import settings
    matches: list[tuple[str, int]] = []
    for chunk in settings.student_lesson_prices.replace("|", ",").split(","):
        parts = [p.strip() for p in chunk.split(":")]
        if len(parts) != 4 or parts[:2] != [teacher_id, student_id] or not parts[2].isdigit():
            continue
        try:
            date.fromisoformat(parts[3])
        except ValueError:
            continue
        if parts[3] <= lesson_date:
            matches.append((parts[3], int(parts[2])))
    return max(matches, key=lambda row: row[0])[1] if matches else None


def build_billing_rows(lesson: Lesson, teacher: Teacher, include_direct: bool = False) -> list[Billing]:
    """Начисления ученикам за занятие; поверх расчёта — постоянная скидка ученика (STUDENT_DISCOUNTS)."""
    rows = _build_billing_rows(lesson, teacher, include_direct)
    from bot.services.pair_pricing import agreement_for
    agreement = agreement_for(lesson)
    if agreement is not None and agreement.prorated:
        return rows  # рассчитанные по времени доли пары уже окончательные
    tariff = personal_tariff_for(lesson)
    for row in rows:
        if tariff is not None and row.student_id == tariff.student_id:
            # Ставка уже за долю ученика. Месячное округление сохраняем только для соло.
            exact = tariff.rate_per_45 * lesson.duration_min / MINUTES_PER_UNIT
            row.amount, row.exact = round(exact), exact if len(rows) == 1 else 0.0
            continue
        personal = student_lesson_price(lesson.teacher_id, row.student_id, lesson.date) if lesson.type == LessonType.INDIVIDUAL else None
        if personal is not None:
            row.amount, row.exact = personal, 0.0
            continue
        if agreement is not None:
            continue                # явные согласованные доли уже окончательные
        pct = student_discount(row.student_id, row.date)
        if pct:
            row.amount = round(row.amount * (100 - pct) / 100)
            row.exact = row.exact * (100 - pct) / 100 if row.exact else 0.0
    return rows


def is_individual_charge(lesson: Lesson) -> bool:
    from config.settings import settings
    return lesson.type == LessonType.INDIVIDUAL or lesson.group_id in settings.revenue_share_group_map


def individual_payer(student_id: str, period: str) -> str:
    from config.settings import settings
    rule = settings.individual_lesson_payers.get(student_id)
    return rule.payer_id if rule and period >= rule.since else student_id


def rows_for_payers(rows: list[Billing]) -> list[Billing]:
    """Назначает уже рассчитанные доли плательщикам. В счёте одно занятие выбирается один раз."""
    from config.settings import settings
    if not settings.individual_lesson_payers:
        return rows
    own = []
    transfers: dict[tuple[str, str], Billing] = {}
    for row in rows:
        payer = individual_payer(row.student_id, row.period_month) if row.lesson_type == "individual" else row.student_id
        if payer == row.student_id:
            own.append(row)
            continue
        key = (payer, row.lesson_id)
        if key in transfers:
            transfers[key].amount += row.amount
        else:
            transfers[key] = replace(row, student_id=payer, student_name="", exact=0.0)
    for i, row in enumerate(own):
        extra = transfers.pop((row.student_id, row.lesson_id), None)
        if extra is not None:
            own[i] = replace(row, amount=row.amount + extra.amount, exact=0.0)
    return own + list(transfers.values())


def _build_billing_rows(lesson: Lesson, teacher: Teacher, include_direct: bool = False) -> list[Billing]:
    """
    Строит виртуальные billing-строки.
    Не пишет ничего в БД. billing_id пустой — это computed view.
    Для пары: сумма двух строк точно равна полной стоимости урока.
    Для группы per_visit: строка на каждого ученика с amount>0 из attendees.

    include_direct=True — посчитать и занятия педагогов с прямой оплатой
    (DIRECT_PAY_TEACHER_IDS). Такие строки нужны только чтобы показать родителю,
    сколько он должен педагогу лично; в счета, долги и прибыль школы они не идут.
    """
    rows: list[Billing] = []

    def _make(sid: str, sname: str, amount: int, duration_min: int, exact: float = 0.0) -> Billing:
        return Billing(
            billing_id="",
            lesson_id=lesson.lesson_id,
            student_id=sid,
            student_name=sname,
            teacher_id=lesson.teacher_id,
            teacher_name=lesson.teacher_name,
            date=lesson.date,
            duration_min=duration_min,
            amount=amount,
            period_month=lesson.date[:7],
            payment_id=None,
            created_at=lesson.recorded_at,
            updated_at=lesson.updated_at,
            lesson_type=lesson.type.value,
            group_id=lesson.group_id or None,
            exact=exact,
        )

    if lesson.type == LessonType.GROUP:
        if not lesson.attendees:
            return []
        # Занятия revenue-share групп (индивидуальные Яковлевой) в счетах
        # показываются как индивидуальные, а не групповые посещения.
        row_type = "individual" if is_individual_charge(lesson) else lesson.type.value
        for entry in parse_attendees(lesson.attendees, default_duration=lesson.duration_min):
            if entry.amount > 0:
                row = _make(entry.student_id, "", entry.amount, entry.duration_min)
                row.lesson_type = row_type
                rows.append(row)
        return rows

    # Индивидуальные занятия педагога с прямой оплатой — не начисляются школой.
    from config.settings import settings
    if lesson.teacher_id in settings.direct_pay_teacher_id_set and not include_direct:
        return rows

    _, _, rate_for_student = effective_rates(teacher, lesson.date)
    base_amount = round(rate_for_student * lesson.duration_min / MINUTES_PER_UNIT)

    slots = [
        (lesson.student_1_id, lesson.student_1_name),
        (lesson.student_2_id, lesson.student_2_name),
        (lesson.student_3_id, lesson.student_3_name),
        (lesson.student_4_id, lesson.student_4_name),
    ]
    participants = [(sid, sname or "") for sid, sname in slots if sid]
    if not participants:
        return rows

    from bot.services.pair_pricing import agreement_for
    agreement = agreement_for(lesson)
    if agreement is not None:
        # Доля 0 — ученик за урок не платит: в счёт и долги занятие не попадает.
        return [_make(sid, sname, agreement.amounts[sid], lesson.duration_min)
                for sid, sname in participants if agreement.amounts[sid] > 0]

    n = len(participants)
    rates = [student_rate(lesson.teacher_id, sid, lesson.date, rate_for_student)
             for sid, _ in participants]
    if any(rate != rate_for_student for rate in rates):
        # У кого-то своя цена (STUDENT_LESSON_RATES): каждый платит свою долю,
        # а не половину общей стоимости урока.
        for (sid, sname), rate in zip(participants, rates, strict=False):
            exact = rate * lesson.duration_min / MINUTES_PER_UNIT / n
            rows.append(_make(sid, sname, round(exact), lesson.duration_min, exact if n == 1 else 0.0))
        return rows

    per = base_amount // n
    remainder = base_amount - per * n
    # месячное округление — только у занятия одного ученика: в паре урок уже делится ровно
    exact = rate_for_student * lesson.duration_min / MINUTES_PER_UNIT if n == 1 else 0.0
    for i, (sid, sname) in enumerate(participants):
        amount = per + (remainder if i == 0 else 0)
        rows.append(_make(sid, sname, amount, lesson.duration_min, exact))

    return rows


def _half_up(x: float) -> int:
    return math.floor(x + 0.5 + 1e-9)


def round_month(rows: list[Billing]) -> list[Billing]:
    """Месяц сходится ровно (решение владельца 30.09.2026): 2000 ₽ за 45 мин × 60 мин = 2666,67 —
    три занятия дают 8000, а не 3 × 2667 = 8001.

    Только занятия одного ученика: сумма пары уже делится ровно между партнёрами.
    По каждой связке (ученик, педагог, месяц) занятия идут по дате, сумма занятия =
    округлённый нарастающий итог − округлённый итог до него. Прошлые занятия месяца от
    нового не меняются. Только с MONTH_ROUNDING_SINCE: в уже оплаченных месяцах суммы
    прежние, иначе в них появились бы долги и переплаты по рублю. Меняет rows на месте.
    """
    from config.settings import settings
    since = settings.month_rounding_since
    series: dict[tuple, list[Billing]] = {}
    for r in rows:
        if r.exact and (not since or r.period_month >= since):
            series.setdefault((r.student_id, r.teacher_id, r.period_month), []).append(r)
    for items in series.values():
        cum = 0.0
        for r in sorted(items, key=lambda x: (x.date, x.lesson_id)):
            before = _half_up(cum)
            cum += r.exact
            r.amount = _half_up(cum) - before
    return rows
