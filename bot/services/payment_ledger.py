"""Накопительный счёт по педагогу за месяц: начислено − оплачено = к доплате.

Чистые функции без обращения к хранилищу. Оплаты по связке (ученик, педагог, месяц)
складываются; галочка «оплачен» на уроке ставится по порядку дат, пока хватает
оплаченной суммы (любой платёж закрывает самые ранние уроки).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from bot.models import StudentPeriodPayment


@dataclass
class BillAggregate:
    """Начисление ученику за месяц по одному ключу: педагог (занятия) или абонемент группы."""
    name: str
    total: int = 0
    items: list = field(default_factory=list)   # Billing-строки занятий; у абонемента пусто
    subscription: bool = False
    group: bool = False  # подпись — название группы (все занятия групповые), а не педагог


@dataclass
class TeacherLedger:
    teacher_id: str
    name: str
    accrued: int                      # начислено за месяц (сумма занятий / абонемент)
    paid: int                         # сумма подтверждённых оплат
    items: list = field(default_factory=list)       # Billing-строки занятий (для абонемента пусто)
    paid_rows: list = field(default_factory=list)   # StudentPeriodPayment со статусом paid
    pending: Optional[StudentPeriodPayment] = None  # строка-остаток (status pending) или None
    subscription: bool = False
    group: bool = False               # name — название группы, а не педагога

    @property
    def remainder(self) -> int:
        return max(self.accrued - self.paid, 0)

    @property
    def overpaid(self) -> int:
        return max(self.paid - self.accrued, 0)

    @property
    def fully_paid(self) -> bool:
        return self.accrued > 0 and self.remainder == 0

    @property
    def pending_pid(self) -> int:
        """Числовая часть PAY-id строки-остатка (для коротких callback), 0 если нет."""
        if self.pending is None:
            return 0
        try:
            return int(self.pending.payment_id.split("-")[-1])
        except (ValueError, AttributeError):
            return 0


def lesson_paid_marks(amounts: list[int], paid: int, linked: list[bool] | None = None) -> list[bool]:
    """Отметки оплаты занятий в порядке дат.

    linked — занятия, прямо указанные в оплате (плательщик выбрал именно их): они
    оплачены всегда, их суммы вычитаются из оплаты. Остальные закрываются накопительно
    с самых ранних — как было до появления выбора занятий.
    """
    linked = linked or [False] * len(amounts)
    left = paid - sum(a for a, ok in zip(amounts, linked, strict=False) if ok)
    marks: list[bool] = []
    cumulative = 0
    for amount, is_linked in zip(amounts, linked, strict=False):
        if is_linked:
            marks.append(True)
            continue
        cumulative += amount
        marks.append(cumulative <= left)
    return marks


_TS_RE = None


def norm_ts(value) -> str:
    """«2026-10-02 8:22:44» → «2026-10-02 08:22:44»: в листах встречается час без нуля, а строки сравниваются."""
    import re
    global _TS_RE
    if _TS_RE is None:
        _TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?")
    m = _TS_RE.match(str(value or "").strip())
    if not m:
        return ""
    day, hh, mm, ss = m.groups()
    return f"{day} {int(hh or 0):02d}:{mm or '00'}:{ss or '00'}"


def pin_unlinked_rows(items: list, paid_rows: list, recorded_at: dict) -> dict[str, list[str]]:
    """Какие занятия закрыла каждая оплата без явного списка занятий — на момент оплаты.

    Решение владельца 24.10.2026 (случай Звырлифус Бианки): оплаченное занятие остаётся оплаченным навсегда.
    Раньше незакреплённые оплаты закрывали занятия «с самых ранних» при каждом показе, и занятие, внесённое
    педагогом задним числом, забирало деньги у уже оплаченного. Теперь оплаты идут по времени `paid_at`, каждая
    закрывает самые ранние неоплаченные занятия, которые к моменту оплаты уже были записаны (`recorded_at` ≤
    `paid_at`), и результат пишется в `lesson_ids` строки — дальше это обычная явная привязка.
    Возвращает {payment_id: [lesson_id, …]} только для строк, которые что-то закрыли целиком."""
    ordered = sorted((b for b in items if b.amount > 0), key=lambda b: (b.date, b.lesson_id))
    amounts = {b.lesson_id: b.amount for b in ordered}
    rows = sorted((p for p in paid_rows if getattr(p.status, "value", p.status) == "paid"),
                  key=lambda p: (norm_ts(p.paid_at), p.payment_id))
    covered = {i for p in rows for i in p.lesson_id_list if i in amounts}
    credit, out = 0, {}
    for p in rows:
        if p.lesson_id_list:                       # уже привязана — излишек (или нехватка) идёт в общий зачёт
            credit += int(p.total_amount) - sum(amounts.get(i, 0) for i in p.lesson_id_list if i in amounts)
            continue
        credit += int(p.total_amount)
        paid_at, new = norm_ts(p.paid_at), []
        for b in ordered:
            if b.lesson_id in covered:
                continue
            rec = norm_ts(recorded_at.get(b.lesson_id, ""))
            if rec and paid_at and rec > paid_at:  # занятия ещё не было — эта оплата не за него
                continue
            if credit < b.amount:
                break
            new.append(b.lesson_id)
            covered.add(b.lesson_id)
            credit -= b.amount
        if new:
            out[p.payment_id] = new
    return out


def linked_ids(paid_rows) -> set[str]:
    """Занятия, прямо закрытые оплатами одного начисления (paid-строки TeacherLedger)."""
    return {i for p in paid_rows for i in getattr(p, "lesson_id_list", [])}


def paid_lesson_ids(rows) -> dict[str, set[str]]:
    """teacher_id → занятия, прямо закрытые оплатами (колонка lesson_ids у paid-строк)."""
    out: dict[str, set[str]] = {}
    for p in rows:
        status = getattr(p.status, "value", p.status)
        ids = getattr(p, "lesson_id_list", None)
        if status == "paid" and ids:
            out.setdefault(p.teacher_id, set()).update(ids)
    return out


def paid_sums(rows) -> dict[str, int]:
    """teacher_id → сумма оплаченных строк (status paid)."""
    out: dict[str, int] = {}
    for p in rows:
        status = getattr(p.status, "value", p.status)
        if status == "paid":
            out[p.teacher_id] = out.get(p.teacher_id, 0) + int(p.total_amount)
    return out


def ledger_totals(ledgers: dict) -> tuple[int, int, int]:
    """(начислено, оплачено, к доплате) по всем педагогам."""
    accrued = sum(ledger.accrued for ledger in ledgers.values())
    paid = sum(ledger.paid for ledger in ledgers.values())
    remainder = sum(ledger.remainder for ledger in ledgers.values())
    return accrued, paid, remainder


def lesson_marks(items: list, paid: int, linked_ids: set | None = None) -> list[dict]:
    """Занятия педагога за месяц с отметкой оплаты: [{lesson_id, date, duration_min, amount, paid}].

    Порядок — по дате. Занятия из linked_ids (их выбрал плательщик) отмечены явно,
    остальные закрываются накопительно с самых ранних.
    """
    ordered = sorted(items, key=lambda b: (b.date, b.lesson_id))
    linked = [b.lesson_id in (linked_ids or set()) for b in ordered]
    marks = lesson_paid_marks([b.amount for b in ordered], paid, linked)
    return [
        {"lesson_id": b.lesson_id, "date": b.date, "duration_min": b.duration_min,
         "amount": b.amount, "lesson_type": b.lesson_type, "paid": ok}
        for b, ok in zip(ordered, marks, strict=False)
    ]


@dataclass(frozen=True)
class LessonPaymentMark:
    amount: int   # доля ученика в занятии (0 — не тарифицируется: абонемент / NONE)
    paid: bool    # закрыто накопительными оплатами месяца по этому педагогу


@dataclass
class StudentMonthLessons:
    """Занятия ученика за месяц (по дате) и отметка оплаты каждого — экран «Занятия» родителя."""
    lessons: list
    marks: dict[str, LessonPaymentMark] = field(default_factory=dict)
    sponsored_lessons: list = field(default_factory=list)

    @property
    def billing_lessons(self) -> list:
        return self.lessons + self.sponsored_lessons

    def mark(self, lesson_id: str) -> LessonPaymentMark:
        return self.marks.get(lesson_id, LessonPaymentMark(0, False))


def mark_student_lessons(
    student_id: str, month_lessons: list, teachers_by_id: dict, payment_rows: list,
    sponsored_lessons: list | None = None,
) -> StudentMonthLessons:
    """Доля ученика в каждом занятии (build_billing_rows) и накопительная отметка оплаты.

    Оплаты месяца складываются по педагогу; занятия педагога идут по дате, галочка
    ставится, пока хватает оплаченной суммы (любой платёж закрывает самые ранние уроки).
    Занятие педагога, которого нет в справочнике, суммы не получает.
    """
    from bot.services.billing_service import build_billing_rows, round_month, rows_for_payers

    ordered = sorted(month_lessons, key=lambda ls: ls.date)
    billing_lessons = ordered + (sponsored_lessons or [])
    paid_by = paid_sums(payment_rows)
    linked_by = paid_lesson_ids(payment_rows)
    amounts: dict[str, int] = {}
    rows = []
    for ls in billing_lessons:
        teacher = teachers_by_id.get(ls.teacher_id)
        if teacher:
            amounts[ls.lesson_id] = 0
            rows.extend(build_billing_rows(ls, teacher))
    for row in rows_for_payers(round_month(rows)):
        if row.student_id == student_id:
            amounts[row.lesson_id] += row.amount
    by_teacher: dict[str, list] = {}
    for ls in billing_lessons:
        if amounts.get(ls.lesson_id, 0) > 0:
            by_teacher.setdefault(ls.teacher_id, []).append(ls)
    paid_mark: dict[str, bool] = {}
    for teacher_id, group in by_teacher.items():
        chrono = sorted(group, key=lambda x: (x.date, x.lesson_id))
        linked = [x.lesson_id in linked_by.get(teacher_id, set()) for x in chrono]
        marks = lesson_paid_marks([amounts[x.lesson_id] for x in chrono], paid_by.get(teacher_id, 0), linked)
        for ls, ok in zip(chrono, marks, strict=False):
            paid_mark[ls.lesson_id] = ok
    return StudentMonthLessons(
        lessons=ordered,
        marks={ls.lesson_id: LessonPaymentMark(amounts.get(ls.lesson_id, 0), paid_mark.get(ls.lesson_id, False))
               for ls in billing_lessons},
        sponsored_lessons=sponsored_lessons or [],
    )


@dataclass(frozen=True)
class DirectPayLesson:
    lesson_id: str
    date: str
    duration_min: int
    amount: int


@dataclass(frozen=True)
class DirectPayRow:
    """Занятия педагога с прямой оплатой (DIRECT_PAY_TEACHER_IDS) за месяц.

    Школа их не начисляет: в счёте они показаны отдельно, чтобы родитель видел
    сумму, но в «К оплате» не входят — эти деньги идут педагогу лично.
    """
    teacher_id: str
    name: str
    total: int
    lessons: list


def direct_pay_rows(student_id: str, month_lessons: list, teachers_by_id: dict) -> list:
    """Строки прямой оплаты за месяц — по педагогу, занятия по дате.

    Одна точка расчёта для всех фронтов: бот, MAX и кабинет показывают одни суммы.
    """
    from config.settings import settings
    from bot.models.enums import LessonType
    from bot.services.billing_service import build_billing_rows, rows_for_payers

    direct_ids = settings.direct_pay_teacher_id_set
    if not direct_ids:
        return []
    by_teacher: dict[str, list] = {}
    for ls in sorted(month_lessons, key=lambda x: (x.date, x.lesson_id)):
        teacher = teachers_by_id.get(ls.teacher_id)
        if ls.type != LessonType.INDIVIDUAL or ls.teacher_id not in direct_ids or teacher is None:
            continue
        shares = [row.amount for row in rows_for_payers(build_billing_rows(ls, teacher, include_direct=True))
                  if row.student_id == student_id]
        if not shares:
            continue
        by_teacher.setdefault(ls.teacher_id, []).append(
            DirectPayLesson(ls.lesson_id, ls.date, ls.duration_min, sum(shares)))
    return [
        DirectPayRow(tid, teachers_by_id[tid].name, sum(item.amount for item in items), items)
        for tid, items in by_teacher.items()
    ]
