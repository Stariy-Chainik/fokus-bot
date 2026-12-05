"""Рассылка счетов смотрит на остаток по каждому начислению."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers.admin.bills import helpers
from bot.models.enums import PaymentStatus
from bot.services.payment_service import PaymentService
from config.settings import settings
from tests.fakes import LessonRepoFake, PaymentRepoFake, TeacherRepoFake, mk_lesson, mk_payment, mk_student, mk_teacher


YM = "2026-11"
SID = "STU-0001"
FIRST = mk_teacher("TCH-0001", "Первый педагог", rate_for_student=2000)
SECOND = mk_teacher("TCH-0002", "Второй педагог", rate_for_student=4000)


@pytest.fixture()
def delivery(monkeypatch):
    notifier = SimpleNamespace(send=AsyncMock(return_value=True))
    bot = SimpleNamespace(send_invoice=AsyncMock())
    monkeypatch.setattr(helpers, "resolve_notifier", lambda _bot: notifier)
    monkeypatch.setattr(settings, "payment_provider_token", "test-token")
    monkeypatch.setattr(settings, "student_discounts", "")
    return bot, notifier


def _send(bot, repo, teachers, *, parents=True):
    student = mk_student(
        SID, parent_tg_ids=[101] if parents else [], parent_max_ids=[202] if parents else [],
    )
    lessons = [mk_lesson(f"LES-{i}", teacher, f"{YM}-01", students=[(SID, student.name)])
               for i, teacher in enumerate(teachers, 1)]
    return asyncio.run(helpers._send_bill_to_parents(
        SimpleNamespace(bot=bot), student, YM, [],
        PaymentService(repo, LessonRepoFake(lessons), TeacherRepoFake(teachers)), SimpleNamespace(),
    ))


@pytest.mark.parametrize(("teachers", "skip_reason"), [([], "empty"), ([FIRST], "settled")])
def test_invoice_is_neither_sent_nor_synced_without_debt(delivery, teachers, skip_reason):
    bot, notifier = delivery
    pending = mk_payment("PAY-000002", SID, YM, FIRST.teacher_id, 2000)
    repo = PaymentRepoFake([
        mk_payment("PAY-000001", SID, YM, FIRST.teacher_id, 2000, PaymentStatus.PAID), pending,
    ])
    before = len(repo.rows)
    result = _send(bot, repo, teachers)
    assert result.skip_reason == skip_reason and result.sent_to == result.sent_invoices == 0
    assert pending.total_amount == 2000 and len(repo.rows) == before and not repo.updated
    notifier.send.assert_not_awaited()
    bot.send_invoice.assert_not_awaited()


def test_partial_bill_sends_current_remainder_and_one_telegram_invoice(delivery):
    bot, notifier = delivery
    repo = PaymentRepoFake([
        mk_payment("PAY-000001", SID, YM, FIRST.teacher_id, 500, PaymentStatus.PAID),
        mk_payment("PAY-000002", SID, YM, FIRST.teacher_id, 2000),
    ])
    result = _send(bot, repo, [FIRST])
    assert result.skip_reason is None and (result.recipients, result.sent_to, result.sent_invoices) == (2, 2, 1)
    assert [call.args[0] for call in notifier.send.await_args_list] == [("tg", 101), ("max", 202)]
    assert all("Остаток к оплате: 1 500 ₽" in call.args[1] for call in notifier.send.await_args_list)
    bot.send_invoice.assert_awaited_once()
    invoice = bot.send_invoice.await_args.kwargs
    assert invoice["chat_id"] == 101 and invoice["payload"] == "PAY-000002"
    assert invoice["prices"][0].amount == 150_000 and repo.updated == [("PAY-000002", 1500)]


def test_overpayment_cannot_hide_debt_for_another_teacher(delivery):
    bot, notifier = delivery
    repo = PaymentRepoFake([
        mk_payment("PAY-000001", SID, YM, FIRST.teacher_id, 8000, PaymentStatus.PAID),
        mk_payment("PAY-000002", SID, YM, FIRST.teacher_id, 2000),
    ])
    result = _send(bot, repo, [FIRST, SECOND])
    assert result.skip_reason is None and result.sent_invoices == 1
    assert all("Остаток к оплате: 4 000 ₽" in call.args[1] for call in notifier.send.await_args_list)
    assert repo.updated == []
    assert repo.rows[-1].teacher_id == SECOND.teacher_id and repo.rows[-1].total_amount == 4000
    bot.send_invoice.assert_awaited_once()
    assert bot.send_invoice.await_args.kwargs["payload"] == repo.rows[-1].payment_id


def test_copyable_bill_when_no_parent_keeps_current_remainder(delivery):
    bot, notifier = delivery
    repo = PaymentRepoFake([mk_payment("PAY-000001", SID, YM, FIRST.teacher_id, 500, PaymentStatus.PAID)])
    result = _send(bot, repo, [FIRST], parents=False)
    assert result.skip_reason is None and (result.recipients, result.sent_to, result.sent_invoices) == (0, 0, 0)
    assert "Остаток к оплате: 1 500 ₽" in result.text
    assert len(repo.rows) == 1 and not repo.updated
    notifier.send.assert_not_awaited()
    bot.send_invoice.assert_not_awaited()
