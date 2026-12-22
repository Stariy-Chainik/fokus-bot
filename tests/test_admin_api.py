"""API кабинета администратора (Mini App): авторизация, роль, экраны, подтверждение оплаты."""
import asyncio
from datetime import date

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.api import register_admin_api
from bot.models.entities import FinanceEntry, TeacherPayout
from bot.repositories.salary_override_repo import SalaryDayOverride
from bot.models.enums import GroupBillingMode, LessonType, PaymentStatus
from bot.services import LessonService, PaymentService, ProfitService, StudentService, TeacherVisibilityService
from bot.services.salary_service import SalaryService
from config.settings import settings
from tests.fakes import (
    CompetitionResultRepoFake, CompetitionScanRepoFake,
    FeedbackRepoFake,
    FakeBot, FakeCallbackQuery,
    BonusRepoFake,
    HallRentRepoFake,
    BranchRepoFake, ClientRepoWritable, GroupRepoFake, LessonRepoFake, PaymentRepoFake, StudentGroupRepoWritable,
    StudentRepoWritable, SubOverrideRepoFake, SubmissionRepoFake, TeacherGroupRepoWritable, TeacherRepoFake, UserRepoWritable,
    mk_branch, mk_group, mk_lesson, mk_payment, mk_student, mk_submission, mk_teacher, mk_user,
)
from tests.test_telegram_auth import TOKEN, make_init_data

ADMIN_TG, PARENT_TG = 826576855, 5037902894
YM = date.today().strftime("%Y-%m")


class FinanceRepoFake:
    def __init__(self) -> None:
        self.items: list[FinanceEntry] = []

    async def get_all(self):
        return list(self.items)

    async def get_by_period(self, period):
        return [e for e in self.items if e.period_month == period]

    async def add(self, period, kind, title, amount):
        e = FinanceEntry(entry_id=f"FIN-{len(self.items) + 1:06d}", period_month=period, kind=kind, title=title,
                         amount=amount, created_at="2026-09-18 10:00:00")
        self.items.append(e)
        return e

    async def delete(self, entry_id):
        before = len(self.items)
        self.items = [e for e in self.items if e.entry_id != entry_id]
        return len(self.items) < before


class PayoutRepoFake:
    def __init__(self) -> None:
        self.items: list[TeacherPayout] = []

    async def get_all(self):
        return list(self.items)

    async def get_by_period(self, period):
        return [p for p in self.items if p.period_month == period]

    async def get_by_teacher_period(self, teacher_id, period):
        return [p for p in self.items if p.teacher_id == teacher_id and p.period_month == period]

    async def add(self, teacher_id, period, amount, paid_by_tg_id, comment=""):
        p = TeacherPayout(payout_id=f"PO-{len(self.items) + 1:06d}", teacher_id=teacher_id, period_month=period,
                          amount=amount, paid_at="2026-09-18 10:00:00", paid_by_tg_id=paid_by_tg_id, comment=comment)
        self.items.append(p)
        return p

    async def delete(self, payout_id):
        before = len(self.items)
        self.items = [p for p in self.items if p.payout_id != payout_id]
        return len(self.items) < before


class SalaryOverrideRepoFake:
    def __init__(self) -> None:
        self.items: list[SalaryDayOverride] = []

    async def get_all(self):
        return list(self.items)

    async def get_for_teacher_period(self, teacher_id, period):
        return [o for o in self.items if o.teacher_id == teacher_id and o.date.startswith(period)]

    async def add(self, teacher_id, day, minutes, comment, created_by):
        self.items = [o for o in self.items if not (o.teacher_id == teacher_id and o.date == day)]
        o = SalaryDayOverride(f"SO-{len(self.items) + 1:06d}", teacher_id, day, minutes, comment, "2026-09-18 10:00:00", created_by)
        self.items.append(o)
        return o

    async def delete(self, override_id):
        before = len(self.items)
        self.items = [o for o in self.items if o.override_id != override_id]
        return len(self.items) < before


class NotifierFake:
    def __init__(self) -> None:
        self.sent: list[tuple[list, str]] = []

    async def send_many(self, addrs, text, rows=None):
        addrs = list(addrs)
        self.sent.append((addrs, text))
        return len(addrs)


def _not_today(day: int) -> str:
    """Дата занятия в текущем месяце, но не сегодня: блоки «сегодня» в сводках должны оставаться пустыми."""
    return f"{YM}-{day + (1 if date.today().day == day else 0):02d}"


# групповое занятие LES-3: 12-е число, а если сегодня 12-е — 13-е (иначе оно попадает в «сегодня»)
GROUP_DAY = _not_today(12)


def _dp():
    teacher = mk_teacher("TCH-0001", "Река Станислав", rate_group=1000, rate_for_teacher=1500, rate_for_student=2000)
    students = [mk_student("STU-0001", "Иванов Иван", parent_tg_ids=[PARENT_TG]), mk_student("STU-0002", "Петрова Анна")]
    groups = [mk_group("GRP-0001", "БП Джаз", billing_mode=GroupBillingMode.PER_VISIT, price_full=800)]
    lessons = [
        mk_lesson("LES-1", teacher, _not_today(3), students=[("STU-0001", "Иванов Иван")]),              # 2000 ₽
        mk_lesson("LES-2", teacher, _not_today(10), students=[("STU-0001", "Иванов Иван")]),             # 2000 ₽
        mk_lesson("LES-3", teacher, GROUP_DAY, duration=60, lesson_type=LessonType.GROUP,
                  attendees="STU-0001:60:800,STU-0002:60:800", group_id="GRP-0001"),
    ]
    student_repo, teacher_repo = StudentRepoWritable(students), TeacherRepoFake([teacher])
    group_repo, branch_repo = GroupRepoFake(groups), BranchRepoFake([mk_branch()])
    sg_repo = StudentGroupRepoWritable([("STU-0001", "GRP-0001", "", ""), ("STU-0002", "GRP-0001", "", "")])
    tg_repo = TeacherGroupRepoWritable({"TCH-0001": ["GRP-0001"]})
    lesson_repo, payment_repo, client_repo = LessonRepoFake(lessons), PaymentRepoFake([]), ClientRepoWritable([])
    sub_override_repo = SubOverrideRepoFake()
    payment_service = PaymentService(payment_repo, lesson_repo, teacher_repo, group_repo=group_repo,
                                     student_group_repo=sg_repo, subscription_override_repo=sub_override_repo,
                                     student_repo=student_repo)
    bonus_repo = BonusRepoFake()
    salary_service = SalaryService(lesson_repo, None, bonus_repo, payment_service.subscription_revenue_rows)
    finance_repo = FinanceRepoFake()
    submission_repo = SubmissionRepoFake([mk_submission("TCH-0001", "2026-08")])
    visibility = TeacherVisibilityService(student_repo, tg_repo, sg_repo)
    return {
        "lesson_service": LessonService(lesson_repo, submission_repo, teacher_repo, salary_service=salary_service),
        "finance_entry_repo": finance_repo, "payout_repo": PayoutRepoFake(), "salary_override_repo": SalaryOverrideRepoFake(),
        "bonus_repo": bonus_repo, "hall_rent_repo": HallRentRepoFake(),
        "competition_result_repo": CompetitionResultRepoFake(), "competition_scan_repo": CompetitionScanRepoFake(),
        "feedback_repo": FeedbackRepoFake(),
        "profit_service": ProfitService(teacher_repo, lesson_repo, payment_service, finance_repo, salary_service=salary_service),
        "notifier": NotifierFake(),
        "user_repo": UserRepoWritable([mk_user(ADMIN_TG, is_admin=True), mk_user(PARENT_TG)]),
        "subscription_override_repo": sub_override_repo,
        "student_repo": student_repo, "teacher_repo": teacher_repo, "group_repo": group_repo, "branch_repo": branch_repo,
        "student_group_repo": sg_repo, "teacher_group_repo": tg_repo, "lesson_repo": lesson_repo,
        "payment_repo": payment_repo, "submission_repo": submission_repo,
        "payment_service": payment_service, "salary_service": salary_service, "client_repo": client_repo,
        "visibility": visibility,
        "student_service": StudentService(student_repo, teacher_repo, group_repo, branch_repo, sg_repo, client_repo, visibility),
    }


def make_api(monkeypatch):
    """(dp, dp): приложение aiohttp создаётся на каждый вызов — у каждого свой event loop."""
    monkeypatch.setattr(settings, "bot_token", TOKEN)
    monkeypatch.setattr(settings, "miniapp_dev_tg_id", None)
    for name in ("owner_teacher_ids", "direct_pay_teacher_ids", "hall_rent_per_lesson", "debtors_since_period", "shift_groups",
                 "salary_duration_groups", "revenue_share_groups"):
        if hasattr(settings, name):
            monkeypatch.setattr(settings, name, "")
    dp = _dp()
    return dp, dp


@pytest.fixture()
def api(monkeypatch):
    return make_api(monkeypatch)


def _call(dp, method, path, tg_id=ADMIN_TG, json=None, headers=None, bot=None):
    async def run():
        app = web.Application()
        register_admin_api(app, dp, bot)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            h = headers if headers is not None else {"Authorization": f"tma {make_init_data(user_id=tg_id)}"}
            resp = await client.request(method, path, headers=h, json=json)
            return resp.status, await resp.json()
        finally:
            await client.close()
    return asyncio.run(run())


def test_requires_valid_init_data_and_admin_role(api):
    app, _ = api
    assert _call(app, "GET", "/api/admin/me", headers={})[0] == 401
    assert _call(app, "GET", "/api/admin/me", headers={"Authorization": "tma broken"})[0] == 401
    assert _call(app, "GET", "/api/admin/me", tg_id=PARENT_TG)[0] == 403       # родитель — не админ
    status, body = _call(app, "GET", "/api/admin/me")
    assert (status, body["isAdmin"], body["tgId"]) == (200, True, ADMIN_TG)


def test_dev_header_only_when_configured(api, monkeypatch):
    app, _ = api
    assert _call(app, "GET", "/api/admin/me", headers={"Authorization": "dev"})[0] == 401
    monkeypatch.setattr(settings, "miniapp_dev_tg_id", ADMIN_TG)
    assert _call(app, "GET", "/api/admin/me", headers={"Authorization": "dev"})[0] == 200


def test_students_list_and_card(api):
    app, _ = api
    status, body = _call(app, "GET", "/api/admin/students?q=иван")
    assert status == 200 and [s["name"] for s in body["students"]] == ["Иванов Иван"]
    assert body["students"][0]["groups"] == ["БП Джаз"] and body["students"][0]["hasParent"] is True
    assert body["total"] == 2
    assert [s["name"] for s in _call(app, "GET", "/api/admin/students?group=GRP-0001")[1]["students"]] == ["Иванов Иван", "Петрова Анна"]
    assert [s["name"] for s in _call(app, "GET", "/api/admin/students?group=GRP-0404")[1]["students"]] == []
    assert [s["name"] for s in _call(app, "GET", "/api/admin/students?noparent=1")[1]["students"]] == ["Петрова Анна"]
    assert _call(app, "GET", "/api/admin/students?debt=1")[1]["students"] == []          # долгов за закрытые месяцы нет
    status, card = _call(app, "GET", "/api/admin/students/STU-0001")
    assert status == 200 and card["name"] == "Иванов Иван" and card["teachers"] == ["Река Станислав"]
    cur = next(m for m in card["months"] if m["period"] == YM)
    assert (cur["total"], cur["paid"], cur["rest"]) == (4800, 0, 4800)
    assert card["recentPayments"] == [] and card["paymentsTotal"] == 0
    # история оплат в карточке: последние 5 зачтённых, новые первыми (21.10.2026)
    for i in range(6):
        row = mk_payment(f"PAY-H{i}", "STU-0001", "2026-08", "TCH-0001", 100 + i, status=PaymentStatus.PAID)
        row.paid_at = f"2026-08-{10 + i:02d} 12:00:00"
        dp_payments = app["payment_repo"].rows
        dp_payments.append(row)
    card = _call(app, "GET", "/api/admin/students/STU-0001")[1]
    assert card["paymentsTotal"] == 6 and [p["amount"] for p in card["recentPayments"]] == [105, 104, 103, 102, 101]
    assert card["recentPayments"][0]["period"] == "2026-08" and card["recentPayments"][0]["teacherName"]
    assert _call(app, "GET", "/api/admin/students/STU-0404")[0] == 404


def test_teachers_list_and_card(api):
    app, _ = api
    status, body = _call(app, "GET", "/api/admin/teachers")
    assert status == 200 and body["teachers"][0]["groups"] == ["БП Джаз"]
    status, card = _call(app, "GET", "/api/admin/teachers/TCH-0001")
    assert status == 200 and card["rates"] == {"group": 1000, "teacher": 1500, "student": 2000}
    assert card["submitted"] == ["2026-08"] and card["salary"] == 1500 + 1500 + 1333


@pytest.mark.parametrize("tid, name, expected", [
    ("TCH-0001", "Река Станислав", "Стандарт"),
    ("TCH-0003", "Лобачев Иван", "Стандарт"),
    ("TCH-0014", "Власов Кирилл", "Стандарт"),
    ("TCH-0005", "Никишин Влад", "Латино"),
    ("TCH-0007", "Хуснутдинов Назар", "Латино"),
    ("TCH-0002", "Клецова Ангелина", "Латино"),
    ("TCH-0013", "Хрушкова Валерия", "Латино"),
    ("TCH-0006", "Лобачева Ксения", ""),
])
def test_teacher_card_specialization(api, tid, name, expected):
    app, dp = api
    dp["teacher_repo"].items[:] = [mk_teacher(tid, name)]
    status, card = _call(app, "GET", f"/api/admin/teachers/{tid}")
    assert status == 200 and card["name"] == name
    assert card["specialization"] == expected


def test_fixed_group_pay_note_is_current_and_admin_only(api, monkeypatch):
    app, dp = api
    monkeypatch.setattr(settings, "salary_duration_groups", "GRP-0001:45")
    monkeypatch.setattr(settings, "group_salary_rates", "GRP-0001:1000")
    card = _call(app, "GET", "/api/admin/teachers/TCH-0001")[1]
    assert card["adminNotes"] == ["БП Джаз — 1\u202f000 ₽ за занятие независимо от длительности"]
    monkeypatch.setattr(settings, "group_salary_rates", "GRP-0001:1200")
    assert "1\u202f200 ₽" in _call(app, "GET", "/api/admin/teachers/TCH-0001")[1]["adminNotes"][0]
    teacher_tg = 4242
    asyncio.run(dp["user_repo"].add(teacher_tg, teacher_id="TCH-0001"))
    assert _call(app, "GET", "/api/admin/teachers/TCH-0001", tg_id=teacher_tg)[0] == 403
    assert _call(app, "GET", "/api/admin/teachers/TCH-0001", tg_id=PARENT_TG)[0] == 403
    assert _call(app, "GET", "/api/admin/teachers/TCH-0001", headers={})[0] == 401
    from tests.test_teacher_api import _call as teacher_call
    own = teacher_call(dp, "GET", "/api/teacher/me", tg_id=teacher_tg)[1]
    assert "adminNotes" not in own and "независимо от длительности" not in str(own)
    monkeypatch.setattr(settings, "salary_duration_groups", "")
    assert _call(app, "GET", "/api/admin/teachers/TCH-0001")[1]["adminNotes"] == []


def test_pay_flow_marks_and_confirm(api):
    app, dp = api
    status, groups = _call(app, "GET", "/api/admin/pay/groups")
    assert status == 200 and groups["branches"][0]["groups"][0]["name"] == "БП Джаз"
    status, sts = _call(app, "GET", f"/api/admin/pay/students?ym={YM}&group=GRP-0001")
    assert [(s["name"], s["rest"]) for s in sts["students"]] == [("Иванов Иван", 4800), ("Петрова Анна", 800)]

    status, pos = _call(app, "GET", f"/api/admin/pay/student/STU-0001?ym={YM}")
    assert status == 200 and {p["key"]: p["remainder"] for p in pos["positions"]} == {"TCH-0001": 4800}
    assert pos["positions"][0]["unpaidLessons"] == 3 and pos["positions"][0]["pending"]["amount"] == 4800

    status, marks = _call(app, "GET", f"/api/admin/pay/marks/STU-0001?ym={YM}&key=TCH-0001")
    assert [(m["amount"], m["paid"]) for m in marks["marks"]] == [(2000, False), (2000, False), (800, False)]

    status, res = _call(app, "POST", "/api/admin/pay/confirm",
                        json={"studentId": "STU-0001", "periodMonth": YM, "key": "TCH-0001", "amount": 2000, "method": "cash"})
    assert status == 200 and res["credited"] == 2000
    status, marks = _call(app, "GET", f"/api/admin/pay/marks/STU-0001?ym={YM}&key=TCH-0001")
    assert [m["paid"] for m in marks["marks"]] == [True, False, False]          # закрыто самое раннее занятие
    assert marks["ledger"]["remainder"] == 2800
    paid_rows = [p for p in dp["payment_repo"].rows if p.status == PaymentStatus.PAID]
    assert [(p.total_amount, p.payment_method) for p in paid_rows] == [(2000, "cash")]

    bad = {"studentId": "STU-0001", "periodMonth": YM, "key": "TCH-0001", "amount": 0}
    assert _call(app, "POST", "/api/admin/pay/confirm", json=bad)[0] == 400


def test_manual_confirm_refuses_overpay_and_settles_the_queue(api):
    """Ручная отметка: сумма больше остатка → 409 (экран устарел), с force — переплата;
    заявка родителя на ту же сумму закрывается, чтобы не висеть в «Ждут решения»."""
    from tests.test_admin_inbox_api import PendingRepoFake
    from bot.repositories.pending_action_repo import DONE, KIND_CASH, OPEN
    app, dp = api
    dp["pending_repo"] = PendingRepoFake()
    cash = asyncio.run(dp["pending_repo"].add(KIND_CASH, "STU-0001", "Иванов Иван", YM, 2000, "cash", str(PARENT_TG)))
    other = asyncio.run(dp["pending_repo"].add(KIND_CASH, "STU-0002", "Петрова Анна", YM, 800, "cash"))
    body = {"studentId": "STU-0001", "periodMonth": YM, "key": "TCH-0001", "amount": 2000, "method": "cash"}
    status, r = _call(app, "POST", "/api/admin/pay/confirm", json=body)
    assert status == 200 and r["credited"] == 2000 and r["overpaid"] == 0
    assert dp["pending_repo"].items[0].status == DONE and cash.action_id == dp["pending_repo"].items[0].action_id
    addrs, text = dp["notifier"].sent[-1]                             # родителю ушло подтверждение
    assert addrs == [("tg", PARENT_TG)] and "2 000 ₽" in text and "подтверждена" in text
    assert other.status == OPEN                                       # чужая заявка не тронута

    status, r = _call(app, "POST", "/api/admin/pay/confirm", json={**body, "amount": 5000})
    assert status == 409 and r["needsConfirm"] and r["rest"] == 2800
    status, r = _call(app, "POST", "/api/admin/pay/confirm", json={**body, "amount": 5000, "force": True})
    assert status == 200 and r["credited"] == 5000 and r["overpaid"] == 2200


def test_bill_and_debtors(api):
    app, dp = api
    dp["payment_repo"].rows.append(mk_payment("PAY-9", "STU-0002", "2026-08", "TCH-0001", 1500))   # старый долг Петровой
    dp["lesson_repo"].items.append(mk_lesson("LES-0", await_teacher(dp), "2026-08-20", students=[("STU-0002", "Петрова Анна")]))
    status, bill = _call(app, "GET", f"/api/admin/bill/STU-0001?ym={YM}")
    assert status == 200 and bill["groups"] == ["БП Джаз"] and bill["total"] == 4800
    assert [r["name"] for r in bill["rows"]] == ["Река Станислав"] and len(bill["rows"][0]["items"]) == 3
    status, d = _call(app, "GET", "/api/admin/debtors")
    assert status == 200
    petrova = next(r for r in d["debtors"] if r["id"] == "STU-0002")
    assert petrova["closedTotal"] == 2000 and petrova["months"]["2026-08"] == 2000 and petrova["currentTotal"] == 800


def await_teacher(dp):
    return asyncio.run(dp["teacher_repo"].get_by_id("TCH-0001"))


def test_admin_bill_includes_direct_lessons_without_charging_school(api, monkeypatch):
    app, dp = api
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    before = len(asyncio.run(dp["payment_repo"].get_all()))
    status, bill = _call(app, "GET", f"/api/admin/bill/STU-0001?ym={YM}")
    assert status == 200
    direct = bill["directRows"]
    assert len(direct) == 1 and direct[0]["teacherId"] == "TCH-0001"
    assert direct[0]["total"] == 4000 and "paid" not in direct[0] and "rest" not in direct[0]
    assert [(x["lessonId"], x["amount"]) for x in direct[0]["items"]] == [("LES-1", 2000), ("LES-2", 2000)]
    assert all("paid" not in x for x in direct[0]["items"])
    assert (bill["total"], bill["paid"], bill["rest"]) == (800, 0, 800)
    assert all(x["lessonId"] not in {"LES-1", "LES-2"} for row in bill["rows"] for x in row["items"])
    assert len(asyncio.run(dp["payment_repo"].get_all())) == before
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "")
    assert _call(app, "GET", f"/api/admin/bill/STU-0001?ym={YM}")[1]["directRows"] == []


def test_bill_send_requires_bot(api):
    app, _ = api
    assert _call(app, "POST", f"/api/admin/bill/STU-0001/send?ym={YM}")[0] == 503


def test_admin_send_skips_bill_when_paid_after_it_was_opened(api):
    app, dp = api
    bot = FakeBot()
    path = "/api/admin/bill/STU-0001"
    assert _call(app, "GET", f"{path}?ym={YM}")[1]["rest"] == 4800
    dp["payment_repo"].rows.append(mk_payment("PAY-1", "STU-0001", YM, "TCH-0001", 4800, status=PaymentStatus.PAID))

    status, payload = _call(app, "POST", f"{path}/send?ym={YM}", bot=bot)
    assert status == 409 and payload["error"] == "nothing_to_send"
    assert payload["message"] == "Счёт уже оплачен"
    assert bot.sent == []


def test_admin_legacy_manual_copy_is_only_for_an_unpaid_remainder(api):
    from bot.handlers.admin.bills.send import cb_bill_send

    _, dp = api
    dp["payment_repo"].rows.append(mk_payment("PAY-1", "STU-0002", YM, "TCH-0001", 300, status=PaymentStatus.PAID))

    async def send():
        event = FakeCallbackQuery(f"bill_send:STU-0002:{YM}:GRP-0001", user_id=ADMIN_TG)
        await cb_bill_send(event, mk_user(ADMIN_TG, is_admin=True), dp["student_repo"], dp["group_repo"],
                           dp["payment_service"], dp["student_group_repo"], dp["client_repo"])
        return event

    first = asyncio.run(send())
    assert "Остаток к оплате: 500" in first.message.last[0]
    assert first.bot.sent == []

    dp["payment_repo"].rows.append(mk_payment("PAY-2", "STU-0002", YM, "TCH-0001", 500, status=PaymentStatus.PAID))
    settled = asyncio.run(send())
    assert settled.alerts == [("Счёт уже оплачен", True)]
    assert settled.message.screens == [] and settled.bot.sent == []


def test_home_lists_who_marked_lessons_today(api):
    """Сводка отдаёт разбивку «отмечено сегодня» по педагогам — чипы фильтра на главной."""
    from datetime import date as _date
    app, dp = api
    today = _date.today().isoformat()
    second = mk_teacher("TCH-0002", "Никишин Влад", rate_group=1000, rate_for_teacher=1500, rate_for_student=2000)
    dp["teacher_repo"].items.append(second)
    first = dp["teacher_repo"].items[0]
    dp["lesson_repo"].items += [
        mk_lesson("LES-T1", first, today, students=[("STU-0001", "Иванов Иван")]),
        mk_lesson("LES-T2", second, today, students=[("STU-0002", "Петрова Анна")]),
        mk_lesson("LES-T3", second, today, students=[("STU-0001", "Иванов Иван")]),
    ]
    status, h = _call(app, "GET", "/api/admin/home")
    assert status == 200 and h["lessonsToday"] == 3
    nik, reka = h["todayTeachers"]                       # сначала тот, кто отметил больше
    assert (nik["id"], nik["name"], nik["lessons"]) == ("TCH-0002", "Никишин Влад", 2)
    assert (reka["id"], reka["lessons"]) == ("TCH-0001", 1)
    assert sum(t["lessons"] for t in h["todayTeachers"]) == h["lessonsToday"]
    # раскрытый блок: занятия педагога и деньги школы как на экране «Прибыль»
    assert [i["title"] for i in nik["items"]] == ["Петрова Анна", "Иванов Иван"]
    assert (nik["income"], nik["salary"], nik["profit"]) == (4000, 3000, 1000)
    assert nik["items"][0] == {"id": "LES-T2", "type": "individual", "title": "Петрова Анна", "durationMin": 45,
                               "attendees": 0, "billable": True, "income": 2000, "salary": 1500}
    # плитка «Прибыль»: сегодня — занятия дня, месяц — как экран «Прибыль»
    assert h["profitToday"] == 1000 + 500
    assert h["profitMonth"] >= h["profitToday"]


def test_home_without_lessons_today_has_no_teacher_chips(api):
    app, _dp = api
    h = _call(app, "GET", "/api/admin/home")[1]
    assert h["lessonsToday"] == 0 and h["todayTeachers"] == [] and h["profitToday"] == 0


def test_home_month_collection_and_debtors(api):
    """Блок месяца: начислено / зачтено / остаток; блок «требует внимания»: должники за закрытые месяцы."""
    app, dp = api
    teacher = dp["teacher_repo"].items[0]
    prev = "2026-08" if YM != "2026-08" else "2026-07"
    dp["lesson_repo"].items.append(mk_lesson("LES-OLD", teacher, f"{prev}-20", students=[("STU-0002", "Петрова Анна")]))
    dp["payment_repo"].rows.append(mk_payment("PAY-1", "STU-0001", YM, "TCH-0001", 2000, status=PaymentStatus.PAID))
    dp["payment_repo"].rows.append(mk_payment("PAY-2", "STU-0002", YM, "TCH-0001", 5000, status=PaymentStatus.PAID))  # переплата
    h = _call(app, "GET", "/api/admin/home")[1]
    # начислено за месяц: Иванов 2000 + 2000 + 800, Петрова 800; переплата Петровой сверх 800 не «собрана»
    assert h["collected"] == {"accrued": 5600, "paid": 2800, "rest": 2800, "percent": 50, "unpaidStudents": 1}
    assert h["pendingTotal"] == h["collected"]["rest"]
    assert (h["debtorsCount"], h["debtorsTotal"]) == (1, 2000)          # Петрова за прошлый месяц
    assert h["incomeMonth"] >= h["profitMonth"] and h["salaryMonth"] > 0


def test_student_card_says_where_the_short_tariff_applies(api):
    """Переключатель тарифа в кабинете — только если у ученика есть группа с коротким тарифом."""
    app, dp = api
    card = _call(app, "GET", "/api/admin/students/STU-0001")[1]
    assert [g["hasShort"] for g in card["groups"]] == [False]          # БП Джаз: по посещению, но без короткого
    assert _call(app, "POST", "/api/admin/students/STU-0001/tier")[0] == 409
    dp["group_repo"].items[0].price_short = 500                         # появился короткий тариф
    card = _call(app, "GET", "/api/admin/students/STU-0001")[1]
    assert [g["hasShort"] for g in card["groups"]] == [True]
    assert _call(app, "POST", "/api/admin/students/STU-0001/tier")[1]["tier"] == "short"


def test_twice_a_week_price_from_a_month_and_back(api, monkeypatch):
    """«2 раза в неделю» — постоянная цена ученика с выбранного месяца; возврат к 3 закрепляет прошлые месяцы."""
    from bot.services.payment_service import PaymentService  # noqa: F401
    from tests.test_parent_api import _sub_mode
    app, dp = api
    _sub_mode(dp, price=7000)
    monkeypatch.setattr(settings, "subscription_twice_prices", "GRP-0001:6000")
    card = _call(app, "GET", "/api/admin/students/STU-0001")[1]
    assert card["groups"][0]["freq"] == {"times": 3, "since": "", "priceTwice": 6000, "priceThrice": 7000}
    assert _call(app, "PUT", "/api/admin/students/STU-0001/frequency",
                 json={"groupId": "GRP-0001", "times": 2, "since": YM})[0] == 200
    card = _call(app, "GET", "/api/admin/students/STU-0001")[1]
    assert card["groups"][0]["freq"]["times"] == 2 and card["groups"][0]["freq"]["since"] == YM
    bill = _call(app, "GET", f"/api/admin/bill/STU-0001?ym={YM}")[1]
    assert any(r["subscription"] and r["total"] == 6000 for r in bill["rows"])
    nxt = f"{int(YM[:4]) + (YM[5:] == '12')}-{(int(YM[5:]) % 12) + 1:02d}"
    assert _call(app, "PUT", "/api/admin/students/STU-0001/frequency",
                 json={"groupId": "GRP-0001", "times": 3, "since": nxt})[0] == 200
    rows = dp["subscription_override_repo"].items
    assert (("GRP-0001", YM, "STU-0001", 6000) in [(o.group_id, o.period_month, o.student_id, o.amount) for o in rows])
    assert not any(o.period_month == "*" for o in rows)
    assert _call(app, "PUT", "/api/admin/students/STU-0001/frequency", json={"groupId": "GRP-0099", "times": 2, "since": YM})[0] == 400


def test_student_lessons_by_month_with_share_and_paid_mark(api):
    """Карточка ученика → «Занятия»: занятия месяца с долей ученика и ✅ оплаты, как в счёте;
    занятие абонементной группы без отметки посещения — по членству в группе."""
    app, dp = api
    dp["group_repo"].items.append(mk_group("GRP-0002", "Абонемент", billing_mode=GroupBillingMode.SUBSCRIPTION, price_full=5000))
    asyncio.run(dp["student_group_repo"].add("STU-0001", "GRP-0002", "2026-01"))
    teacher = dp["teacher_repo"].items[0]
    dp["lesson_repo"].items.append(mk_lesson("LES-S", teacher, f"{YM}-15", duration=60, lesson_type=LessonType.GROUP,
                                             group_id="GRP-0002"))
    asyncio.run(dp["payment_service"].record_payment("STU-0001", "Иванов Иван", YM, 2000, ADMIN_TG, ["TCH-0001"]))
    status, d = _call(app, "GET", f"/api/admin/students/STU-0001/lessons?ym={YM}")
    assert status == 200
    assert [(x["id"], x["amount"], x["paid"], x["attended"]) for x in d["lessons"]] == [
        ("LES-1", 2000, True, True), ("LES-2", 2000, False, True), ("LES-3", 800, False, True),
        ("LES-S", 0, False, False)]
    assert (d["total"], d["paid"]) == (4800, 2000)
    assert _call(app, "GET", f"/api/admin/students/STU-0002/lessons?ym={YM}")[1]["lessons"][0]["id"] == "LES-3"
    assert _call(app, "GET", "/api/admin/students/STU-9999/lessons")[0] == 404


def test_direct_lessons_have_no_payment_status_and_do_not_increase_school_collection(api, monkeypatch):
    from config.settings import settings
    app, _dp = api
    monkeypatch.setattr(settings, "direct_pay_teacher_ids", "TCH-0001")
    status, data = _call(app, "GET", f"/api/admin/students/STU-0001/lessons?ym={YM}")
    assert status == 200
    rows = {x["id"]: x for x in data["lessons"]}
    assert (rows["LES-1"]["direct"], rows["LES-1"]["paid"]) == (2000, None)
    assert rows["LES-2"]["paid"] is None
    assert (data["total"], data["paid"]) == (800, 0)


def test_ledger_without_sync_does_not_write(api):
    """Экраны-списки считают остаток без записи строки-остатка: запись по каждому ученику группы
    делала сводку педагога 11-секундной (30.09.2026)."""
    _app, dp = api
    student = dp["student_repo"].items[0]
    ledgers = asyncio.run(dp["payment_service"].ledger_for(student, YM, sync=False))
    assert ledgers["TCH-0001"].remainder == 4800 and dp["payment_repo"].rows == []   # 2000 + 2000 + 800
    asyncio.run(dp["payment_service"].ledger_for(student, YM))
    assert dp["payment_repo"].rows                                     # обычный вызов строку-остаток создаёт


def test_pay_breakdown_branches_groups_students_match_collection(api):
    """Плитка «Не оплатили за …»: филиал → группа → ученик; итоги совпадают с плиткой сводки.
    Долг ученика целиком в его группе: групповые занятия и индивидуальные у того же педагога (01.10.2026)."""
    app, dp = api
    asyncio.run(dp["payment_service"].record_payment("STU-0001", "Иванов Иван", YM, 3000, ADMIN_TG, ["TCH-0001"]))
    status, d = _call(app, "GET", f"/api/admin/pay/breakdown?ym={YM}")
    assert status == 200
    assert (d["accrued"], d["paid"], d["rest"]) == (5600, 3000, 2600)       # Иванов 4000 + 800, Петрова 800
    assert [b["id"] for b in d["branches"]] == ["BRN-0001"]                # отдельного раздела индивидуальных нет
    grp = d["branches"][0]["groups"][0]
    assert grp["name"] == "БП Джаз" and (grp["accrued"], grp["paid"], grp["rest"]) == (5600, 3000, 2600)
    ivanov = next(s for s in grp["students"] if s["id"] == "STU-0001")
    assert (ivanov["accrued"], ivanov["paid"], ivanov["rest"], ivanov["status"]) == (4800, 3000, 1800, "partial")
    assert ivanov["totalRest"] == 1800            # одна группа — весь долг здесь; в других группах показывалось бы «всего N»
    assert (ivanov["group"], ivanov["ind"], ivanov["sub"]) == (800, 4000, 0)


def test_home_month_tiles_can_show_a_previous_month(monkeypatch):
    """Сводка `?ym=`: плитки сбора оплат и прибыли за прошлый месяц; будущий месяц — не принимается."""
    from bot.utils.dates import last_periods
    app, _ = make_api(monkeypatch)
    prev = last_periods(2)[1]
    now = _call(app, "GET", "/api/admin/home")[1]
    past = _call(app, "GET", f"/api/admin/home?ym={prev}")[1]
    assert now["period"] == now["currentPeriod"] == YM
    assert past["period"] == prev and past["currentPeriod"] == YM
    assert past["collected"]["accrued"] == 0 < now["collected"]["accrued"]          # занятия теста — в текущем месяце
    assert past["debtorsCount"] == now["debtorsCount"]                              # должники — от текущего месяца
    assert _call(app, "GET", "/api/admin/home?ym=2999-01")[1]["period"] == YM


def test_admin_cancels_a_wrong_payment_mark(monkeypatch):
    """«Убрать оплату»: строка PAID удаляется, остаток месяца возвращается; повтор — 404."""
    app, dp = make_api(monkeypatch)
    ps = dp["payment_repo"]
    asyncio.run(dp["payment_service"].record_payment("STU-0001", "Иванов Иван", YM, 4800, ADMIN_TG, None, "ошибка", "cash"))
    paid = [p for p in ps.rows if p.status == PaymentStatus.PAID]
    assert len(paid) == 1
    assert _call(app, "GET", f"/api/admin/pay/student/STU-0001?ym={YM}")[1]["positions"][0]["remainder"] == 0
    status, r = _call(app, "DELETE", f"/api/admin/payments/{paid[0].payment_id}?reason=перевод%20не%20пришёл")
    assert status == 200 and r["amount"] == 4800
    assert not [p for p in ps.rows if p.status == PaymentStatus.PAID]
    pos = _call(app, "GET", f"/api/admin/pay/student/STU-0001?ym={YM}")[1]["positions"][0]
    assert pos["remainder"] == 4800 and pos["paidRows"] == []
    assert _call(app, "DELETE", f"/api/admin/payments/{paid[0].payment_id}")[0] == 404
    pending = next(p for p in ps.rows if p.status != PaymentStatus.PAID)         # строку-остаток снять нельзя
    assert _call(app, "DELETE", f"/api/admin/payments/{pending.payment_id}")[0] == 404
