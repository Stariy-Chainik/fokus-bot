"""Полная стоимость урока в зарплате Река при прежнем учёте работы руководителя в прибыли."""
from dataclasses import replace

import pytest

from bot.models.enums import LessonType
from bot.services.billing_service import build_billing_rows, round_month
from bot.services.profit_service import calculate_profit_lesson
from bot.services.salary_service import compute_salary_lines
from bot.services.salary_summary import summarize
from config.settings import settings
from tests.fakes import mk_lesson, mk_student, mk_teacher
from tests.test_admin_api import _call as admin_call
from tests.test_teacher_api import _call as teacher_call, api as teacher_api  # noqa: F401

REKA = "TCH-0001"
ANTON = ("STU-0030", "Зотов Антон")
POLINA = ("STU-0332", "Рычкова Полина")
OTHER = ("STU-OTHER", "Другой ученик")


@pytest.fixture
def reka(monkeypatch):
    monkeypatch.setattr(settings, "owner_teacher_ids", REKA)
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0001:STU-0332:1600:2026-11-09")
    monkeypatch.setattr(settings, "pair_lesson_prices", "TCH-0001:STU-0030:1250:STU-0332:1600:2026-11-09")
    monkeypatch.setattr(settings, "student_discounts", "")
    monkeypatch.setattr(settings, "month_rounding_since", "2026-09")
    return mk_teacher(REKA, "Река Станислав", rate_for_teacher=2500, rate_for_student=2500)


@pytest.mark.parametrize("students", [[POLINA], [ANTON], [POLINA, ANTON], [ANTON, POLINA]])
@pytest.mark.parametrize("minutes", [45, 60, 90])
def test_reka_earns_billed_cost_without_changing_profit(reka, students, minutes):
    ls = mk_lesson("L", reka, "2026-12-14", minutes, students=students)
    billed = sum(r.amount for r in build_billing_rows(ls, reka))
    line, = compute_salary_lines(reka, [ls])
    assert line.amount == billed
    profit = calculate_profit_lesson(ls, reka)
    assert (profit.income, profit.profit, profit.salary, profit.owner_income) == (billed, billed, 0, round(2500 * minutes / 45))


def test_reka_salary_scope_and_transition(reka):
    def earned(ls, teacher=reka):
        return compute_salary_lines(teacher, [ls])[0].amount

    pair = mk_lesson("L", reka, "2026-12-01", 90, students=[ANTON, POLINA])
    assert earned(pair) == 2850  # до 14 декабря доли пары фиксированы за весь урок
    assert earned(replace(pair, date="2026-11-30")) == 5000
    assert earned(replace(pair, student_1_id=None, student_4_id=ANTON[0])) == 2850
    assert earned(replace(pair, student_1_id=None)) == 6400
    for students in ([POLINA, OTHER], [ANTON, OTHER], [ANTON, POLINA, OTHER], [OTHER]):
        assert earned(mk_lesson("L", reka, "2026-12-17", 90, students=students)) == 5000
    assert earned(replace(pair, type=LessonType.GROUP)) == 2 * reka.rate_group
    nazar = mk_teacher("TCH-0007", rate_for_teacher=1900)
    assert earned(replace(pair, teacher_id=nazar.teacher_id), nazar) == 3800


def test_reka_solo_rounding_follows_each_student_bill(reka):
    lessons = [mk_lesson(f"L{day}-{s[0]}", reka, f"2026-12-0{day}", 60, students=[s])
               for day in (1, 2, 3) for s in (POLINA, ANTON)]
    expected = {r.lesson_id: r.amount for r in round_month([r for ls in lessons for r in build_billing_rows(ls, reka)])}
    lines = compute_salary_lines(reka, list(reversed(lessons)))
    assert {ln.lesson_id: ln.amount for ln in lines} == expected
    assert sum(ln.amount for ln in lines) == 12800 + 10000
    standard = mk_lesson("L-OTHER", reka, "2026-12-11", students=[OTHER])
    lessons.append(standard)
    summary = summarize(compute_salary_lines(reka, lessons), {x.lesson_id: x for x in lessons}, reka, {}, {})
    assert sorted((r.count, r.amount) for r in summary) == [(1, 2500), (6, 22800)]


def test_reka_salary_and_profit_in_both_cabinets(teacher_api, reka):  # noqa: F811
    app, dp = teacher_api
    dp["teacher_repo"].items[0] = reka
    dp["student_repo"].items.extend(mk_student(*s) for s in (POLINA, ANTON))
    memberships = dp["student_group_repo"].rows
    memberships.append(replace(memberships[0], student_id=POLINA[0]))
    lessons = [mk_lesson(f"P{day}", reka, f"2026-12-{day:02d}", students=[ANTON, POLINA])
               for day in (4, 7, 8, 14, 15)]
    dp["lesson_repo"].items[:] = lessons
    salary = admin_call(app, "GET", "/api/admin/salaries/TCH-0001?ym=2026-12")[1]
    stats = teacher_call(app, "GET", "/api/teacher/stats?ym=2026-12")[1]
    assert salary["total"] == stats["total"] == 14250
    assert salary["paid"] == 14250 and not dp["payout_repo"].items
    for view in (salary, stats):
        assert [x["amount"] for x in view["lines"]] == [2850] * 5
        assert view["summary"][0]["amount"] == 14250
    unit = admin_call(app, "GET", "/api/admin/profit/unit?key=t:TCH-0001&ym=2026-12")[1]
    assert (unit["income"], unit["profit"], unit["salary"], unit["ownerIncome"]) == (14250, 14250, 0, 12500)
    card = admin_call(app, "GET", "/api/admin/lessons/P14")[1]
    assert card["earned"] == 2850
    assert (card["economy"]["ownerIncome"], card["economy"]["profit"]) == (2500, 2850)
    dp["lesson_repo"].items.extend(mk_lesson(f"S{d}", reka, f"2026-12-{d}", 60, students=[POLINA]) for d in (16, 17))
    student = teacher_call(app, "GET", "/api/teacher/students/STU-0332?ym=2026-12")[1]
    assert [r["earned"] for r in student["lessons"]] == [2850] * 5 + [4267, 4266]
    for call, prefix in ((admin_call, "/api/admin"), (teacher_call, "/api/teacher")):
        day = call(app, "GET", f"{prefix}/lessons?date=2026-12-17")[1]
        assert day["earned"] == day["lessons"][0]["earned"] == 4266
        assert call(app, "GET", f"{prefix}/lessons/S17")[1]["earned"] == 4266
