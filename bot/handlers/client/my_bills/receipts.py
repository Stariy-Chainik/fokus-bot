"""Родитель: приём чека в чате Telegram — после «Прикрепить чек» и без этого шага."""
from __future__ import annotations

import logging
from typing import cast

from aiogram import F
from aiogram.filters import StateFilter
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.models import User
from bot.repositories import StudentRepository, UserRepository
from bot.services import PaymentService
from bot.services.payment_methods import RECEIPT_UNKNOWN
from bot.services.parent_notifier import tg_addr
from bot.services.pending_queue import KIND_RECEIPT, open_receipt, queue_action, recent_online_payment
from bot.services.parent_views import (
    period_label as _period_label, unpaid_for, breakdown_lines, admin_confirm_rows, receipt_caption,
    unpaid_bills_of_parent,
)
from bot.screens.adapters import to_aiogram_markup
from bot.screens import cb as cb_btn
from bot.screens.parent_bills import receipt_sent_screen, receipt_duplicate_screen, receipt_online_screen
from bot.states import ReceiptStates
from bot.utils.format import format_money
from bot.utils.callbacks import ReceiptPickCb
from ._base import router
from .payment import _edit

logger = logging.getLogger(__name__)


@router.message(ReceiptStates.waiting_for_receipt, F.photo | F.document)
async def on_receipt_photo(
    message: Message, state: FSMContext,
    payment_service: PaymentService, student_repo: StudentRepository, user_repo: UserRepository,
    pending_repo=None,
) -> None:
    data = await state.get_data()
    student_id = data["receipt_student_id"]
    period_month = data["receipt_period_month"]
    method = data.get("receipt_method", "bank")
    await state.clear()

    students = await student_repo.get_by_parent_tg_id(message.from_user.id)
    student = next((s for s in students if s.student_id == student_id), None)
    student_name = student.name if student else student_id
    if await open_receipt(pending_repo, student_id, period_month):          # чек за этот счёт уже ждёт решения
        text, rows = receipt_duplicate_screen(student_id, period_month)
        await message.answer(text, reply_markup=to_aiogram_markup(rows))
        return
    online = None if data.get("receipt_force") else await recent_online_payment(payment_service._payment_repo, student_id)
    if online is not None:                                                  # чек ЮКассы после СБП онлайн — уже зачтено
        text, rows = receipt_online_screen(student_id, period_month, method, online)
        await message.answer(text, reply_markup=to_aiogram_markup(rows))
        return

    sel_total = data.get("receipt_sel_total")
    sel_pids = data.get("receipt_sel_pids") or ""
    sel_partial = bool(data.get("receipt_sel_partial"))
    if sel_total is not None:
        total = sel_total
    elif student:
        total, _ = await unpaid_for(student, period_month, payment_service)
    else:
        bills = await payment_service.compute_bills_for_student_period(student_id, period_month)
        total = sum(agg.total for agg in bills.values())

    bills_map = await payment_service.compute_bills_for_student_period(student_id, period_month)
    ledgers = await payment_service.ledger_for(student, period_month) if student else {}
    sel_tids = data.get("receipt_sel_tids") or list(bills_map)
    caption = receipt_caption(method, student_name, period_month, total,
                              "\n".join(breakdown_lines(bills_map, sel_tids, ledgers=ledgers)))
    kind, file_id = cast(tuple[str, str], _file_of(message))              # фото или документ — по фильтру
    action = await queue_action(                                          # очередь решений в кабинете
        pending_repo, KIND_RECEIPT, student, period_month, amount=total, method=method,
        parent_addr=str(message.from_user.id), student_id=student_id, student_name=student_name,
        file_id=file_id, file_type=kind,
        teacher_keys=list(sel_tids) if sel_partial else None,
    )
    confirm_rows = admin_confirm_rows(
        student_id, period_month, sel_pids, sel_partial,
        tg_addr(message.from_user.id), total, method,
        action_id=action.action_id if action else "",
    )
    await _forward_receipt(message.bot, user_repo, kind, file_id, caption, confirm_rows)

    text, rows = receipt_sent_screen(student_id, period_month)
    await message.answer(text, reply_markup=to_aiogram_markup(rows))


# ─── Чек, присланный без шага «Прикрепить чек» ────────────────────────────────
# Родители часто отправляют фото чека просто так (или после перезапуска бота, когда
# состояние диалога сброшено). Раньше такое сообщение молча терялось. Теперь: один
# неоплаченный счёт — пересылаем админам сразу; несколько — просим выбрать.

def _file_of(message: Message) -> tuple[str, str] | None:
    if message.photo:
        return "photo", message.photo[-1].file_id
    if message.document:
        return "document", message.document.file_id
    return None


async def _forward_receipt(
    bot, user_repo: UserRepository, kind: str, file_id: str, caption: str, rows,
) -> int:
    kb = to_aiogram_markup(rows)
    sent = 0
    for admin in await user_repo.get_admins():
        try:
            if kind == "photo":
                await bot.send_photo(admin.tg_id, file_id, caption=caption, reply_markup=kb)
            else:
                await bot.send_document(admin.tg_id, file_id, caption=caption, reply_markup=kb)
            sent += 1
        except TelegramAPIError as exc:
            logger.warning("Не удалось отправить чек админу tg_id=%s: %s", admin.tg_id, exc)
    return sent


async def _send_unbound_receipt(
    bot, user_repo: UserRepository, payment_service: PaymentService,
    student, period_month: str, total: int, kind: str, file_id: str, parent_tg_id: int,
    pending_repo=None,
) -> bool:
    """False — чек за этот счёт уже ждёт решения, повторно админам не пересылаем."""
    if await open_receipt(pending_repo, student.student_id, period_month):
        return False
    bills_map = await payment_service.compute_bills_for_student_period(student.student_id, period_month)
    ledgers = await payment_service.ledger_for(student, period_month)
    caption = receipt_caption(RECEIPT_UNKNOWN, student.name, period_month, total,
                              "\n".join(breakdown_lines(bills_map, list(bills_map), ledgers=ledgers)))
    # Та же очередь решений, что у чека через «Прикрепить»: иначе чек виден только в чате,
    # а в кабинете «Ждут решения» его нет (случай Сталяровой 26.09.2026).
    action = await queue_action(
        pending_repo, KIND_RECEIPT, student, period_month, amount=total, method=RECEIPT_UNKNOWN,
        parent_addr=str(parent_tg_id), file_id=file_id, file_type=kind,
    )
    rows = admin_confirm_rows(
        student.student_id, period_month, "", False,
        tg_addr(parent_tg_id), total, RECEIPT_UNKNOWN,
        action_id=action.action_id if action else "",
    )
    await _forward_receipt(bot, user_repo, kind, file_id, caption, rows)
    logger.info("Чек без шага «Прикрепить»: tg_id=%s → %s %s", parent_tg_id, student.student_id, period_month)
    return True


@router.message(StateFilter(None), F.photo | F.document)
async def on_unbound_receipt(
    message: Message, user: User | None, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService, user_repo: UserRepository,
    pending_repo=None,
) -> None:
    if user is not None and (user.is_admin or user.teacher_id):
        return
    students = await student_repo.get_by_parent_tg_id(message.from_user.id)
    if not students:
        return
    file = _file_of(message)
    if file is None:
        return
    kind, file_id = file
    bills = await unpaid_bills_of_parent(students, payment_service)
    if not bills:
        await message.answer(
            "📎 Файл получил, но неоплаченных счетов сейчас нет. "
            "Если это чек за другой период — напишите администратору.",
            reply_markup=to_aiogram_markup([[cb_btn("« Меню", "go:home")]]),
        )
        return
    if len(bills) == 1:
        student, period_month, total = bills[0]
        sent = await _send_unbound_receipt(message.bot, user_repo, payment_service,
                                           student, period_month, total, kind, file_id, message.from_user.id,
                                           pending_repo=pending_repo)
        text, rows = (receipt_sent_screen if sent else receipt_duplicate_screen)(student.student_id, period_month)
        await message.answer(text, reply_markup=to_aiogram_markup(rows))
        return
    await state.set_state(ReceiptStates.choosing_bill)
    await state.update_data(rc_kind=kind, rc_file_id=file_id)
    rows = [[cb_btn(f"{s.name} · {_period_label(p)} — {format_money(t)}", f"rcpick:{s.student_id}:{p}")]
            for s, p, t in bills]
    rows.append([cb_btn("« Отмена", "go:home")])
    await message.answer("📎 Чек получил. За какой счёт эта оплата?", reply_markup=to_aiogram_markup(rows))


@router.callback_query(F.data.startswith("rcpick:"), ReceiptStates.choosing_bill)
async def cb_receipt_pick(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService, user_repo: UserRepository,
    pending_repo=None,
) -> None:
    cb = ReceiptPickCb.unpack(callback.data)
    student_id, period_month = cb.student_id, cb.period_month
    data = await state.get_data()
    await state.clear()
    kind, file_id = data.get("rc_kind"), data.get("rc_file_id")
    students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    student = next((s for s in students if s.student_id == student_id), None)
    if student is None or not file_id:
        await callback.answer("Не удалось привязать чек, отправьте его ещё раз", show_alert=True)
        return
    total, _ = await unpaid_for(student, period_month, payment_service)
    sent = await _send_unbound_receipt(callback.bot, user_repo, payment_service,
                                       student, period_month, total, cast(str, kind), file_id, callback.from_user.id,
                                       pending_repo=pending_repo)
    await _edit(callback, (receipt_sent_screen if sent else receipt_duplicate_screen)(student_id, period_month))
    await callback.answer()
