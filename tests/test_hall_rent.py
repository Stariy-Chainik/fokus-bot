"""Аренда зала помесячно (решение владельца 27.10.2026): педагог с прямой оплатой (Клецова) перечисляет школе
аренду за индивидуальные одной суммой в конце месяца, школа платит ему зарплату за группы — две цифры рядом.
Ставка у отдельных учеников своя (HALL_RENT_STUDENT_RATES); с месяца HALL_RENT_SETTLE_SINCE_PERIOD —
статус «получена», кнопка у администратора, напоминание педагогу за прошлый месяц."""
import asyncio

import pytest

from bot.api.teacher import direct_amount
from bot.services import hall_rent
from bot.services.billing_service import build_billing_rows
from bot.services.payment_ledger import direct_pay_rows
from config.settings import Settings, settings
from tests.fakes import mk_lesson, mk_student, mk_teacher
from tests.test_admin_api import ADMIN_TG, YM, _call as admin_call, api as admin_api  # noqa: F401
from tests.test_teacher_api import _call as teacher_call, api as teacher_api  # noqa: F401


def _direct(monkeypatch, since=YM):
    """TCH-0001 — прямая оплата: аренда 500 за час, с Петровой (STU-0002) — 800; учёт с месяца `since`."""
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0001:500")
    monkeypatch.setattr(settings, "hall_rent_student_rates", "TCH-0001:STU-0002:800")
    monkeypatch.setattr(settings, "hall_rent_settle_since_period", since)


def _add_petrova_lesson(dp, day=20, duration=90):
    teacher = dp["teacher_repo"].items[0]
    dp["lesson_repo"].items.append(mk_lesson("LES-P", teacher, f"{YM}-{day:02d}", duration=duration,
                                             students=[("STU-0002", "Петрова Анна")]))


@pytest.mark.parametrize("sid", ["STU-0012", "STU-0320"])
def test_kletsova_personal_tariffs_from_december(admin_api, monkeypatch, sid):  # noqa: F811
    """Мадатова и Филатова: цена за 45 минут, аренда за каждый начатый час."""
    app, dp = admin_api
    teacher = mk_teacher("TCH-0002", "Клецова Ангелина")
    dp["teacher_repo"].items.append(teacher)
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", teacher.teacher_id)
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0002:500")
    for field in ("student_lesson_rates", "hall_rent_student_rates"):
        monkeypatch.setattr(settings, field, Settings.model_fields[field].default)
    monkeypatch.setattr(settings, "student_lesson_prices", "")
    monkeypatch.setattr(settings, "student_discounts", "")
    students = [(sid, "Ученица")]
    lessons = [mk_lesson(f"LES-K{minutes}", teacher, f"2026-12-0{day}", duration=minutes, students=students)
               for day, minutes in enumerate((45, 60, 90), 1)]
    dp["lesson_repo"].items.extend(lessons)
    parent = direct_pay_rows(sid, lessons, {teacher.teacher_id: teacher})[0]
    assert [row.amount for row in parent.lessons] == [2600, 3467, 5200]
    assert [direct_amount(ls, teacher) - hall_rent.lesson_rent(ls) for ls in lessons] == [1800, 2667, 3600]
    assert all(not build_billing_rows(ls, teacher) for ls in lessons)
    previous = mk_lesson("LES-NOV", teacher, "2026-11-30", students=students)
    assert (direct_amount(previous, teacher), hall_rent.lesson_rent(previous)) == (2000, 500)
    status, unit = admin_call(app, "GET", "/api/admin/profit/unit?key=t:TCH-0002&ym=2026-12")
    assert status == 200
    assert {x["durationMin"]: x["rent"] for x in unit["lessons"]} == {45: 800, 60: 800, 90: 1600}
    assert (unit["income"], unit["salary"], unit["profit"]) == (3200, 0, 3200)
    economy = admin_call(app, "GET", "/api/admin/lessons/LES-K90")[1]["economy"]
    assert (economy["rent"], economy["salary"], economy["profit"]) == (1600, 0, 1600)
    rent = admin_call(app, "GET", "/api/admin/salaries/TCH-0002?ym=2026-12")[1]["rent"]
    assert (rent["lessons"], rent["accrued"], rent["rest"]) == (3, 3200, 3200)


def test_polina_solo_with_direct_pay_at_kletsova_from_december(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    teacher = mk_teacher("TCH-0002", "Клецова Ангелина")
    dp["teacher_repo"].items.append(teacher)
    polina = "STU-0332"
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", teacher.teacher_id)
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0002:500")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0002:STU-0332:1600:2026-11-09,TCH-OTHER:STU-0332:1600:2026-11-09")
    lessons = [mk_lesson(f"LES-S{mins}", teacher, f"2026-12-{day:02d}", duration=mins, students=[(polina, "Полина")])
               for day, mins in [(1, 45), (12, 60), (17, 90)]]
    dp["lesson_repo"].items.extend(lessons)
    parent = direct_pay_rows(polina, lessons, {teacher.teacher_id: teacher})[0]
    assert [x.amount for x in parent.lessons] == [3200, 4267, 6400]
    assert [direct_amount(ls, teacher) - hall_rent.lesson_rent(ls) for ls in lessons] == [2400, 3467, 4800]
    assert all(not build_billing_rows(ls, teacher) for ls in lessons)
    status, unit = admin_call(app, "GET", "/api/admin/profit/unit?key=t:TCH-0002&ym=2026-12")
    assert status == 200 and [x["rent"] for x in unit["lessons"]] == [800, 800, 1600]
    assert (unit["income"], unit["salary"], unit["profit"]) == (3200, 0, 3200)
    rent = admin_call(app, "GET", "/api/admin/salaries/TCH-0002?ym=2026-12")[1]["rent"]
    assert (rent["lessons"], rent["accrued"], rent["rest"]) == (3, 3200, 3200)

    before = mk_lesson("LES-N", teacher, "2026-11-30", duration=90, students=[(polina, "Полина")])
    assert (direct_amount(before, teacher), hall_rent.lesson_rent(before)) == (1600, 1000)
    anton = mk_lesson("LES-A", teacher, "2026-12-01", duration=90, students=[("STU-0030", "Антон")])
    assert (direct_amount(anton, teacher), hall_rent.lesson_rent(anton)) == (4000, 1000)
    other = mk_teacher("TCH-OTHER", "Другой педагог")
    solo = mk_lesson("LES-R", other, "2026-12-01", duration=90, students=[(polina, "Полина")])
    assert [r.amount for r in build_billing_rows(solo, other)] == [1600]


def test_kletsova_polina_with_another_partner(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    teacher = mk_teacher("TCH-0002", "Клецова Ангелина")
    dp["teacher_repo"].items.append(teacher)
    polina, partner = "STU-0332", "STU-OTHER"
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", teacher.teacher_id)
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0002:500")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0002:STU-0332:1600:2026-11-09")
    monkeypatch.setattr(settings, "student_discounts", "STU-0332:10,STU-OTHER:10")
    students = [(partner, "Партнёр"), (polina, "Полина")]
    lessons = [mk_lesson(f"LES-ALT-{mins}", teacher, f"2026-12-0{day}", duration=mins, students=students)
               for day, mins in enumerate((45, 60, 90), 1)]
    dp["lesson_repo"].items.extend(lessons)
    # У партнёра остаётся его доля с остатком от деления и собственной скидкой.
    for sid, amounts in [(polina, [1600, 2133, 3200]), (partner, [900, 1201, 1800])]:
        parent = direct_pay_rows(sid, lessons, {teacher.teacher_id: teacher})[0]
        assert [x.amount for x in parent.lessons] == amounts
    assert all(not build_billing_rows(ls, teacher) for ls in lessons)
    assert [direct_amount(ls, teacher) for ls in lessons] == [2500, 3334, 5000]
    status, unit = admin_call(app, "GET", "/api/admin/profit/unit?key=t:TCH-0002&ym=2026-12")
    assert status == 200 and [x["rent"] for x in unit["lessons"]] == [800, 800, 1600]
    assert (unit["income"], unit["salary"], unit["profit"]) == (3200, 0, 3200)
    rent = admin_call(app, "GET", "/api/admin/salaries/TCH-0002?ym=2026-12")[1]["rent"]
    assert (rent["lessons"], rent["accrued"], rent["rest"]) == (3, 3200, 3200)
    assert [(s["id"], s["amount"]) for s in rent["students"]] == [(polina, 3200)]


def test_kletsova_pair_direct_pay_and_rent_across_december(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    teacher = mk_teacher("TCH-0002", "Клецова Ангелина")
    dp["teacher_repo"].items.append(teacher)
    anton, polina = "STU-0030", "STU-0332"
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", teacher.teacher_id)
    monkeypatch.setattr(settings, "hall_rent_per_lesson", "TCH-0002:500")
    monkeypatch.setattr(settings, "pair_lesson_prices", "TCH-0002:STU-0030:1000:STU-0332:1600:2026-11-09:800")
    monkeypatch.setattr(settings, "student_lesson_prices", "TCH-0002:STU-0332:1600:2026-11-09")
    monkeypatch.setattr(settings, "student_discounts", "STU-0030:10,STU-0332:10")
    students = [(anton, "Антон"), (polina, "Полина")]
    lessons = [mk_lesson(f"LES-PAIR-{day}", teacher, f"2026-12-{day:02d}", duration=minutes, students=students)
               for day, minutes in [(1, 45), (12, 60), (17, 90)]]
    dp["lesson_repo"].items.extend(lessons)
    for sid, amounts in [(anton, [1000, 1333, 2000]), (polina, [1600, 2133, 3200])]:
        parent = direct_pay_rows(sid, lessons, {teacher.teacher_id: teacher})[0]
        assert [x.amount for x in parent.lessons] == amounts
    assert all(not build_billing_rows(ls, teacher) for ls in lessons)
    assert [direct_amount(ls, teacher) - hall_rent.lesson_rent(ls) for ls in lessons] == [1800, 2666, 3600]
    status, unit = admin_call(app, "GET", "/api/admin/profit/unit?key=t:TCH-0002&ym=2026-12")
    assert status == 200 and [x["rent"] for x in unit["lessons"]] == [800, 800, 1600]
    assert (unit["income"], unit["salary"], unit["profit"]) == (3200, 0, 3200)
    economy = admin_call(app, "GET", "/api/admin/lessons/LES-PAIR-17")[1]["economy"]
    assert "педагогу 3 600 ₽" in economy["note"] and economy["profit"] == 1600
    rent = admin_call(app, "GET", "/api/admin/salaries/TCH-0002?ym=2026-12")[1]["rent"]
    assert (rent["lessons"], rent["accrued"], rent["rest"]) == (3, 3200, 3200)


def test_rent_per_student_and_status(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    _direct(monkeypatch)
    _add_petrova_lesson(dp)                                    # 90 мин с Петровой — 800 × 2 часа
    lessons = asyncio.run(dp["lesson_repo"].get_by_teacher_and_period("TCH-0001", YM))
    assert hall_rent.month_rent(lessons) == 500 + 500 + 1600   # два урока Иванова по 500 + Петрова 1600
    by = hall_rent.rent_by_student(lessons)
    assert (by["STU-0001"].lessons, by["STU-0001"].amount, by["STU-0002"].amount) == (2, 1000, 1600)
    st = asyncio.run(hall_rent.status(dp["hall_rent_repo"], "TCH-0001", YM, lessons))
    assert (st["accrued"], st["paid"], st["rest"], st["status"], st["settle"], st["lessons"]) == (2600, 0, 2600, "due", True, 3)
    assert hall_rent.settled("2026-01") is False                # до месяца начала учёта — только справочно


def test_month_rent_grows_per_lesson_not_per_partner_and_only_receipt_closes_it(admin_api, monkeypatch):  # noqa: F811
    _app, dp = admin_api
    _direct(monkeypatch)
    monkeypatch.setattr(settings, "pair_lesson_prices", f"TCH-0001:STU-0001:1000:STU-0002:1600:{YM}-01:800")
    teacher = dp["teacher_repo"].items[0]
    pair = [("STU-0001", "Антон"), ("STU-0002", "Полина")]
    lessons = [mk_lesson("LES-PAIR", teacher, f"{YM}-14", duration=90, students=pair)]
    repo = dp["hall_rent_repo"]
    first = asyncio.run(hall_rent.status(repo, teacher.teacher_id, YM, lessons))
    assert (first["lessons"], first["accrued"], first["paid"], first["rest"]) == (1, 800, 0, 800)
    lessons.append(mk_lesson("LES-PAIR2", teacher, f"{YM}-20", duration=90, students=pair))
    month = asyncio.run(hall_rent.status(repo, teacher.teacher_id, YM, lessons))
    assert (month["lessons"], month["accrued"], month["paid"], month["rest"]) == (2, 1600, 0, 1600)
    asyncio.run(hall_rent.record_payment(repo, teacher.teacher_id, YM, 1600, ADMIN_TG, "аренда за месяц"))
    settled = asyncio.run(hall_rent.status(repo, teacher.teacher_id, YM, lessons))
    assert settled["status"] == "paid" and settled["rest"] == 0


def test_admin_marks_rent_received_and_teacher_sees_it(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    _direct(monkeypatch)
    row = next(t for t in admin_call(app, "GET", f"/api/admin/salaries?ym={YM}")[1]["teachers"] if t["id"] == "TCH-0001")
    assert row["rent"]["accrued"] == 1000 and row["rent"]["status"] == "due" and row["rent"]["settle"] is True
    card = admin_call(app, "GET", f"/api/admin/salaries/TCH-0001?ym={YM}")[1]
    assert card["rent"]["students"] == [{"id": "STU-0001", "name": "Иванов Иван", "lessons": 2, "amount": 1000}]
    assert card["total"] == 1333                                # зарплата за группу — отдельно, без взаимозачёта
    # частями: 400, потом остаток 600
    st, r = admin_call(app, "POST", "/api/admin/salaries/TCH-0001/rent", json={"periodMonth": YM, "amount": 400, "comment": "перевод"})
    assert st == 200 and r["rent"]["status"] == "partial" and r["rent"]["rest"] == 600
    st, r = admin_call(app, "POST", "/api/admin/salaries/TCH-0001/rent", json={"periodMonth": YM, "amount": 600})
    assert st == 200 and r["rent"]["status"] == "paid"
    s = admin_call(app, "GET", f"/api/admin/salaries?ym={YM}")[1]
    assert s["rent"] == {"accrued": 1000, "paid": 1000, "settle": True}
    # снять отметку — снова частично
    assert admin_call(app, "DELETE", f"/api/admin/rent/{r['id']}")[0] == 200
    assert admin_call(app, "GET", f"/api/admin/salaries/TCH-0001?ym={YM}")[1]["rent"]["paid"] == 400
    # валидация: сумма ≤ 0, чужой педагог без прямой оплаты
    assert admin_call(app, "POST", "/api/admin/salaries/TCH-0001/rent", json={"periodMonth": YM, "amount": 0})[0] == 400
    assert admin_call(app, "POST", "/api/admin/salaries/TCH-0099/rent", json={"periodMonth": YM, "amount": 100})[0] == 404
    assert admin_call(app, "DELETE", "/api/admin/rent/HR-999999")[0] == 404


def test_teacher_cabinet_shows_rent_and_reminder(teacher_api, monkeypatch):  # noqa: F811
    app, dp = teacher_api
    _direct(monkeypatch, since="2026-01")
    st = teacher_call(app, "GET", f"/api/teacher/stats?ym={YM}")[1]
    assert st["rent"]["accrued"] == 1000 and st["rent"]["status"] == "due"
    assert [(x["id"], x["rent"]) for x in st["direct"]["students"]] == [("STU-0001", 1000)]
    h = teacher_call(app, "GET", "/api/teacher/home")[1]
    assert h["rentMonth"] == 1000 and h["rentDue"] is None        # за прошлый месяц занятий нет — напоминания нет
    # прошлый месяц: урок с Петровой на 800, аренда не получена → напоминание на сводке
    prev = h["prevPeriod"]
    teacher = dp["teacher_repo"].items[0]
    dp["lesson_repo"].items.append(mk_lesson("LES-PREV", teacher, f"{prev}-10", students=[("STU-0002", "Петрова Анна")]))
    h = teacher_call(app, "GET", "/api/teacher/home")[1]
    assert h["rentDue"] == {"period": prev, "rest": 800}
    asyncio.run(dp["hall_rent_repo"].add("TCH-0001", prev, 800, ADMIN_TG))
    assert teacher_call(app, "GET", "/api/teacher/home")[1]["rentDue"] is None
    # обычный педагог без прямой оплаты — аренды нет
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "")
    assert teacher_call(app, "GET", f"/api/teacher/stats?ym={YM}")[1]["rent"] is None


def test_notification_reaches_teacher(admin_api, monkeypatch):  # noqa: F811
    app, dp = admin_api
    _direct(monkeypatch)
    dp["student_repo"].items.append(mk_student("STU-0009", "Кто-то"))
    sent = []

    class Bot:
        async def send_message(self, tg_id, text, **kw):
            sent.append((tg_id, text))
    asyncio.run(dp["user_repo"].add(555, teacher_id="TCH-0001"))
    ok = asyncio.run(hall_rent.notify_teacher(Bot(), dp["user_repo"], "TCH-0001", hall_rent.received_text(YM, 400, 600)))
    assert ok and sent[0][0] == 555 and "400 ₽" in sent[0][1] and "Остаток за месяц: 600 ₽" in sent[0][1]
    assert asyncio.run(hall_rent.notify_teacher(Bot(), dp["user_repo"], "TCH-0077", "x")) is False


def test_student_rent_rate_starts_on_a_day(admin_api, monkeypatch):  # noqa: F811
    """Ставка ученика с дня: занятия до него — по ставке педагога (Мадатова: 800 с 27.10.2026, раньше 500)."""
    from bot.services.billing_service import student_rate
    from bot.services.profit_service import lesson_rent
    app, dp = admin_api
    _direct(monkeypatch)
    monkeypatch.setattr(settings, "hall_rent_student_rates", "TCH-0001:STU-0002:800:2026-10-27")
    monkeypatch.setattr(settings, "student_lesson_rates", "TCH-0001:STU-0002:2600:2026-10-27")
    teacher = dp["teacher_repo"].items[0]
    before = mk_lesson("LES-B", teacher, "2026-10-20", students=[("STU-0002", "Петрова Анна")])
    after = mk_lesson("LES-A", teacher, "2026-10-27", students=[("STU-0002", "Петрова Анна")])
    assert (lesson_rent(before), lesson_rent(after)) == (500, 800)
    assert student_rate("TCH-0001", "STU-0002", "2026-10-26", 2000) == 2000
    assert student_rate("TCH-0001", "STU-0002", "2026-10-27", 2000) == 2600
    # граница месяцем работает как раньше
    monkeypatch.setattr(settings, "hall_rent_student_rates", "TCH-0001:STU-0002:800:2026-11")
    november = mk_lesson("LES-N", teacher, "2026-11-01", students=[("STU-0002", "Петрова Анна")])
    assert (lesson_rent(after), lesson_rent(november)) == (500, 800)
