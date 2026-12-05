from __future__ import annotations
import logging
from dataclasses import dataclass
from typing import Literal

from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice

from bot.models import StudentPeriodPayment
from bot.models.enums import PaymentStatus
from bot.repositories import (
    GroupRepository, StudentGroupRepository,
    ClientRepository,
)
from bot.services import PaymentService
from bot.services.payment_ledger import BillAggregate, TeacherLedger, lesson_paid_marks
from bot.services.payment_service import payment_lock
from bot.services.parent_notifier import TG, addrs_of, resolve_notifier, fmt_addr
from bot.utils.bill_format import build_bill_text
from bot.utils.dates import display_period, format_date_short_with_wd, last_periods
from config.settings import settings


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BillSendResult:
    recipients: int = 0
    sent_to: int = 0
    sent_invoices: int = 0
    skip_reason: Literal["empty", "settled"] | None = None
    text: str = ""


def _payable_invoice(ledger: TeacherLedger) -> StudentPeriodPayment | None:
    pending = ledger.pending
    if (pending and pending.payment_id and pending.status == PaymentStatus.PENDING
            and pending.teacher_id == ledger.teacher_id and 0 < pending.total_amount == ledger.remainder):
        return pending
    return None


async def _send_bill_to_parents(
    callback: CallbackQuery, student, period: str, group_names: list[str],
    payment_service: PaymentService, client_repo: ClientRepository,
) -> BillSendResult:
    """Отправить только счёт с остатком; без родителей вернуть готовый текст."""
    provider_token = settings.payment_provider_token
    invoices: list[tuple[str, str, int]] = []
    async with payment_lock(student.student_id, period):
        ledgers = await payment_service.ledger_for(student, period, sync=False)
        if not ledgers:
            return BillSendResult(skip_reason="empty")
        if not any(ledger.remainder > 0 for ledger in ledgers.values()):
            return BillSendResult(skip_reason="settled")

        client = await client_repo.get_by_id(student.client_id) if student.client_id else None
        recipients = addrs_of(student, client)  # Telegram и MAX
        if provider_token and any(addr[0] == TG for addr in recipients):
            for key in list(ledgers):
                ledger = ledgers.get(key)
                if ledger and ledger.remainder > 0 and _payable_invoice(ledger) is None:
                    ledgers = await payment_service.ledger_for(student, period, sync_key=key)
            if not any(ledger.remainder > 0 for ledger in ledgers.values()):
                return BillSendResult(skip_reason="settled" if ledgers else "empty")
            invoices = [(invoice.payment_id, invoice.teacher_name, invoice.total_amount) for ledger in ledgers.values()
                        if (invoice := _payable_invoice(ledger)) is not None]

        bills = {
            key: BillAggregate(name=ledger.name, total=ledger.accrued, items=ledger.items,
                               subscription=ledger.subscription, group=ledger.group)
            for key, ledger in ledgers.items()
        }
        # Переплата по одной позиции не покрывает долг по другой.
        covered = sum(ledger.accrued - ledger.remainder for ledger in ledgers.values())
        bill_text, _ = build_bill_text(student.name, group_names, period, bills, paid=covered)

    if not recipients:
        return BillSendResult(text=bill_text)

    # Не держим замок при доставке: оплата не должна ждать ответа мессенджера.
    notifier = resolve_notifier(callback.bot)

    sent_to = 0
    sent_invoices = 0
    for addr in recipients:
        if not await notifier.send(addr, bill_text):
            logger.error("Ошибка отправки родителю %s", fmt_addr(addr))
            continue
        sent_to += 1
        tg_id = addr[1]
        if addr[0] == TG:
            for payment_id, teacher_name, amount in invoices:
                try:
                    await callback.bot.send_invoice(
                        chat_id=tg_id,
                        title=f"Занятия {display_period(period)}",
                        description=f"Педагог: {teacher_name or '—'}",
                        payload=payment_id,
                        provider_token=provider_token,
                        currency="RUB",
                        prices=[LabeledPrice(label="Обучение", amount=amount * 100)],
                    )
                    sent_invoices += 1
                except Exception as exc:
                    logger.error("Ошибка инвойса %s: %s", payment_id, exc)
    return BillSendResult(len(recipients), sent_to, sent_invoices, text=bill_text)


async def _student_group_names(
    student_id: str,
    student_group_repo: StudentGroupRepository, group_repo: GroupRepository,
) -> list[str]:
    """Названия всех групп ученика — для шапки счёта."""
    groups_by_id = {g.group_id: g for g in await group_repo.get_all(include_archived=True)}
    names: list[str] = []
    for gid in await student_group_repo.get_groups_for_student(student_id):
        g = groups_by_id.get(gid)
        if g:
            names.append(g.name)
    return names


def _bill_detail_lines(student_name: str, period_month: str, bills: dict, payments: list) -> list[str]:
    """Текст экрана «Счёт ученика за период»: разбивка по педагогам и занятиям.

    Общий для админского флоу и педагога с правом счетов (BILLING_TEACHER_IDS).
    """
    paid_by_teacher: dict[str, int] = {}
    last_paid_at: dict[str, str] = {}
    has_pending: set[str] = set()
    pinned: dict[str, set[str]] = {}                 # занятия, закреплённые за оплатами (24.10.2026)
    for p in payments:
        if p.status.value == "paid":
            pinned.setdefault(p.teacher_id, set()).update(getattr(p, "lesson_id_list", []))
            paid_by_teacher[p.teacher_id] = paid_by_teacher.get(p.teacher_id, 0) + p.total_amount
            last_paid_at[p.teacher_id] = max(last_paid_at.get(p.teacher_id, ""), (p.paid_at or "")[:10])
        else:
            has_pending.add(p.teacher_id)
    lines = [f"<b>Счёт: {student_name}</b>", f"Период: {display_period(period_month)}", ""]
    grand_total = 0
    from bot.utils.format import format_money
    grand_paid = 0
    for teacher_id, agg in bills.items():
        subtotal = agg.total
        grand_total += subtotal
        paid = paid_by_teacher.get(teacher_id, 0)
        grand_paid += min(paid, subtotal)
        if paid >= subtotal:
            status = f"✅ Оплачен ({last_paid_at.get(teacher_id, '')})"
        elif teacher_id in has_pending:
            status = f"⬜ Не оплачен — к оплате {format_money(subtotal - paid)}"
        elif paid:
            status = f"⬜ Не оплачен — к оплате {format_money(subtotal - paid)}"
        else:
            status = f"⏳ Счёт не создан — {format_money(subtotal)}"
        lines.append(f"{'👥' if agg.group else '👨‍🏫'} <b>{agg.name}</b> — {format_money(subtotal)} — {status}")
        items = sorted(agg.items, key=lambda b: (b.date, b.lesson_id))
        marks = lesson_paid_marks([b.amount for b in items], paid,
                                  [b.lesson_id in pinned.get(teacher_id, set()) for b in items])
        paid_items = [b for b, is_paid in zip(items, marks, strict=False) if is_paid]
        unpaid_items = [b for b, is_paid in zip(items, marks, strict=False) if not is_paid]

        def _append_items(title: str, mark: str, selected: list) -> None:
            if not selected:
                return
            lines.append(f"  <b>{mark} {title}:</b>")
            for b in selected:
                kind = "групп." if b.lesson_type == "group" else "инд."
                lines.append(
                    f"    {mark} {format_date_short_with_wd(b.date)} · {kind}"
                    f" · {b.duration_min} мин · {format_money(b.amount)}"
                )

        # Неоплаченные уроки всегда сверху, оплаченные — ниже.
        _append_items("К оплате", "⬜", unpaid_items)
        _append_items("Оплачено", "✅", paid_items)
        if agg.subscription and not items:
            mark = "✅" if paid >= subtotal else "⬜"
            lines.append(f"  {mark} Фиксированная сумма за месяц")
        lines.append("")
    grand_due = grand_total - grand_paid
    if grand_due:
        lines.append(
            f"Итого: {format_money(grand_total)} · оплачено {format_money(grand_paid)} · к оплате {format_money(grand_due)}"
        )
    else:
        lines.append(f"Итого: {format_money(grand_total)} · ✅ оплачено")
    return lines


def _periods_only_buttons(action_prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    periods = last_periods(6)
    buttons = [
        [InlineKeyboardButton(text=display_period(p), callback_data=f"{action_prefix}:{p}")]
        for p in periods
    ]
    buttons.append([InlineKeyboardButton(text="« Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)
