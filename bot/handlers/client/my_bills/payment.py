"""Родитель: оплата счёта (Telegram). Выбор педагогов, способы, чек; подтверждение — админ.

Данные (`bot/services/parent_views.py`) и экраны (`bot/screens/parent_bills.py`) общие с MAX.
"""
from __future__ import annotations
import logging

from aiogram import F
from aiogram.exceptions import TelegramBadRequest, TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, BufferedInputFile

from bot.repositories import StudentRepository, ClientRepository, UserRepository
from bot.services import PaymentService
from bot.services.payment_methods import CASH
from bot.services.payment_watcher import start_payment_watch
from bot.services.parent_notifier import tg_addr
from bot.services.pending_queue import KIND_CASH, queue_action
from bot.services.parent_views import (
    unpaid_for, selected_from, selection_fsm_data,
    client_contact, qr_png, breakdown_lines, admin_confirm_rows, cash_notice,
    cash_options,
)
from bot.screens.adapters import to_aiogram_markup
from bot.screens import cb as cb_btn
from bot.screens.parent_bills import (
    teacher_select_screen, methods_screen, cash_screen, bank_screen, lesson_select_screen,
    sbp_screen, online_pay_screen, receipt_prompt_screen, cash_sent_screen,
)
from bot.states import ReceiptStates
from bot.utils.format import format_money
from config.settings import settings
from bot.utils.callbacks import CashNotifyCb, ClientPayCb, PayMethodCb, PaySelectToggleCb, ReceiptUploadCb
from ._base import router

logger = logging.getLogger(__name__)


async def _edit(callback: CallbackQuery, screen: tuple) -> None:
    text, rows = screen
    try:
        await callback.message.edit_text(text, reply_markup=to_aiogram_markup(rows))
    except TelegramBadRequest:
        pass


async def _get_student_and_total(
    callback: CallbackQuery, student_repo: StudentRepository,
    payment_service: PaymentService, student_id: str, period_month: str,
) -> tuple | None:
    """(student, unpaid_total, unpaid) или None (с алертом)."""
    all_students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    student = next((s for s in all_students if s.student_id == student_id), None)
    if not student:
        await callback.answer("Нет доступа", show_alert=True)
        return None
    total, unpaid = await unpaid_for(student, period_month, payment_service)
    if total == 0:
        await callback.answer("Нет неоплаченных начислений", show_alert=True)
        return None
    return student, total, unpaid


_yookassa_on = lambda: bool(settings.yookassa_shop_id and settings.yookassa_secret_key)  # noqa: E731


async def _show_methods(callback: CallbackQuery, student_id: str, period_month: str, sel: list, who: str,
                        student_group_repo=None) -> None:
    cash = settings.payment_cash_enabled
    if student_group_repo is not None:                 # в части групп наличные не принимаем
        cash, _preferred = await cash_options(student_id, student_group_repo)
    text, rows = methods_screen(
        student_id, period_month, who, sel, _yookassa_on(), cash=cash,
    )
    if len(sel) == 1 and not str(sel[0]["tid"]).startswith("SUB:"):
        rows.insert(0, [cb_btn("🧾 Выбрать занятия", f"plsel:{sel[0]['tid']}")])
    await _edit(callback, (text, rows))


async def _show_lesson_select(
    callback: CallbackQuery, state: FSMContext, student, period_month: str, teacher_id: str,
    payment_service: PaymentService,
) -> None:
    """Экран «за какие занятия платим»: отметки ⬜/☑️ и сумма выбранного."""
    marks, ledger = await payment_service.teacher_lesson_marks(student, period_month, teacher_id)
    if ledger is None or not marks:
        await callback.answer("У этого начисления нет занятий — оплачивается целиком", show_alert=True)
        return
    data = await state.get_data()
    key = f"{student.student_id}:{period_month}:{teacher_id}"
    chosen = set(data.get("pay_lessons") or []) if data.get("pay_lessons_key") == key else set()
    await state.update_data(pay_lessons_key=key, pay_lessons=list(chosen), pay_lessons_tid=teacher_id)
    await _edit(callback, lesson_select_screen(
        student.student_id, period_month, data.get("pay_student_name") or "", ledger.name, marks, chosen,
    ))


async def _show_teacher_select(
    callback: CallbackQuery, state: FSMContext, student_id: str, period_month: str, unpaid: list,
) -> None:
    data = await state.get_data()
    if data.get("pay_sel_key") != f"{student_id}:{period_month}":
        await state.update_data(
            pay_sel_key=f"{student_id}:{period_month}",
            pay_sel=[u["tid"] for u in unpaid], pay_unpaid=unpaid,
        )
        data = await state.get_data()
    chosen = set(data.get("pay_sel") or [])
    await _edit(callback, teacher_select_screen(
        student_id, period_month, data.get("pay_student_name") or "", unpaid, chosen,
    ))


@router.callback_query(F.data.startswith("plsel:"))
async def cb_pay_lesson_select(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService,
) -> None:
    teacher_id = callback.data.split(":", 1)[1]
    data = await state.get_data()
    student_id, period_month = (data.get("pay_sel_key") or ":").split(":")[:2]
    students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    student = next((s for s in students if s.student_id == student_id), None)
    if student is None:
        await callback.answer("Экран устарел, откройте счёт заново", show_alert=True)
        return
    await _show_lesson_select(callback, state, student, period_month, teacher_id, payment_service)
    await callback.answer()


@router.callback_query(F.data.startswith("plsn:"))
async def cb_pay_lesson_toggle(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService,
) -> None:
    data = await state.get_data()
    student_id, period_month, teacher_id = (data.get("pay_lessons_key") or "::").split(":")[:3]
    students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    student = next((s for s in students if s.student_id == student_id), None)
    if student is None:
        await callback.answer("Экран устарел, откройте счёт заново", show_alert=True)
        return
    marks, _ledger = await payment_service.teacher_lesson_marks(student, period_month, teacher_id)
    index = int(callback.data.split(":", 1)[1])
    unpaid_marks = [m for m in marks]
    if not 0 <= index < len(unpaid_marks) or unpaid_marks[index]["paid"]:
        await callback.answer()
        return
    chosen = set(data.get("pay_lessons") or [])
    lesson_id = unpaid_marks[index]["lesson_id"]
    chosen.symmetric_difference_update({lesson_id})
    await state.update_data(pay_lessons=list(chosen))
    await _show_lesson_select(callback, state, student, period_month, teacher_id, payment_service)
    await callback.answer()


@router.callback_query(F.data.in_({"plsngo", "plsnall"}))
async def cb_pay_lesson_apply(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService, student_group_repo=None,
) -> None:
    """Сохраняем выбор: сумма к оплате и намерение на строке-остатке."""
    data = await state.get_data()
    student_id, period_month, teacher_id = (data.get("pay_lessons_key") or "::").split(":")[:3]
    students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    student = next((s for s in students if s.student_id == student_id), None)
    if student is None:
        await callback.answer("Экран устарел, откройте счёт заново", show_alert=True)
        return
    whole = callback.data == "plsnall"
    chosen = [] if whole else list(data.get("pay_lessons") or [])
    marks, ledger = await payment_service.teacher_lesson_marks(student, period_month, teacher_id)
    amount = sum(m["amount"] for m in marks if m["lesson_id"] in set(chosen)) if chosen else 0
    await payment_service.set_payment_intent(student, period_month, teacher_id, chosen)
    amounts = dict(data.get("pay_amounts") or {})
    if chosen:
        amounts[teacher_id] = amount
    else:
        amounts.pop(teacher_id, None)
    await state.update_data(pay_amounts=amounts, pay_lessons=chosen)
    _total, unpaid = await unpaid_for(student, period_month, payment_service)
    sel = selected_from(await state.get_data(), student_id, period_month, unpaid)
    await _show_methods(callback, student_id, period_month, sel, data.get("pay_student_name") or "", student_group_repo)
    await callback.answer("Оплатить всё" if whole else f"К оплате: {format_money(amount)}")


@router.callback_query(F.data.startswith("client_pay:"))
async def cb_client_pay(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService, student_group_repo=None,
) -> None:
    try:
        cb = ClientPayCb.unpack(callback.data)
    except ValueError:
        await callback.answer("Ошибка данных", show_alert=True)
        return
    student_id, period_month = cb.student_id, cb.period_month
    preselect = cb.teacher_id  # client_pay:{sid}:{period}:{teacher_id} — из «Занятий»
    result = await _get_student_and_total(callback, student_repo, payment_service, student_id, period_month)
    if result is None:
        return
    student, total, unpaid = result
    await state.update_data(pay_sel_key=None, pay_sel=[], pay_unpaid=[], pay_student_name=student.name)
    if preselect and any(u["tid"] == preselect for u in unpaid):
        sel = [u for u in unpaid if u["tid"] == preselect]
        await state.update_data(pay_sel_key=f"{student_id}:{period_month}", pay_sel=[preselect], pay_unpaid=unpaid)
        await _show_methods(callback, student_id, period_month, sel, student.name, student_group_repo)
    elif len(unpaid) > 1:
        await _show_teacher_select(callback, state, student_id, period_month, unpaid)
    else:
        await _show_methods(callback, student_id, period_month, unpaid, student.name, student_group_repo)
    await callback.answer()


@router.callback_query(F.data.startswith("pselt:"))
async def cb_pay_select_toggle(callback: CallbackQuery, state: FSMContext) -> None:
    idx = PaySelectToggleCb.unpack(callback.data).idx
    data = await state.get_data()
    unpaid = data.get("pay_unpaid") or []
    key = data.get("pay_sel_key") or ""
    if not unpaid or idx >= len(unpaid) or ":" not in key:
        await callback.answer("Сессия оплаты устарела, откройте счёт заново", show_alert=True)
        return
    student_id, period_month = key.split(":", 1)
    chosen = set(data.get("pay_sel") or [])
    chosen.symmetric_difference_update({unpaid[idx]["tid"]})
    await state.update_data(pay_sel=list(chosen))
    await _show_teacher_select(callback, state, student_id, period_month, unpaid)
    await callback.answer()


@router.callback_query(F.data == "pselgo")
async def cb_pay_select_go(callback: CallbackQuery, state: FSMContext, student_group_repo=None) -> None:
    data = await state.get_data()
    unpaid = data.get("pay_unpaid") or []
    key = data.get("pay_sel_key") or ""
    if not unpaid or ":" not in key:
        await callback.answer("Сессия оплаты устарела, откройте счёт заново", show_alert=True)
        return
    student_id, period_month = key.split(":", 1)
    sel = selected_from(data, student_id, period_month, unpaid)
    await _show_methods(callback, student_id, period_month, sel, data.get("pay_student_name") or "", student_group_repo)
    await callback.answer()


@router.callback_query(F.data.startswith("pay_method:"))
async def cb_pay_method(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService,
    client_repo: ClientRepository, user_repo: UserRepository,
) -> None:
    try:
        cb = PayMethodCb.unpack(callback.data)
    except ValueError:
        await callback.answer("Ошибка данных", show_alert=True)
        return
    method, student_id, period_month = cb.method, cb.student_id, cb.period_month
    result = await _get_student_and_total(callback, student_repo, payment_service, student_id, period_month)
    if result is None:
        return
    student, _, unpaid = result
    data = await state.get_data()
    sel = selected_from(data, student_id, period_month, unpaid)
    total = sum(u["amount"] for u in sel)
    sel_tids = [u["tid"] for u in sel]
    # выбранные занятия учитываем, только если платим одному педагогу
    sel_lessons = list(data.get("pay_lessons") or []) if len(sel) == 1 and data.get("pay_lessons_tid") == sel[0]["tid"] else []
    partial = len(sel) < len(unpaid) or bool(sel_lessons)
    await state.update_data(**selection_fsm_data(sel, unpaid))

    if method == "cash":
        await _edit(callback, cash_screen(total, student_id, period_month))

    elif method == "bank":
        await _edit(callback, bank_screen(total, student_id, period_month, settings.payment_bank_details, webapp_url=settings.miniapp_url,
                                       student_name=student.name))
        png = qr_png(student.name, period_month, total)
        try:
            if png:
                await callback.message.answer_photo(
                    BufferedInputFile(png, filename="qr.png"),
                    caption=f"QR-код для оплаты — {format_money(total)}, {student.name}",
                )
            elif settings.payment_qr_image_url:
                await callback.message.answer_photo(settings.payment_qr_image_url, caption="QR-код для оплаты")
        except Exception as exc:
            logger.warning("Не удалось отправить QR-код: %s", exc)

    elif method == "sbp":
        await _edit(callback, sbp_screen(total, student_id, period_month, settings.payment_sbp_details, webapp_url=settings.miniapp_url,
                                      student_name=student.name))

    elif method in ("ysbp", "yookassa"):
        try:
            phone, email = await client_contact(student, client_repo)
            url, payment_id = await payment_service.create_yookassa_payment(
                student.student_id, student.name, period_month, total, sbp=(method == "ysbp"),
                customer_phone=phone, customer_email=email,
                teacher_ids=sel_tids if partial else None,
                lesson_ids=sel_lessons or None,
            )
            start_payment_watch(
                payment_id, student.student_id, student.name, period_month,
                payment_service, callback.bot, user_repo, parent_addr=tg_addr(callback.from_user.id),
                teacher_ids=sel_tids if partial else None,
            )
            await _edit(callback, online_pay_screen(method, total, url, student_id, period_month))
        except Exception as exc:
            logger.error("Ошибка создания платежа ЮКасса (%s): %s", method, exc)
            await callback.answer("Ошибка при создании платежа. Попробуйте другой способ.", show_alert=True)
            return

    await callback.answer()


@router.callback_query(F.data.startswith("cash_notify:"))
async def cb_cash_notify(
    callback: CallbackQuery, state: FSMContext,
    student_repo: StudentRepository, payment_service: PaymentService, user_repo: UserRepository,
    pending_repo=None,
) -> None:
    cb = CashNotifyCb.unpack(callback.data)
    student_id, period_month = cb.student_id, cb.period_month
    result = await _get_student_and_total(callback, student_repo, payment_service, student_id, period_month)
    if result is None:
        return
    student, _, unpaid = result
    sel = selected_from(await state.get_data(), student_id, period_month, unpaid)
    total = sum(u["amount"] for u in sel)
    partial = len(sel) < len(unpaid)
    sel_pids = ".".join(str(u["pid"]) for u in sel if u["pid"])
    bills_map = await payment_service.compute_bills_for_student_period(student_id, period_month)
    ledgers = await payment_service.ledger_for(student, period_month)
    breakdown = "\n".join(breakdown_lines(bills_map, [u["tid"] for u in sel], ledgers=ledgers))
    msg = cash_notice(student.name, period_month, total, breakdown)
    action = await queue_action(pending_repo, KIND_CASH, student, period_month,   # очередь решений
                                amount=total, method=CASH, parent_addr=str(callback.from_user.id),
                                teacher_keys=[u["tid"] for u in sel] if partial else None)
    kb = to_aiogram_markup(admin_confirm_rows(
        student_id, period_month, sel_pids, partial,
        tg_addr(callback.from_user.id), total, CASH,
        action_id=action.action_id if action else "",
    ))
    for admin in await user_repo.get_admins():
        try:
            await callback.bot.send_message(admin.tg_id, msg, reply_markup=kb)
        except TelegramAPIError as exc:
            logger.warning("Не удалось уведомить админа о наличной оплате tg_id=%s: %s", admin.tg_id, exc)
    await _edit(callback, cash_sent_screen(student_id, period_month))
    await callback.answer()


@router.callback_query(F.data.startswith("receipt_upload:"))
async def cb_receipt_upload(
    callback: CallbackQuery, state: FSMContext, student_repo: StudentRepository,
) -> None:
    try:
        cb = ReceiptUploadCb.unpack(callback.data)
    except ValueError:
        await callback.answer("Ошибка данных", show_alert=True)
        return
    method, student_id, period_month = cb.method, cb.student_id, cb.period_month
    all_students = await student_repo.get_by_parent_tg_id(callback.from_user.id)
    if not any(s.student_id == student_id for s in all_students):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(ReceiptStates.waiting_for_receipt)
    await state.update_data(receipt_method=method, receipt_student_id=student_id, receipt_period_month=period_month)
    await _edit(callback, receipt_prompt_screen(student_id, period_month))
    await callback.answer()


@router.callback_query(F.data.startswith("receipt_force:"))
async def cb_receipt_force(callback: CallbackQuery, state: FSMContext, student_repo: StudentRepository) -> None:
    """«Это другой перевод»: чек после СБП онлайн всё же нужен — ждём файл без проверки на дубль."""
    _, method, student_id, period_month = callback.data.split(":", 3)
    if not any(s.student_id == student_id for s in await student_repo.get_by_parent_tg_id(callback.from_user.id)):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(ReceiptStates.waiting_for_receipt)
    await state.update_data(receipt_method=method, receipt_student_id=student_id, receipt_period_month=period_month,
                            receipt_force=True)
    await _edit(callback, receipt_prompt_screen(student_id, period_month))
    await callback.answer()
