"""Решение по оплате из уведомления: чек, наличные, аванс педагогу — кнопки администратора и педагога со счетами."""
from __future__ import annotations

import logging

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery

from bot.handlers.filters import AdminOnly, PaymentDecider
from bot.models import User
from bot.models.enums import PaymentStatus
from bot.repositories import StudentRepository, ClientRepository, UserRepository
from bot.services import PaymentService, payment_events
from bot.services.payment_methods import CASH, RECEIPT_UNKNOWN, callback_code, from_callback_code
from bot.services.parent_notifier import notify_payment_confirmed, resolve_notifier, parse_addr
from bot.services.pending_queue import DONE, KIND_CASH, OPEN, REJECTED, claim_action, close_actions, rest_for_keys
from bot.services.parent_views import period_label as _period_label
from bot.screens.adapters import to_aiogram_markup
from bot.screens import cb as cb_btn
from bot.screens.parent_bills import bill_back_rows
from bot.services.cloudkassir_service import CloudKassirService
from bot.utils.format import format_money
from bot.utils.callbacks import ReceiptConfirmCb, ReceiptConfirmPartialCb, ReceiptRejectCb
from ._base import router

logger = logging.getLogger(__name__)


@router.callback_query(F.data.startswith("rcpt_no:"), AdminOnly())
async def cb_receipt_reject(
    callback: CallbackQuery,
    user: User,
    student_repo: StudentRepository,
    pending_repo=None,
) -> None:
    """Админ не подтверждает оплату: счёт остаётся неоплаченным, родителю — уведомление."""
    cb = ReceiptRejectCb.unpack(callback.data)
    student_id, period_month, parent_raw = cb.student_id, cb.period_month, cb.parent_raw
    student = await student_repo.get_by_id(student_id)
    student_name = student.name if student else student_id

    old_text = callback.message.caption or callback.message.text or ""
    suffix = "\n\n❌ Оплата не подтверждена"
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=old_text + suffix, reply_markup=None)
        else:
            await callback.message.edit_text(old_text + suffix, reply_markup=None)
    except TelegramBadRequest:
        pass

    ok = await resolve_notifier(callback.bot).send(
        parse_addr(parent_raw),
        f"❌ Оплата за {_period_label(period_month)} ({student_name}) не подтверждена "
        f"администратором.\nПроверьте чек и сумму или свяжитесь со школой.",
        rows=bill_back_rows(student_id, period_month),
    )
    if not ok:
        logger.warning("Не удалось уведомить родителя %s об отказе", parent_raw)
    logger.info("Админ %s не подтвердил оплату student=%s period=%s",
                callback.from_user.id, student_id, period_month)
    await close_actions(pending_repo, student_id, period_month, REJECTED, callback.from_user.id)
    await callback.answer("Оплата не подтверждена")


async def _already_paid(callback: CallbackQuery, payment_service: PaymentService, student,
                        period_month: str, claimed: int) -> bool:
    """Кнопка с суммой зачитывает её без оглядки на остаток — повторное нажатие писало бы переплату.
    Остатка нет → счёт уже закрыт (другим решением, ЮКассой, педагогом): ничего не зачитываем."""
    if not claimed or student is None:
        return False
    ledgers = await payment_service.ledger_for(student, period_month)
    if any(ledger.remainder > 0 for ledger in ledgers.values()):
        return False
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await callback.answer("Счёт уже оплачен — повторно не зачитываю", show_alert=True)
    return True


@router.callback_query(F.data.startswith("rcpp:"), AdminOnly())
async def cb_receipt_confirm_partial(
    callback: CallbackQuery,
    user: User,
    payment_service: PaymentService,
    student_repo: StudentRepository,
    client_repo: ClientRepository,
    cloudkassir_service: CloudKassirService,
    pending_repo=None,
) -> None:
    """Подтверждение выборочной оплаты: только перечисленные счета PAY-…"""
    cb = ReceiptConfirmPartialCb.unpack(callback.data)
    student_id, period_month, pids_raw = cb.student_id, cb.period_month, cb.pids
    claimed = cb.claimed  # сумма из чека
    payment_method = from_callback_code(cb.method_code)
    payment_ids = [f"PAY-{int(p):06d}" for p in pids_raw.split(".") if p.isdigit()]
    if not payment_ids:
        await callback.answer("Ошибка данных", show_alert=True)
        return

    repo = payment_service._payment_repo
    if await _already_paid(callback, payment_service, await student_repo.get_by_id(student_id), period_month, claimed):
        return
    confirmed_total = 0
    count = 0
    if claimed:
        # Зачитываем ровно сумму чека по остаткам выбранных педагогов (остаток мог вырасти)
        student_row = await student_repo.get_by_id(student_id)
        teacher_ids = []
        for pid in payment_ids:
            row = await repo.get_by_id(pid)
            if row and row.teacher_id not in teacher_ids:
                teacher_ids.append(row.teacher_id)
        confirmed_total, count = await payment_service.record_payment(
            student_id, student_row.name if student_row else student_id, period_month,
            claimed, callback.from_user.id, teacher_ids or None, "чек", payment_method,
        )
    else:  # старые кнопки без суммы — закрываем остатки целиком
        for pid in payment_ids:
            row = await repo.get_by_id(pid)
            if row and row.status != PaymentStatus.PAID:
                if await payment_service.confirm_payment(
                    pid, callback.from_user.id, payment_method,
                ):
                    count += 1
                    confirmed_total += row.total_amount
    if count == 0:
        await callback.answer("Счета уже подтверждены или не найдены", show_alert=True)
        return

    old_text = callback.message.caption or callback.message.text or ""
    suffix = f"\n\n✅ Оплата подтверждена ({count} счёт(а), {format_money(confirmed_total)})"
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=old_text + suffix, reply_markup=None)
        else:
            await callback.message.edit_text(old_text + suffix, reply_markup=None)
    except TelegramBadRequest:
        pass
    await close_actions(pending_repo, student_id, period_month, DONE, callback.from_user.id)
    await callback.answer("Оплата подтверждена")

    student = await student_repo.get_by_id(student_id)
    if student and confirmed_total > 0 and cloudkassir_service._public_id:
        phone = None
        if student.client_id:
            client = await client_repo.get_by_id(student.client_id)
            phone = client.phone if client else None
        if phone:
            await cloudkassir_service.send_income_receipt(
                phone, student.name, period_month, confirmed_total,
            )


@router.callback_query(F.data.startswith("receipt_confirm:"), AdminOnly())
async def cb_receipt_confirm(
    callback: CallbackQuery,
    user: User,
    payment_service: PaymentService,
    student_repo: StudentRepository,
    client_repo: ClientRepository,
    cloudkassir_service: CloudKassirService,
    pending_repo=None,
) -> None:
    cb = ReceiptConfirmCb.unpack(callback.data)
    student_id, period_month = cb.student_id, cb.period_month
    claimed = cb.claimed  # сумма из чека
    payment_method = from_callback_code(cb.method_code)

    # Получаем сумму к подтверждению до confirm (после — статус уже PAID)
    student = await student_repo.get_by_id(student_id)
    pending_total = 0
    if student:
        ledgers = await payment_service.ledger_for(student, period_month)
        pending_total = sum(ledger.remainder for ledger in ledgers.values())

    if await _already_paid(callback, payment_service, student, period_month, claimed):
        return
    if claimed:
        pending_total, count = await payment_service.record_payment(
            student_id, student.name if student else student_id, period_month,
            claimed, callback.from_user.id, None, "чек", payment_method,
        )
    else:  # старые кнопки без суммы — закрываем все остатки
        count = await payment_service.confirm_period(
            student_id, period_month, callback.from_user.id, payment_method,
        )
    if count > 0:
        old_text = callback.message.caption or callback.message.text or ""
        confirmed_suffix = "\n\n✅ Оплата подтверждена"
        try:
            if callback.message.caption is not None:
                await callback.message.edit_caption(
                    caption=old_text + confirmed_suffix,
                    reply_markup=None,
                )
            else:
                await callback.message.edit_text(
                    old_text + confirmed_suffix,
                    reply_markup=None,
                )
        except TelegramBadRequest:
            pass
        await close_actions(pending_repo, student_id, period_month, DONE, callback.from_user.id)
        await callback.answer("Оплата подтверждена")

        # Фискальный чек через CloudKassir
        if student and pending_total > 0 and cloudkassir_service._public_id:
            phone = None
            if student.client_id:
                client = await client_repo.get_by_id(student.client_id)
                phone = client.phone if client else None
            if phone:
                await cloudkassir_service.send_income_receipt(
                    phone, student.name, period_month, pending_total,
                )
            else:
                logger.warning(
                    "CloudKassir: нет телефона для student=%s, чек не выбит", student_id,
                )
    else:
        await callback.answer("Счёт уже подтверждён или не найден", show_alert=True)


# ─── Подтверждение по строке очереди: одно решение на одно уведомление ────────

def _parse_pact(data: str) -> tuple[str, int | None, str, bool]:
    """`pact:{action_id}[:{сумма}]:{код способа}[:f]` → (action_id, сумма | None, способ, force).

    Сумма None — в кнопке её нет, берём заявленную; 0 — «закрыть без зачёта» (оплату уже
    отметили вручную, остатка нет).
    """
    parts = data.split(":")
    force = parts[-1] == "f"
    if force:
        parts = parts[:-1]
    action_id = parts[1]
    method = from_callback_code(parts[-1]) if len(parts) > 2 else RECEIPT_UNKNOWN
    amount = int(parts[2]) if len(parts) > 3 and parts[2].isdigit() else None
    return action_id, amount, method, force


async def _edit_admin_msg(callback: CallbackQuery, suffix: str, keep_rows=None) -> None:
    text = (callback.message.caption or callback.message.text or "") + suffix
    markup = to_aiogram_markup(keep_rows) if keep_rows else None
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=text, reply_markup=markup)
        else:
            await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("pact:"), PaymentDecider())
async def cb_action_confirm(
    callback: CallbackQuery, user: User, payment_service: PaymentService,
    student_repo: StudentRepository, client_repo: ClientRepository,
    cloudkassir_service: CloudKassirService, pending_repo=None,
) -> None:
    """Подтверждение оплаты по строке очереди: повторные нажатия ничего не зачитывают."""
    action_id, amount, method, force = _parse_pact(callback.data or "")
    action = await pending_repo.get_by_id(action_id) if pending_repo else None
    if action is None or not await payment_events.may_decide(user, action.student_id):
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    if action.status != OPEN:
        await _edit_admin_msg(callback, f"\n\n↩️ Уже обработано ({action.status}) — повтор не зачтён")
        await callback.answer("Эта оплата уже обработана", show_alert=True)
        return

    student = await student_repo.get_by_id(action.student_id)
    if student is None:
        await callback.answer("Ученик не найден", show_alert=True)
        return
    if not user.is_admin and action.kind == KIND_CASH:
        # педагог наличные не зачитывает: отмечает, что деньги у него, зачтёт администратор
        if action.held_by:
            await callback.answer("Деньги уже у педагога — зачтёт администратор", show_alert=True)
            return
        if not await pending_repo.set_held_by(action_id, user.teacher_id):
            await callback.answer("Эта заявка уже обработана", show_alert=True)
            return
        payment_events.cash_held(action, user.teacher_id or "")
        await _edit_admin_msg(callback, "\n\n✋ Деньги у вас. Передайте их администратору — он зачтёт оплату.")
        logger.info("Педагог %s: наличные %s у него", user.teacher_id, action_id)
        await callback.answer("Передано администратору")
        return
    claimed = action.amount if amount is None else amount
    ledgers = await payment_service.ledger_for(student, action.period_month)
    rest = rest_for_keys(ledgers, action.keys)      # остаток по педагогам, за которых платили

    # Заявлено больше, чем осталось: переплата — только осознанно, отдельной кнопкой и только у администратора;
    # педагог зачитывает не больше остатка (решение владельца 10.10.2026)
    if claimed > rest and (not force or not user.is_admin):
        code = callback_code(method)
        rows = [
            [cb_btn(f"✅ Зачесть остаток {format_money(rest)}", f"pact:{action_id}:{rest}:{code}:f") if rest
             else cb_btn("✅ Закрыть заявку — оплата уже отмечена", f"pact:{action_id}:0:{code}:f")],
            *([[cb_btn(f"💸 Всё равно зачесть {format_money(claimed)} (переплата)", f"pact:{action_id}:{claimed}:{code}:f")]]
              if user.is_admin else []),
            [cb_btn("❌ Не подтверждать", f"pnay:{action_id}")],
        ]
        await _edit_admin_msg(
            callback,
            f"\n\n⚠️ Заявлено {format_money(claimed)}, а к оплате осталось {format_money(rest)}."
            + ("\nСкорее всего, оплату уже отметили вручную." if not rest else "")
            + ("\nВыберите, что зачесть — переплата останется на счёте ученика." if user.is_admin
               else "\nЗачесть можно не больше остатка. Если родитель заплатил больше, сообщите администратору."),
            keep_rows=rows,
        )
        await callback.answer("Сумма больше остатка", show_alert=True)
        return

    if not await claim_action(pending_repo, action_id, DONE, callback.from_user.id):
        await _edit_admin_msg(callback, "\n\n↩️ Уже обработано — повтор не зачтён")
        await callback.answer("Эта оплата уже обработана", show_alert=True)
        return

    if claimed > 0:
        credited, count = await payment_service.record_payment(
            action.student_id, student.name, action.period_month, claimed,
            callback.from_user.id, action.keys or None, "из уведомления", action.method or method,
            key_caps=action.key_amounts or None,
        )
    else:                                       # остатка нет — заявку закрываем без зачёта
        credited, count = 0, 0
    over = max(0, claimed - rest)
    await _edit_admin_msg(
        callback,
        f"\n\n✅ Оплата подтверждена: {format_money(credited)}" + (f" (в т.ч. переплата {format_money(over)})" if over else "")
        if credited else "\n\n✅ Заявка закрыта: оплата уже была отмечена вручную",
    )
    logger.info("Админ %s подтвердил %s: %d руб. (%d строк)", callback.from_user.id, action_id, credited, count)
    await callback.answer("Оплата подтверждена")
    await _after_credit(callback, action, student, credited, client_repo, cloudkassir_service)


async def _after_credit(callback: CallbackQuery, action, student, credited: int,
                        client_repo: ClientRepository, cloudkassir_service: CloudKassirService) -> None:
    """После зачёта по заявке: родителю «оплата подтверждена», фискальный чек (если настроен)."""
    addr = parse_addr(action.parent_addr) if action.parent_addr else None
    if addr is not None:
        await resolve_notifier(callback.bot).send(
            addr,
            f"✅ Оплата {format_money(credited)} за {_period_label(action.period_month)} ({student.name}) подтверждена.",
            rows=bill_back_rows(action.student_id, action.period_month),
        )
    else:                                       # наличные принял педагог — сообщаем всем родителям ученика
        await notify_payment_confirmed(resolve_notifier(callback.bot), student, action.period_month, credited)
    if credited > 0 and cloudkassir_service._public_id and student.client_id:
        client = await client_repo.get_by_id(student.client_id)
        if client and client.phone:
            await cloudkassir_service.send_income_receipt(
                client.phone, student.name, action.period_month, credited,
            )


@router.callback_query(F.data.startswith("padv:"), AdminOnly())
async def cb_action_advance(
    callback: CallbackQuery, user: User, payment_service: PaymentService,
    student_repo: StudentRepository, client_repo: ClientRepository, user_repo: UserRepository,
    cloudkassir_service: CloudKassirService, pending_repo=None, payout_repo=None,
) -> None:
    """`padv:{action_id}:{сумма}[:f]` — наличные у педагога остаются ему авансом (bot/services/cash_advance.py):
    оплата ученика зачитывается, педагогу — выплата на ту же сумму за текущий месяц."""
    from bot.services.cash_advance import keep_as_advance
    parts = (callback.data or "").split(":")
    force = parts[-1] == "f"
    action_id = parts[1] if len(parts) > 1 else ""
    amount = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
    action = await pending_repo.get_by_id(action_id) if pending_repo else None
    if action is None or action.kind != KIND_CASH or not action.held_by or payout_repo is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    if action.status != OPEN:
        await _edit_admin_msg(callback, f"\n\n↩️ Уже обработано ({action.status}) — повтор не зачтён")
        await callback.answer("Эта оплата уже обработана", show_alert=True)
        return
    student = await student_repo.get_by_id(action.student_id)
    if student is None:
        await callback.answer("Ученик не найден", show_alert=True)
        return
    claimed = action.amount if amount is None else amount
    rest = rest_for_keys(await payment_service.ledger_for(student, action.period_month), action.keys)
    if claimed > rest and not force:
        rows = [
            *([[cb_btn(
                f"💸 Зачесть остаток {format_money(rest)} — аванс {format_money(rest)}",
                f"padv:{action_id}:{rest}:f",
            )]] if rest else []),
            [cb_btn(
                f"💸 Зачесть {format_money(claimed)} (переплата) — аванс {format_money(claimed)}",
                f"padv:{action_id}:{claimed}:f",
            )],
            [cb_btn("❌ Отклонить", f"pnay:{action_id}")],
        ]
        await _edit_admin_msg(
            callback,
            f"\n\n⚠️ Заявлено {format_money(claimed)}, а к оплате осталось {format_money(rest)}. "
            "Аванс педагогу будет на ту же сумму, что зачтётся ученику.",
            keep_rows=rows,
        )
        await callback.answer("Сумма больше остатка", show_alert=True)
        return
    if claimed <= 0:
        await callback.answer("Нечего зачитывать", show_alert=True)
        return
    if not await claim_action(pending_repo, action_id, DONE, callback.from_user.id):
        await _edit_admin_msg(callback, "\n\n↩️ Уже обработано — повтор не зачтён")
        await callback.answer("Эта оплата уже обработана", show_alert=True)
        return
    credited, count = await payment_service.record_payment(
        action.student_id, student.name, action.period_month, claimed,
        callback.from_user.id, action.keys or None, "наличные у педагога — аванс", action.method or CASH,
        key_caps=action.key_amounts or None,
    )
    payout = await keep_as_advance(payout_repo, user_repo, callback.bot, action, student.name, credited,
                                   callback.from_user.id)
    await _edit_admin_msg(
        callback,
        f"\n\n✅ Оплата подтверждена: {format_money(credited)}\n"
        f"💸 Педагогу — аванс {format_money(payout.amount)} за {_period_label(payout.period_month).lower()}",
    )
    logger.info("Админ %s: %s — %d руб. зачтено, аванс педагогу %s", callback.from_user.id, action_id, credited,
                action.held_by)
    await callback.answer("Оплата зачтена, аванс записан")
    await _after_credit(callback, action, student, credited, client_repo, cloudkassir_service)


@router.callback_query(F.data.startswith("pnay:"), PaymentDecider())
async def cb_action_reject(
    callback: CallbackQuery, user: User, student_repo: StudentRepository, pending_repo=None,
) -> None:
    action_id = (callback.data or "").split(":", 1)[-1]
    action = await pending_repo.get_by_id(action_id) if pending_repo else None
    if action is None or not await payment_events.may_decide(user, action.student_id):
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    if action.held_by and not user.is_admin:
        await callback.answer("Деньги у педагога — решает администратор", show_alert=True)
        return
    if not await claim_action(pending_repo, action_id, REJECTED, callback.from_user.id):
        await _edit_admin_msg(callback, "\n\n↩️ Уже обработано — повтор не учтён")
        await callback.answer("Эта заявка уже обработана", show_alert=True)
        return
    student = await student_repo.get_by_id(action.student_id)
    name = student.name if student else action.student_name
    await _edit_admin_msg(callback, "\n\n❌ Оплата не подтверждена")
    addr = parse_addr(action.parent_addr) if action.parent_addr else None
    if addr is not None:
        await resolve_notifier(callback.bot).send(
            addr,
            f"❌ Оплата за {_period_label(action.period_month)} ({name}) не подтверждена школой.\n"
            f"Проверьте сумму или свяжитесь со школой.",
            rows=bill_back_rows(action.student_id, action.period_month),
        )
    logger.info("Админ %s отклонил %s", callback.from_user.id, action_id)
    await callback.answer("Не подтверждено")
