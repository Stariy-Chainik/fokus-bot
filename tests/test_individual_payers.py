"""Индивидуальные оплачивает другой ученик, включая занятия без совместного посещения."""
import pytest

from bot.models.enums import LessonType, PaymentStatus
from bot.services.payment_service import PaymentService
from config.settings import IndividualLessonPayer, settings
from tests.fakes import ByIdRepo, LessonRepoFake, PaymentRepoFake, mk_lesson, mk_payment, mk_student, mk_teacher, run

STUDENT = "STU-9001"
PAYER = "STU-9002"
OTHER = "STU-0003"
MONTH = "2026-11"


@pytest.fixture
def school(monkeypatch):
    monkeypatch.setattr(settings, "individual_lesson_payers", {
        STUDENT: IndividualLessonPayer(payer_id=PAYER, since=MONTH),
    })
    monkeypatch.setattr(settings, "month_rounding_since", MONTH)
    teacher = mk_teacher(rate_for_student=2000)

    def individual(lid, date, *ids, duration=45):
        return mk_lesson(lid, teacher, date, duration, students=[(sid, sid) for sid in ids])

    lessons = [
        individual("old", "2026-10-31", STUDENT),
        individual("solo1", "2026-11-01", STUDENT, duration=60),
        individual("own", "2026-11-02", PAYER, duration=60),
        individual("solo2", "2026-11-03", STUDENT, duration=60),
        individual("solo3", "2026-11-04", STUDENT, duration=60),
        individual("pair", "2026-11-05", STUDENT, PAYER),
        individual("other", "2026-11-06", STUDENT, OTHER),
        mk_lesson("group", teacher, "2026-11-07", lesson_type=LessonType.GROUP,
                  group_id="GRP-1", attendees=f"{STUDENT}:45:700"),
    ]
    payments = PaymentRepoFake()
    svc = PaymentService(payments, LessonRepoFake(lessons), ByIdRepo([teacher], "teacher_id"))
    return svc, teacher.teacher_id, payments


def test_ledger_rounds_per_participant_and_bills_each_lesson_once(school):
    svc, tid, _ = school
    items = run(svc.compute_bills_for_student_period(PAYER, MONTH))[tid].items
    assert len(items) == 6
    assert {item.lesson_id: item.amount for item in items} == {
        "solo1": 2667, "solo2": 2666, "solo3": 2667, "own": 2667, "pair": 2000, "other": 1000,
    }
    assert all(item.student_id == PAYER for item in items)
    assert run(svc.compute_bills_for_student_period(STUDENT, "2026-10"))[tid].total == 2000
    assert run(svc.compute_bills_for_student_period(PAYER, "2026-10")) == {}
    ledger = run(svc.compute_ledger_map())
    for sid, expected in ((PAYER, 13667), (STUDENT, 700), (OTHER, 1000)):
        assert run(svc.compute_bills_for_student_period(sid, MONTH))[tid].total == expected
        assert ledger[sid, tid, MONTH] == (expected, 0)


def test_payment_for_sponsored_solo_and_pair_uses_payer_and_keeps_attendance(school):
    svc, tid, payments = school
    payer = mk_student(PAYER)
    # Явно выбран совместный урок. Отдельная оплата без выбора закрывает первое соло ученика.
    credited, _ = run(svc.record_payment(PAYER, payer.name, MONTH, 2000, 1, [tid], lesson_ids=["pair"]))
    assert credited == 2000
    pay = mk_payment("PAY-0010", PAYER, MONTH, tid, 2667, PaymentStatus.PAID, paid_at="2026-11-02 09:00:00")
    payments.rows.append(pay)
    assert run(svc.pin_paid_lessons(PAYER, MONTH)) == 1
    assert pay.lesson_id_list == ["solo1"]
    marks, ledger = run(svc.teacher_lesson_marks(payer, MONTH, tid))
    assert {m["lesson_id"] for m in marks if m["paid"]} == {"solo1", "pair"}
    assert ledger.remainder == 9000
    assert run(svc.compute_ledger_map())[PAYER, tid, MONTH] == (13667, 4667)
    attendance = run(svc.student_lesson_marks(PAYER, MONTH))
    assert {ls.lesson_id for ls in attendance.lessons} == {"own", "pair"}
    assert attendance.mark("solo1").paid and attendance.mark("pair").paid
    student = run(svc.student_lesson_marks(STUDENT, MONTH))
    assert student.mark("solo1").amount == student.mark("pair").amount == 0
    assert student.mark("group").amount == 700


def test_direct_teacher_and_personal_price(school, monkeypatch):
    from bot.api.teacher import _direct_summary
    svc, tid, _ = school
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", tid)
    monkeypatch.setattr(settings, "student_lesson_prices", f"{tid}:{STUDENT}:500:2026-11-01")
    rows = run(svc.direct_pay_rows(PAYER, MONTH))
    assert len(rows) == 1
    costs = {ls.lesson_id: ls.amount for ls in rows[0].lessons}
    assert costs == {"solo1": 500, "own": 2667, "solo2": 500, "solo3": 500, "pair": 1500, "other": 500}
    assert run(svc.direct_pay_rows(STUDENT, MONTH)) == []
    assert run(svc.compute_bills_for_student_period(PAYER, MONTH)) == {}
    assert run(svc.compute_bills_for_student_period(STUDENT, MONTH))[tid].total == 700
    teacher = run(svc._teacher_repo.get_by_id(tid))
    lessons = run(svc._lesson_repo.get_by_teacher_and_period(tid, MONTH))
    summary = _direct_summary(lessons, teacher, {})
    amounts = {student["id"]: student["amount"] for student in summary["students"]}
    assert amounts[PAYER] == sum(costs.values())
    assert amounts.get(STUDENT, 0) == 0


def test_subscription_starts_in_december_and_stays_with_student(school):
    from tests.test_subscription_billing import _group_lesson, _override, _service, _sub_group
    gid = "GRP-0001"
    svc = _service([_group_lesson("sub", gid, "2026-11-01")], [_sub_group(price=7000)],
                   [(STUDENT, gid)], overrides=[_override(gid, MONTH, STUDENT, 0)])
    assert run(svc.compute_bills_for_student_period(STUDENT, MONTH)) == {}
    assert run(svc.compute_bills_for_student_period(STUDENT, "2026-12"))["SUB:" + gid].total == 7000
    assert run(svc.compute_bills_for_student_period(PAYER, "2026-12")) == {}


def test_individual_recorded_through_revenue_share_group(school, monkeypatch):
    svc, tid, _ = school
    monkeypatch.setattr(settings, "revenue_share_groups", "GRP-1:50")
    items = run(svc.compute_bills_for_student_period(PAYER, MONTH))[tid].items
    assert [(b.lesson_type, b.amount) for b in items if b.lesson_id == "group"] == [("individual", 700)]
    assert run(svc.compute_bills_for_student_period(STUDENT, MONTH)) == {}
