"""Сводки по карте начислений: сбор месяца, должники, месяцы абонемента. Чистые функции без репозиториев.

Карта — `PaymentService.compute_ledger_map`: (ученик, ключ начисления, месяц) → (начислено, оплачено)."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from bot.models import Student

logger = logging.getLogger(__name__)

# Ключ «педагога» для абонементного начисления в счетах/долгах: SUB:{group_id}.
# Абонемент — продукт группы, а не педагога, но модель инвойса требует teacher_id;
# синтетический ключ хранится в той же строковой колонке.
SUBSCRIPTION_KEY_PREFIX = "SUB:"
_SUMMER_MONTHS = (7, 8)


def subscription_billable_months(lesson_months: set, until: str) -> set:
    """Месяцы, за которые начисляется абонемент группы (правило 2026-09-08).

    Абонемент платится каждый месяц с первого занятия группы по `until`
    включительно — каникулы тоже, — КРОМЕ июля и августа: летом начисляем
    только за месяц, в котором у группы реально были занятия.
    """
    if not lesson_months:
        return set()
    year, month = (int(x) for x in min(lesson_months).split("-"))
    until_year, until_month = (int(x) for x in until.split("-"))
    out: set = set()
    while (year, month) <= (until_year, until_month):
        period = f"{year:04d}-{month:02d}"
        if month not in _SUMMER_MONTHS or period in lesson_months:
            out.add(period)
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return out


@dataclass
class DebtorRow:
    """Строка экрана «Должники»: долг ученика по месяцам (см. PaymentService.compute_debt_map)."""
    student: Student
    periods: dict[str, int]   # период → ₽, по возрастанию
    total: int
    closed_total: int         # только закрытые (прошедшие) месяцы — идёт в напоминание
    has_parent: bool          # у родителя есть адрес в Telegram или MAX


def build_debtor_rows(
    debt_map: dict[str, dict[str, int]], students_by_id: dict[str, Student], current_period: str,
) -> list[DebtorRow]:
    """Карта долгов → строки по убыванию долга; ученики, которых нет в справочнике, пропускаются."""
    rows: list[DebtorRow] = []
    for sid, periods in debt_map.items():
        student = students_by_id.get(sid)
        if student is None:
            logger.warning("Должник %s не найден в students — пропускаем", sid)
            continue
        rows.append(DebtorRow(
            student=student,
            periods=dict(sorted(periods.items())),
            total=sum(periods.values()),
            closed_total=sum(amt for p, amt in periods.items() if p < current_period),
            has_parent=bool(student.parent_addrs),
        ))
    rows.sort(key=lambda d: d.total, reverse=True)
    return rows


@dataclass(frozen=True)
class PeriodCollection:
    """Сбор оплат за месяц на сводке администратора.

    `paid` — зачтено в счёт начислений: переплата по связке (ученик, педагог) сверх
    начисленного не считается, поэтому `rest` = сумма долгов месяца, как в «Должниках».
    """
    accrued: int = 0
    paid: int = 0

    @property
    def rest(self) -> int:
        return self.accrued - self.paid

    @property
    def percent(self) -> int:
        return round(self.paid * 100 / self.accrued) if self.accrued else 0


def period_collection(ledger: dict[tuple[str, str, str], tuple[int, int]], period: str) -> PeriodCollection:
    """Начислено / зачтено за месяц по карте `PaymentService.compute_ledger_map`."""
    accrued = paid = 0
    for (_sid, _tid, ym), (amount, paid_amount) in ledger.items():
        if ym != period:
            continue
        accrued += amount
        paid += min(paid_amount, amount)
    return PeriodCollection(accrued, paid)


def _collection_by(
    ledger: dict[tuple[str, str, str], tuple[int, int]], period: str, pick,
) -> dict[str, tuple[int, int, int, int]]:
    """Сбор месяца с разбивкой: pick(ключ начисления) → id строки диаграммы или None (не учитывать).
    Значение — (план, собрано, учеников, оплатили полностью); собрано — без переплаты, как `period_collection`."""
    out: dict[str, list[int]] = {}
    for (_sid, key, ym), (amount, paid_amount) in ledger.items():
        rid = pick(key) if ym == period and amount > 0 else None
        if rid is None:
            continue
        row = out.setdefault(rid, [0, 0, 0, 0])
        row[0] += amount
        row[1] += min(paid_amount, amount)
        row[2] += 1
        row[3] += 1 if paid_amount >= amount else 0
    return {rid: (r[0], r[1], r[2], r[3]) for rid, r in out.items()}


def subscription_collection(
    ledger: dict[tuple[str, str, str], tuple[int, int]], period: str,
) -> dict[str, tuple[int, int, int, int]]:
    """Абонементы месяца по группам: group_id → (план, собрано, учеников, оплатили полностью).

    План — начислено по `SUB:{gid}`, собрано — зачтено без переплаты (как `period_collection`), поэтому сумма
    по группам совпадает с абонементной частью плитки сводки. Диаграмма «Абонементы» (решение владельца 11.10.2026).
    """
    return _collection_by(ledger, period, lambda key: key[len(SUBSCRIPTION_KEY_PREFIX):]
                          if key.startswith(SUBSCRIPTION_KEY_PREFIX) else None)


def lesson_collection(
    ledger: dict[tuple[str, str, str], tuple[int, int]], period: str,
) -> dict[str, tuple[int, int, int, int]]:
    """Занятия месяца (групповые по посещению и индивидуальные) по педагогам: teacher_id → (план, собрано,
    учеников, оплатили полностью). Абонементы не входят; прямая оплата педагогу школой не начисляется.
    Диаграмма «Занятия» (решение владельца 11.10.2026)."""
    return _collection_by(ledger, period, lambda key: None if key.startswith(SUBSCRIPTION_KEY_PREFIX) else key)


def teacher_collection(
    ledger: dict[tuple[str, str, str], tuple[int, int]], period: str, teacher_id: str, sub_groups: set[str],
) -> dict[str, tuple[int, int]]:
    """Сбор оплат с родителей за месяц по одному педагогу: ученик → (начислено, зачтено).

    Считаются его занятия (ключ teacher_id) и абонементы групп `sub_groups` (ключи `SUB:{gid}`) —
    групп, где он вёл занятия в этом месяце. Переплата сверх начисления не считается,
    как в `period_collection`, поэтому проценты сходятся с плиткой сводки.
    """
    out: dict[str, tuple[int, int]] = {}
    keys = {teacher_id} | {f"{SUBSCRIPTION_KEY_PREFIX}{g}" for g in sub_groups}
    for (sid, key, ym), (amount, paid_amount) in ledger.items():
        if ym != period or key not in keys or amount <= 0:
            continue
        a, p = out.get(sid, (0, 0))
        out[sid] = (a + amount, p + min(paid_amount, amount))
    return out


def debtors_summary(ledger: dict[tuple[str, str, str], tuple[int, int]], current_period: str) -> tuple[int, int]:
    """Должники за закрытые месяцы (< current_period): (сколько учеников, сумма долга)."""
    per_student: dict[str, int] = {}
    for (sid, _tid, ym), (amount, paid_amount) in ledger.items():
        if ym >= current_period or amount <= paid_amount:
            continue
        per_student[sid] = per_student.get(sid, 0) + amount - paid_amount
    return len(per_student), sum(per_student.values())
