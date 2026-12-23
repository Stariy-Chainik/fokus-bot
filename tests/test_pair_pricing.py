"""Согласованные доли пары: цена урока, аренда и прямая оплата не смешиваются со сбором школы."""
from dataclasses import replace

import pytest

from bot.models.enums import LessonType
from bot.services.billing_service import build_billing_rows, round_month
from bot.services.payment_ledger import direct_pay_rows
from bot.services.profit_service import calculate_profit_lesson, lesson_rent
from config.settings import settings
from tests.test_billing_service import _lesson, _teacher


@pytest.fixture
def agreement(monkeypatch):
    monkeypatch.setattr(settings, "pair_lesson_prices", "TCH-0001:STU-1:1000:STU-2:1600:2026-11-09:800")
    return _lesson(date="2026-11-14", duration_min=90, student_1_id="STU-1", student_1_name="А",
                   student_2_id="STU-2", student_2_name="Б")


@pytest.mark.parametrize("minutes", [45, 60, 90])
def test_agreed_shares_are_for_whole_lesson_and_follow_student_not_slot(agreement, minutes, monkeypatch):
    monkeypatch.setattr(settings, "student_discounts", "STU-1:10")
    ls = replace(agreement, duration_min=minutes, student_1_id="STU-2", student_2_id="STU-1")
    rows = round_month(build_billing_rows(ls, _teacher()))
    assert {r.student_id: r.amount for r in rows} == {"STU-1": 1000, "STU-2": 1600}


@pytest.mark.parametrize("changes", [
    {"date": "2026-11-08"}, {"student_2_id": "STU-3"}, {"student_2_id": None},
    {"student_3_id": "STU-3"}, {"teacher_id": "TCH-other"},
])
def test_other_lessons_keep_standard_pricing(agreement, changes):
    ls = replace(agreement, **changes)
    assert sum(r.amount for r in build_billing_rows(ls, _teacher())) == 1800


def test_direct_lesson_has_one_flat_rent_and_teacher_keeps_remainder(agreement, monkeypatch):
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    monkeypatch.setattr(settings, "hall_rent_since_period", "2026-11")
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0001:500")
    teacher = _teacher()
    assert build_billing_rows(agreement, teacher) == []
    assert lesson_rent(agreement) == 800          # за 90 минут один раз, не 1600
    gross = sum(r.amount for r in build_billing_rows(agreement, teacher, include_direct=True))
    assert gross == 2600 and gross - lesson_rent(agreement) == 1800
    profit = calculate_profit_lesson(agreement, teacher)
    assert profit is not None and (profit.income, profit.salary, profit.rent) == (800, 0, 800)
    assert lesson_rent(replace(agreement, type=LessonType.GROUP)) == 0


def test_direct_costs_have_no_parent_payment_status(agreement, monkeypatch):
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    lessons = [agreement, replace(agreement, lesson_id="LES-000002")]
    teachers = {"TCH-0001": _teacher()}
    polina = [x for row in direct_pay_rows("STU-2", lessons, teachers) for x in row.lessons]
    anton = [x for row in direct_pay_rows("STU-1", lessons, teachers) for x in row.lessons]
    assert [x.amount for x in polina] == [1600, 1600]
    assert [x.amount for x in anton] == [1000, 1000]
    assert all(not hasattr(x, "paid") for x in polina + anton)


def test_latest_valid_agreement_and_reka_distribution(agreement, monkeypatch):
    monkeypatch.setattr(settings, "pair_lesson_prices", ",".join([
        "TCH-0001:STU-1:1250:STU-2:1750:2026-11-09",
        "TCH-0001:STU-1:1:STU-2:2:2026-12-01",
        "TCH-0001:STU-1:1:STU-2:2:bad-date",
        "TCH-0001:STU-1:1:STU-2:2:2026-11-10:999",
    ]))
    assert [r.amount for r in build_billing_rows(agreement, _teacher())] == [1250, 1750]


@pytest.mark.parametrize("minutes", [45, 60, 90])
@pytest.mark.parametrize("paired", [True, False])
def test_personal_whole_lesson_price_keeps_partner_price_and_ignores_minutes(agreement, monkeypatch, minutes, paired):
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0001:STU-2:1600:2026-11-09")
    monkeypatch.setattr(settings, "student_discounts", "STU-2:10")
    lesson = replace(agreement, duration_min=minutes)
    if not paired:
        lesson = replace(lesson, student_1_id="STU-2", student_2_id=None)
    rows = round_month(build_billing_rows(lesson, _teacher()))
    amounts = {r.student_id: r.amount for r in rows}
    assert amounts["STU-2"] == 1600
    if paired:
        assert amounts["STU-1"] == 1000


def test_personal_flat_price_does_not_change_past_or_group_lessons(agreement, monkeypatch):
    monkeypatch.setattr(settings, "pair_lesson_prices", "")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0001:STU-2:1600:2026-11-09")
    before = replace(agreement, date="2026-11-08")
    assert [r.amount for r in build_billing_rows(before, _teacher())] == [900, 900]
    group = replace(agreement, type=LessonType.GROUP, attendees="STU-2:60:800")
    assert [r.amount for r in build_billing_rows(group, _teacher())] == [800]


def test_personal_direct_price_keeps_school_billing_empty_and_rent_unchanged(agreement, monkeypatch):
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    monkeypatch.setattr(settings, "hall_rent_since_period", "2026-11")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0001:STU-2:1600:2026-11-09")
    teacher = _teacher()
    assert build_billing_rows(agreement, teacher) == []
    assert {r.student_id: r.amount for r in build_billing_rows(agreement, teacher, include_direct=True)} == {
        "STU-1": 1000, "STU-2": 1600}
    assert lesson_rent(agreement) == 800


@pytest.mark.parametrize("teacher_id, teacher_rate, student_rate, anton_share", [
    ("TCH-0001", 2500, 2500, 1250),
    ("TCH-0007", 1900, 2600, 1300),
])
def test_polina_solo_at_reka_and_khusnutdinov_from_december(monkeypatch, teacher_id, teacher_rate, student_rate, anton_share):
    teacher = replace(_teacher(rate_for_teacher=teacher_rate, rate_for_student=student_rate), teacher_id=teacher_id)
    polina, anton = "STU-0332", "STU-0030"
    monkeypatch.setattr(settings, "student_lesson_prices", f"{teacher_id}:{polina}:1600:2026-11-09")
    monkeypatch.setattr(settings, "pair_lesson_prices", f"{teacher_id}:{anton}:{anton_share}:{polina}:1600:2026-11-09")
    monkeypatch.setattr(settings, "owner_teacher_ids", "TCH-0001")
    monkeypatch.setattr(settings, "student_discounts", "")
    monkeypatch.setattr(settings, "month_rounding_since", "2026-09")
    solo = _lesson(date="2026-12-01", teacher_id=teacher.teacher_id, duration_min=90, student_1_id=polina)

    def amounts(ls):
        return [r.amount for r in build_billing_rows(ls, teacher)]

    for mins, price in [(45, 3200), (60, 4267), (90, 6400)]:
        lesson = replace(solo, duration_min=mins)
        assert amounts(lesson) == [price]
        assert amounts(replace(lesson, date="2026-11-30")) == [1600]
        profit = calculate_profit_lesson(lesson, teacher)
        assert (profit.income, profit.rent) == (price, 0)
        earned = round(teacher_rate * mins / 45)
        assert (profit.salary, profit.owner_income) == ((0, earned) if teacher_id == "TCH-0001" else (earned, 0))
    assert amounts(replace(solo, student_1_id=None, student_4_id=polina)) == [6400]
    assert amounts(replace(solo, student_1_id=anton)) == [2 * student_rate]
    assert amounts(replace(solo, student_2_id=anton)) == [1600, anton_share]
    assert amounts(replace(solo, student_2_id="STU-OTHER")) == [1600, student_rate]
    assert amounts(replace(solo, type=LessonType.GROUP, attendees=f"{polina}:90:900")) == [900]
    rows = [build_billing_rows(replace(solo, date=f"2026-12-0{d}", lesson_id=f"L{d}", duration_min=60), teacher)[0]
            for d in (1, 2, 3)]
    assert [r.amount for r in round_month(rows)] == [4267, 4266, 4267]


@pytest.mark.parametrize("teacher_id, rate", [("TCH-0001", 2500), ("TCH-0007", 2600)])
def test_polina_with_another_partner_at_reka_and_khusnutdinov(monkeypatch, teacher_id, rate):
    teacher = replace(_teacher(rate_for_student=rate), teacher_id=teacher_id)
    polina, other = "STU-0332", "STU-OTHER"
    monkeypatch.setattr(settings, "student_lesson_prices", f"{teacher_id}:{polina}:1600:2026-11-09")
    monkeypatch.setattr(settings, "student_discounts", f"{polina}:10,{other}:10")
    pair = _lesson(date="2026-12-14", teacher_id=teacher_id, student_1_id=polina, student_2_id=other)

    def amounts(ls):
        return {r.student_id: r.amount for r in round_month(build_billing_rows(ls, teacher))}

    for mins, share in [(45, 1600), (60, 2133), (90, 3200)]:
        lesson = replace(pair, duration_min=mins)
        for ls in (lesson, replace(lesson, student_1_id=other, student_2_id=polina)):
            before = amounts(replace(ls, date="2026-12-13"))
            assert before[polina] == 1600
            assert amounts(ls) == {polina: share, other: before[other]}
            profit = calculate_profit_lesson(ls, teacher)
            assert (profit.income, profit.rent) == (share + before[other], 0)

    long_lesson = replace(pair, duration_min=90)
    assert amounts(replace(long_lesson, student_3_id="STU-THIRD"))[polina] == 1600
    assert amounts(replace(long_lesson, student_2_id=None))[polina] == 6400
    monkeypatch.setattr(settings, "student_lesson_prices", settings.student_lesson_prices
                        + f",{teacher_id}:{other}:1750:2026-11-09")
    assert amounts(replace(long_lesson, student_1_id=None, student_4_id=polina)) == {polina: 3200, other: 1750}


def test_kletsova_polina_rent_and_shares_by_lesson_composition(monkeypatch):
    teacher = replace(_teacher(rate_for_student=2000), teacher_id="TCH-0002")
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", teacher.teacher_id)
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0002:500")
    monkeypatch.setattr(settings, "pair_lesson_prices", "TCH-0002:STU-0030:1000:STU-0332:1600:2026-11-09:800")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0002:STU-0332:1600:2026-11-09")
    pair = _lesson(date="2026-12-01", teacher_id=teacher.teacher_id, duration_min=90,
                   student_1_id="STU-0332", student_2_id="STU-0030")

    def amounts(ls):
        return [r.amount for r in build_billing_rows(ls, teacher, include_direct=True)], lesson_rent(ls)

    assert amounts(pair) == ([3200, 2000], 1600)
    assert amounts(replace(pair, date="2026-11-30")) == ([1600, 1000], 800)
    assert amounts(replace(pair, student_2_id=None)) == ([6400], 1600)
    other = replace(pair, student_2_id="STU-OTHER")
    assert amounts(other) == ([3200, 2000], 1600)
    assert amounts(replace(other, date="2026-11-30")) == ([1600, 2000], 1000)
    assert amounts(replace(other, duration_min=61)) == ([2169, 1355], 1600)
    assert amounts(replace(other, duration_min=121)) == ([4302, 2689], 2400)
    assert amounts(replace(other, student_1_id=None, student_4_id="STU-0332")) == ([2000, 3200], 1600)
    assert amounts(replace(pair, student_3_id="STU-OTHER")) == ([1600, 1333, 1333], 1000)
    monkeypatch.setattr(settings, "student_lesson_prices", settings.student_lesson_prices
                        + ",TCH-0002:STU-OTHER:1750:2026-12-01,TCH-0001:STU-0332:1600:2026-11-09")
    assert amounts(other) == ([3200, 1750], 1600)
    elsewhere = replace(other, teacher_id="TCH-0001")
    assert [r.amount for r in build_billing_rows(elsewhere, _teacher(rate_for_student=2000))] == [1600, 2000]


@pytest.mark.parametrize("teacher_id, base, start, previous_day, expected", [
    ("TCH-0001", 1250, "2026-12-14", "2026-12-13", [(1250, 1600), (1667, 2133), (2500, 3200)]),
    ("TCH-0002", 1000, "2026-12-01", "2026-11-30", [(1000, 1600), (1333, 2133), (2000, 3200)]),
    ("TCH-0007", 1300, "2026-12-14", "2026-12-13", [(1300, 1600), (1733, 2133), (2600, 3200)]),
])
def test_anton_polina_pair_new_tariff_keeps_history_and_solo(monkeypatch, teacher_id, base, start, previous_day, expected):
    anton, polina = "STU-0030", "STU-0332"
    rent = ":800" if teacher_id == "TCH-0002" else ""
    monkeypatch.setattr(settings, "pair_lesson_prices", f"{teacher_id}:{anton}:{base}:{polina}:1600:2026-11-09{rent}")
    monkeypatch.setattr(settings, "student_lesson_prices", f"{teacher_id}:{polina}:1600:2026-11-09")
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0002")
    lesson = _lesson(date=start, teacher_id=teacher_id, student_1_id=polina, student_2_id=anton)
    teacher = replace(_teacher(), teacher_id=teacher_id)

    for minutes, (anton_amount, polina_amount) in zip((45, 60, 90), expected, strict=True):
        pair = replace(lesson, duration_min=minutes)
        rows = build_billing_rows(pair, teacher, include_direct=True)
        assert {r.student_id: r.amount for r in rows} == {anton: anton_amount, polina: polina_amount}
        expected_rent = 1600 if minutes == 90 else 800
        assert lesson_rent(pair) == (expected_rent if rent else 0)
        if rent:
            assert build_billing_rows(pair, teacher) == []

    previous = replace(lesson, date=previous_day, duration_min=90)
    assert [r.amount for r in build_billing_rows(previous, teacher, include_direct=True)] == [1600, base]
    assert lesson_rent(previous) == (800 if rent else 0)
    solo = replace(lesson, student_2_id=None, duration_min=60)
    assert [r.amount for r in build_billing_rows(solo, teacher, include_direct=True)] == [4267]


@pytest.fixture
def pair_rates(monkeypatch):
    """Ходаков не платит, Ткач — 1100 ₽ за 45 мин: школе 600, педагогу 500 (решение владельца 23.12.2026)."""
    monkeypatch.setattr(settings, "pair_lesson_rates", "TCH-0001:STU-1:0:STU-2:1100:2026-12-25:500")
    monkeypatch.setattr(settings, "pair_lesson_prices", "")
    return _lesson(date="2026-12-25", duration_min=45, student_1_id="STU-1", student_1_name="А",
                   student_2_id="STU-2", student_2_name="Б")


@pytest.mark.parametrize("minutes,paid,salary", [(45, 1100, 500), (90, 2200, 1000), (60, 1467, 667)])
def test_pair_rates_free_partner_and_fixed_teacher_pay(pair_rates, monkeypatch, minutes, paid, salary):
    from bot.services.salary_service import compute_salary_lines
    from bot.services.salary_summary import summarize
    monkeypatch.setattr(settings, "student_discounts", "STU-2:10")
    ls = replace(pair_rates, duration_min=minutes, student_1_id="STU-2", student_2_id="STU-1")
    teacher = _teacher(rate_for_teacher=1400, rate_for_student=2200)
    rows = round_month(build_billing_rows(ls, teacher))
    assert {r.student_id: r.amount for r in rows} == {"STU-2": paid}      # у Ходакова строки нет
    lines = compute_salary_lines(teacher, [ls])
    assert [ln.amount for ln in lines] == [salary]
    profit = calculate_profit_lesson(ls, teacher)
    assert profit is not None and (profit.income, profit.salary) == (paid, salary)
    [row] = summarize(lines, {ls.lesson_id: ls}, teacher, {}, {})
    assert row.amount == salary and "по договорённости" in row.rule


@pytest.mark.parametrize("changes", [
    {"date": "2026-12-24"}, {"student_2_id": "STU-3"}, {"student_2_id": None},
    {"student_3_id": "STU-3"}, {"teacher_id": "TCH-other"}, {"type": LessonType.GROUP},
])
def test_pair_rates_do_not_touch_other_lessons(pair_rates, changes):
    from bot.services.salary_service import compute_salary_lines
    teacher = _teacher(rate_for_teacher=1400, rate_for_student=2200)
    ls = replace(pair_rates, **changes)
    if ls.type == LessonType.INDIVIDUAL:
        assert sum(r.amount for r in build_billing_rows(ls, teacher)) == 2200
        assert [ln.amount for ln in compute_salary_lines(teacher, [ls])] == [1400]


def test_pair_rates_setting_is_validated(monkeypatch):
    monkeypatch.setattr(settings, "pair_lesson_rates", "TCH-1:STU-1:0:STU-2:1100:2026-12-25")
    assert any("PAIR_LESSON_RATES" in e for e in settings.validate_dsl())
