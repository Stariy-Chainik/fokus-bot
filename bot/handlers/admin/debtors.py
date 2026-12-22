"""
Админ: экран «⚠️ Должники» — сводный контроль оплат клиентов.

Долг = неоплаченные начисления по всем периодам (см. PaymentService.compute_debt_map).
Текущий месяц показывается со звёздочкой («начислено на сегодня»), но в массовое
напоминание родителям НЕ входит — напоминаем только за закрытые месяцы
(правило месячного закрытия PER_VISIT-счетов).
"""
from __future__ import annotations
import logging
from datetime import date

from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from bot.models import User
from bot.repositories import StudentRepository
from bot.services import PaymentService
from bot.services.payment_collection import DebtorRow, build_debtor_rows
from bot.services.parent_notifier import resolve_notifier
from bot.services.pending_queue import awaiting_periods
from bot.utils.dates import display_period
from bot.keyboards.common import nav_row
from bot.utils.constants import DEBTORS_PAGE_SIZE
from bot.utils.locks import InProgressGuard
from bot.utils.paging import Page, paginate
from config.settings import settings
from bot.handlers.filters import AdminOnly

logger = logging.getLogger(__name__)
router = Router(name="admin_debtors")


_reminding = InProgressGuard()


def _current_period() -> str:
    return date.today().strftime("%Y-%m")


async def _collect_debtors(
    payment_service: PaymentService, student_repo: StudentRepository,
) -> list[DebtorRow]:
    """Должники по убыванию долга; учёт с DEBTORS_SINCE_PERIOD (если задан)."""
    debt_map = await payment_service.compute_debt_map(
        since_period=settings.debtors_since_period or None,
    )
    if not debt_map:
        return []
    students = {s.student_id: s for s in await student_repo.get_all()}
    return build_debtor_rows(debt_map, students, _current_period())


def _format_line(idx: int, d: DebtorRow, current: str) -> str:
    from bot.utils.format import format_amount, format_money
    parts = []
    for period, amt in d.periods.items():
        mark = "*" if period == current else ""
        parts.append(f"{display_period(period)}{mark}: {format_amount(amt)}")
    detail = "; ".join(parts)
    no_bot = "" if d.has_parent else " 🔕"
    return f"{idx}. <b>{d.student.name}</b> — {format_money(d.total)}{no_bot}\n   {detail}"


def _kb_debtors(pg: Page, can_remind: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if pg.pages > 1:
        rows.append(nav_row(pg, lambda n: f"debtors:p:{n}", prev_text="«", next_text="»", counter=True))
    if can_remind:
        rows.append([InlineKeyboardButton(
            text="📤 Напомнить всем (закрытые месяцы)", callback_data="debtors:remind",
        )])
    rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="debtors:p:0")])
    rows.append([InlineKeyboardButton(text="« Назад", callback_data="admin:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_debtors(
    callback: CallbackQuery, page: int,
    payment_service: PaymentService, student_repo: StudentRepository,
) -> None:
    debtors = await _collect_debtors(payment_service, student_repo)
    current = _current_period()

    if not debtors:
        await callback.message.edit_text(
            "⚠️ <b>Должники</b>\n\nДолгов нет — все начисления оплачены 🎉",
            reply_markup=_kb_debtors(paginate([], 0, DEBTORS_PAGE_SIZE, clamp=True), can_remind=False),
        )
        await callback.answer()
        return

    pg = paginate(debtors, page, DEBTORS_PAGE_SIZE, clamp=True)

    grand_total = sum(d.total for d in debtors)
    closed_grand = sum(d.closed_total for d in debtors)
    remind_targets = sum(1 for d in debtors if d.closed_total > 0 and d.has_parent)

    from bot.utils.format import format_money
    since = settings.debtors_since_period
    lines = [
        "⚠️ <b>Должники</b>" + (f" · учёт с {display_period(since)}" if since else ""),
        "",
        f"Всего: {len(debtors)} · Долг: <b>{format_money(grand_total)}</b> "
        f"(закрытые месяцы: {format_money(closed_grand)})",
        "",
    ]
    for i, d in enumerate(pg.items, start=pg.offset + 1):
        lines.append(_format_line(i, d, current))
    lines += [
        "",
        f"* — {display_period(current)}, начислено на сегодня (в напоминание не входит)",
        "🔕 — у родителя нет доступа к боту",
    ]

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=_kb_debtors(pg, can_remind=remind_targets > 0),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:debtors", AdminOnly())
async def cb_debtors(
    callback: CallbackQuery, user: User,
    payment_service: PaymentService, student_repo: StudentRepository,
) -> None:
    await _render_debtors(callback, 0, payment_service, student_repo)


@router.callback_query(F.data.startswith("debtors:p:"), AdminOnly())
async def cb_debtors_page(
    callback: CallbackQuery, user: User,
    payment_service: PaymentService, student_repo: StudentRepository,
) -> None:
    page = int(callback.data.rsplit(":", 1)[1])
    await _render_debtors(callback, page, payment_service, student_repo)


@router.callback_query(F.data == "debtors:remind", AdminOnly())
async def cb_debtors_remind_confirm(
    callback: CallbackQuery, user: User,
    payment_service: PaymentService, student_repo: StudentRepository,
) -> None:
    debtors = await _collect_debtors(payment_service, student_repo)
    targets = [d for d in debtors if d.closed_total > 0 and d.has_parent]
    skipped = sum(1 for d in debtors if d.closed_total > 0 and not d.has_parent)
    if not targets:
        await callback.answer("Некому напоминать: нет должников с доступом к боту", show_alert=True)
        return
    from bot.utils.format import format_money
    total = sum(d.closed_total for d in targets)
    text = (
        "📤 <b>Напомнить всем должникам?</b>\n\n"
        f"Родителям будет отправлено напоминание о долге за <b>закрытые месяцы</b>.\n\n"
        f"Получателей: {len(targets)} · Сумма долгов: {format_money(total)}\n"
        + (f"Без доступа к боту (не получат): {skipped}\n" if skipped else "")
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отправить", callback_data="debtors:remind_go")],
        [InlineKeyboardButton(text="« Отмена", callback_data="debtors:p:0")],
    ])
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "debtors:remind_go", AdminOnly())
async def cb_debtors_remind_go(
    callback: CallbackQuery, user: User,
    payment_service: PaymentService, student_repo: StudentRepository, pending_repo=None,
) -> None:
    lock_key = str(callback.from_user.id)
    if lock_key in _reminding:
        await callback.answer("Рассылка уже идёт, подождите.", show_alert=True)
        return
    _reminding.add(lock_key)
    try:
        debtors = await _collect_debtors(payment_service, student_repo)
        current = _current_period()
        # родитель сообщил об оплате (наличные у педагога, чек) — ждём решения, не напоминаем
        awaiting = await awaiting_periods(pending_repo)
        targets = [d for d in debtors if d.closed_total > 0 and d.has_parent
                   and not any((d.student.student_id, p) in awaiting for p in d.periods if p < current)]

        sent_parents = 0
        failed = 0
        from bot.utils.format import format_money
        for d in targets:
            period_lines = [
                f"  • {display_period(p)}: {format_money(amt)}"
                for p, amt in d.periods.items() if p < current
            ]
            text = (
                "🔔 <b>Напоминание об оплате</b>\n\n"
                f"Ученик: <b>{d.student.name}</b>\n"
                f"Задолженность: <b>{format_money(d.closed_total)}</b>\n"
                + "\n".join(period_lines)
                + "\n\nДетали и оплата — по кнопке ниже."
            )
            from bot.services.parent_notifier import bills_rows
            delivered = await resolve_notifier(callback.bot).send_many(
                d.student.parent_addrs, text, bills_rows(),
            ) > 0
            if delivered:
                sent_parents += 1
            else:
                failed += 1

        logger.info("Напоминания о долгах: доставлено %d, не доставлено %d", sent_parents, failed)
        summary = (
            "📤 <b>Напоминания отправлены</b>\n\n"
            f"Доставлено: {sent_parents} из {len(targets)}"
            + (f"\nНе доставлено (мессенджер недоступен): {failed}" if failed else "")
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="« К должникам", callback_data="debtors:p:0")],
        ])
        await callback.message.edit_text(summary, reply_markup=kb)
        await callback.answer()
    finally:
        _reminding.discard(lock_key)
