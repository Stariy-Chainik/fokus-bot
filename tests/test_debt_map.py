"""Тесты PaymentService.compute_debt_map() — сводный расчёт долгов (экран «Должники»).

Правило: долг = начисления (build_billing_rows) минус PAID-оплаты по
(student, teacher, period); наличие счёта роли не играет; amount=0 — абонемент.
"""
import asyncio

from bot.models import Teacher, Lesson, StudentPeriodPayment
from bot.models.enums import LessonType, PaymentStatus
from bot.services.payment_collection import debtors_summary, period_collection
from bot.services.payment_service import PaymentService


def _run(coro):
    return asyncio.run(coro)


class _FakeLessonRepo:
    def __init__(self, lessons):
        self._lessons = lessons

    async def get_all(self):
        return self._lessons


class _FakeTeacherRepo:
    def __init__(self, teachers):
        self._teachers = teachers

    async def get_all(self):
        return self._teachers


class _FakePaymentRepo:
    def __init__(self, payments):
        self._payments = payments

    async def get_all(self):
        return self._payments


def _teacher(tid="TCH-0001", rate_for_student=1000):
    return Teacher(
        teacher_id=tid, tg_id=None, name=f"Педагог {tid}",
        rate_group=800, rate_for_teacher=900, rate_for_student=rate_for_student,
    )


def _lesson(lesson_id, teacher_id, lesson_date, *, s1=None, s2=None,
            lesson_type=LessonType.INDIVIDUAL, duration=45, attendees=None):
    return Lesson(
        lesson_id=lesson_id, teacher_id=teacher_id, teacher_name="—",
        type=lesson_type,
        student_1_id=s1, student_1_name=s1, student_2_id=s2, student_2_name=s2,
        date=lesson_date, duration_min=duration, earned=0,
        recorded_at="", updated_at="", attendees=attendees,
    )


def _payment(student_id, teacher_id, period, status, amount=0):
    return StudentPeriodPayment(
        payment_id="PAY-000001", student_id=student_id, student_name="—",
        period_month=period, total_amount=amount, status=status,
        paid_at=None, confirmed_by_tg_id=None, comment=None,
        created_at="", updated_at="", teacher_id=teacher_id, teacher_name="—",
    )


def _service(lessons, teachers, payments):
    return PaymentService(
        payment_repo=_FakePaymentRepo(payments),
        lesson_repo=_FakeLessonRepo(lessons),
        teacher_repo=_FakeTeacherRepo(teachers),
    )


def test_unpaid_pair_lesson_split_between_students():
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A", s2="STU-B")],
        [_teacher()], [],
    )
    debts = _run(svc.compute_debt_map())
    # base = 1000 × 45/45 = 1000, поровну по 500
    assert debts == {"STU-A": {"2026-05": 500}, "STU-B": {"2026-05": 500}}


def test_paid_period_excluded():
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A")],
        [_teacher()],
        [_payment("STU-A", "TCH-0001", "2026-05", PaymentStatus.PAID, amount=1000)],
    )
    assert _run(svc.compute_debt_map()) == {}


def test_partial_payment_keeps_remainder_as_debt():
    """Накопительный счёт: оплачено 600 из 1000 → долг 400 (оплата после каждого урока)."""
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A")],
        [_teacher()],
        [_payment("STU-A", "TCH-0001", "2026-05", PaymentStatus.PAID, amount=600)],
    )
    assert _run(svc.compute_debt_map()) == {"STU-A": {"2026-05": 400}}


def test_pending_invoice_still_counts_as_debt():
    """PENDING-счёт долг не гасит — важен только PAID."""
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A")],
        [_teacher()],
        [_payment("STU-A", "TCH-0001", "2026-05", PaymentStatus.PENDING)],
    )
    assert _run(svc.compute_debt_map()) == {"STU-A": {"2026-05": 1000}}


def test_group_abonement_amount_zero_not_counted():
    """В PER_VISIT-группе платит только тот, у кого amount>0; amount=0 = абонемент."""
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10",
                 lesson_type=LessonType.GROUP, duration=60,
                 attendees="STU-A:60:700,STU-B:60:0")],
        [_teacher()], [],
    )
    assert _run(svc.compute_debt_map()) == {"STU-A": {"2026-05": 700}}


def test_multi_period_aggregation():
    svc = _service(
        [
            _lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A"),
            _lesson("LES-2", "TCH-0001", "2026-06-11", s1="STU-A"),
            _lesson("LES-3", "TCH-0001", "2026-06-18", s1="STU-A"),
        ],
        [_teacher()], [],
    )
    assert _run(svc.compute_debt_map()) == {
        "STU-A": {"2026-05": 1000, "2026-06": 2000},
    }


def test_paid_one_teacher_keeps_debt_to_another():
    svc = _service(
        [
            _lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A"),
            _lesson("LES-2", "TCH-0002", "2026-05-12", s1="STU-A"),
        ],
        [_teacher("TCH-0001"), _teacher("TCH-0002", rate_for_student=1200)],
        [_payment("STU-A", "TCH-0001", "2026-05", PaymentStatus.PAID, amount=1000)],
    )
    assert _run(svc.compute_debt_map()) == {"STU-A": {"2026-05": 1200}}


def test_lesson_with_unknown_teacher_skipped():
    svc = _service(
        [_lesson("LES-1", "TCH-GONE", "2026-05-10", s1="STU-A")],
        [_teacher("TCH-0001")], [],
    )
    assert _run(svc.compute_debt_map()) == {}


def test_since_period_cuts_older_months():
    """Месяцы до since_period — не долг (до внедрения учёта платили мимо системы)."""
    svc = _service(
        [
            _lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A"),
            _lesson("LES-2", "TCH-0001", "2026-07-01", s1="STU-A"),
        ],
        [_teacher()], [],
    )
    assert _run(svc.compute_debt_map(since_period="2026-07")) == {
        "STU-A": {"2026-07": 1000},
    }


def test_since_period_empty_means_all_time():
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A")],
        [_teacher()], [],
    )
    assert _run(svc.compute_debt_map(since_period=None)) == {"STU-A": {"2026-05": 1000}}


def test_build_debtor_rows_sorts_and_skips_unknown_students(caplog):
    from bot.models import Student
    from bot.services.payment_collection import build_debtor_rows
    students = {
        "STU-1": Student("STU-1", "Иванов", parent_tg_ids=[100]),
        "STU-2": Student("STU-2", "Петров"),
    }
    debt_map = {"STU-2": {"2026-09": 800, "2026-07": 7000}, "STU-1": {"2026-09": 2667}, "STU-404": {"2026-08": 1}}
    with caplog.at_level("WARNING"):
        rows = build_debtor_rows(debt_map, students, "2026-09")
    assert [(r.student.student_id, r.total, r.closed_total, r.has_parent, list(r.periods)) for r in rows] == [
        ("STU-2", 7800, 7000, False, ["2026-07", "2026-09"]),
        ("STU-1", 2667, 0, True, ["2026-09"]),
    ]
    assert "STU-404" in caplog.text
    assert build_debtor_rows({}, students, "2026-09") == []


def test_ledger_map_gives_accrued_and_paid_per_key():
    """Сводка админа читает одну карту: из неё же считаются долги."""
    svc = _service(
        [_lesson("LES-1", "TCH-0001", "2026-05-10", s1="STU-A"), _lesson("LES-2", "TCH-0001", "2026-06-10", s1="STU-A")],
        [_teacher()],
        [_payment("STU-A", "TCH-0001", "2026-05", PaymentStatus.PAID, amount=400)],
    )
    ledger = _run(svc.compute_ledger_map())
    assert ledger == {("STU-A", "TCH-0001", "2026-05"): (1000, 400), ("STU-A", "TCH-0001", "2026-06"): (1000, 0)}
    assert _run(svc.compute_debt_map()) == {"STU-A": {"2026-05": 600, "2026-06": 1000}}


def test_period_collection_caps_overpayment_and_counts_closed_debts():
    ledger = {
        ("STU-A", "TCH-0001", "2026-06"): (1000, 1500),   # переплата: зачтено только 1000
        ("STU-B", "TCH-0001", "2026-06"): (1000, 0),
        ("STU-B", "TCH-0002", "2026-05"): (700, 200),     # закрытый месяц — долг 500
        ("STU-C", "TCH-0001", "2026-04"): (300, 300),     # оплачено — не должник
    }
    c = period_collection(ledger, "2026-06")
    assert (c.accrued, c.paid, c.rest, c.percent) == (2000, 1000, 1000, 50)
    assert period_collection(ledger, "2026-07").percent == 0
    assert debtors_summary(ledger, "2026-06") == (1, 500)
