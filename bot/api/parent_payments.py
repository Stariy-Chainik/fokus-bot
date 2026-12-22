"""Оплата и приём чека в кабинете родителя — /api/parent/{pay,receipt}."""
from __future__ import annotations

import asyncio
import logging
from base64 import b64encode

from aiohttp import web
from aiogram.types import BufferedInputFile

from bot.api.common import dp_get as _dp_get, find_child as _child, json_response as _json
from bot.utils.bill_format import payment_purpose
from bot.services import payment_ledger, receipt_check
from bot.services.parent_notifier import MAX, fmt_addr
from bot.screens.adapters import to_aiogram_markup
from bot.services.parent_views import (
    breakdown_lines, receipt_caption, unpaid_for,
    admin_confirm_rows, cash_notice, client_contact, history_hidden, qr_png,
)
from bot.services.payment_methods import CASH
from bot.repositories.pending_action_repo import KIND_RECEIPT
from bot.services.pending_queue import KIND_CASH, open_receipt, queue_action, recent_online_payment
from bot.utils.dates import current_period, display_period, period_label
from bot.utils.notify import notify
from config.settings import settings

logger = logging.getLogger(__name__)

_RECEIPT_MAX_BYTES = 15 * 1024 * 1024     # чек с телефона — до 15 МБ
_pay_locks: dict[str, "asyncio.Lock"] = {}       # ученик → замок оплаты (двойное нажатие)


def register_payment_routes(app: web.Application, dp, guard, prefix: str, bot=None) -> None:
    payment_repo = dp["payment_repo"]
    user_repo = dp["user_repo"]
    client_repo = dp["client_repo"]
    payment_service = dp["payment_service"]

    def _return_url(addr) -> str:
        """После оплаты ЮКассы — обратно в тот мессенджер, откуда платили (MAX — в чат бота MAX)."""
        if addr[0] != MAX:
            return ""
        from bot.max.render import ME
        return f"https://max.ru/{ME['username']}" if ME.get("username") else ""

    # ── оплата ───────────────────────────────────────────────────────────
    async def pay_months(student, periods: list, method: str, addr) -> web.Response:
        """«Оплатить всё»: наличные или реквизиты сразу за несколько месяцев (весь остаток каждого).

        Зачёт идёт по месяцам, поэтому наличные — по заявке на месяц (администратору по сообщению на
        месяц), реквизиты — общая сумма и общее назначение платежа; чек потом прикрепляется один раз
        за все месяцы (`/receipt` с `periods`)."""
        due = {}
        for ym in sorted(set(periods)):
            ledgers = await payment_service.ledger_for(student, ym)
            amount = sum(v.remainder for v in ledgers.values())
            if amount > 0:
                due[ym] = (amount, ledgers)
        if not due:
            return _json({"error": "nothing_to_pay"}, status=409)
        total = sum(a for a, _ in due.values())
        if method in ("yookassa", "ysbp"):                # один платёж ЮКассы за все месяцы
            if not (settings.yookassa_shop_id and settings.yookassa_secret_key):
                return _json({"error": "payments_disabled"}, status=503)
            phone, email = await client_contact(student, client_repo)
            try:
                url, payment_id = await payment_service.create_yookassa_payment(
                    student.student_id, student.name, sorted(due)[0], total, sbp=(method == "ysbp"),
                    customer_phone=phone, customer_email=email, return_url=_return_url(addr), periods=sorted(due),
                )
            except Exception as exc:
                logger.error("Кабинет родителя: ошибка платежа ЮКасса за %d мес.: %s", len(due), exc)
                return _json({"error": "payment_failed"}, status=502)
            if bot is not None:
                from bot.services.payment_watcher import start_payment_watch
                start_payment_watch(payment_id, student.student_id, student.name, sorted(due)[0],
                                    payment_service, bot, user_repo, parent_addr=addr, periods=sorted(due))
            logger.info("Кабинет родителя: платёж ЮКасса %s ₽ за %d мес. — %s", total, len(due), student.student_id)
            return _json({"url": url, "amount": total, "months": len(due)})
        if method == "cash":
            if bot is None:
                return _json({"error": "bot_unavailable"}, status=503)
            pending_repo = _dp_get(dp, "pending_repo")
            admins = [u.tg_id for u in await user_repo.get_admins()]
            notified = new = 0
            for ym, (amount, ledgers) in due.items():
                try:
                    open_cash = [a for a in await pending_repo.get_open() if a.student_id == student.student_id
                                 and a.period_month == ym and a.kind == KIND_CASH] if pending_repo is not None else []
                except Exception:
                    open_cash = []
                if open_cash:
                    continue                                      # за этот месяц уже заявлено
                from bot.utils.format import format_money
                breakdown = "\n".join(f"  • {v.name} — {format_money(v.remainder)}" for v in ledgers.values() if v.remainder)
                pids = ".".join(str(v.pending_pid) for v in ledgers.values() if v.pending_pid)
                action = await queue_action(pending_repo, KIND_CASH, student, ym, amount=amount, method=CASH,
                                            parent_addr=fmt_addr(addr))
                rows = admin_confirm_rows(student.student_id, ym, pids, False, addr, amount, CASH,
                                          action_id=action.action_id if action else "")
                await notify(bot, admins, cash_notice(student.name, ym, amount, breakdown),
                             reply_markup=to_aiogram_markup(rows))
                notified += len(admins)
                new += 1
            logger.info("Кабинет родителя: наличные за %d мес., %s ₽ — %s", len(due), total, student.student_id)
            return _json({"ok": True, "amount": total, "months": len(due), "notified": notified,
                          "duplicate": new == 0})
        details = settings.payment_bank_details if method == "bank" else settings.payment_sbp_details
        purpose = f"Оплата занятий, {student.name.strip()}, " + ", ".join(display_period(ym) for ym in due)
        return _json({"amount": total, "months": len(due), "periods": list(due), "qr": "",
                      "details": details.replace("\\n", "\n") + f"\n\nНазначение платежа (скопируйте):\n{purpose}",
                      "hint": "После перевода прикрепите один чек — он будет отправлен за все месяцы."})

    async def pay(request: web.Request, addr, children) -> web.Response:
        """method=yookassa|ysbp — ссылка на оплату; cash — уведомление администратору.

        keys/lessonIds — что именно оплачивают: начисления и выбранные занятия.
        Один ученик — одна оплата за раз: двойное нажатие «наличными» иначе создавало две заявки.
        """
        try:
            body = await request.json()
        except Exception:
            return _json({"error": "bad_request"}, status=400)
        sid = str((body or {}).get("studentId") or "")
        if len(_pay_locks) > 512:
            for k in [k for k, lk in _pay_locks.items() if not lk.locked() and k != sid]:
                _pay_locks.pop(k, None)
        lock = _pay_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            return await _pay(body, addr, children)

    async def _pay(body, addr, children) -> web.Response:
        student = _child(children, (body or {}).get("studentId") or "")
        period = (body or {}).get("ym") or current_period()
        method = (body or {}).get("method") or "yookassa"
        keys = [k for k in ((body or {}).get("keys") or []) if isinstance(k, str)]
        lesson_ids = [x for x in ((body or {}).get("lessonIds") or []) if isinstance(x, str)]
        if student is None:
            return _json({"error": "not_found"}, status=404)
        periods = [x for x in ((body or {}).get("periods") or []) if isinstance(x, str) and not history_hidden(x)]
        if len(periods) >= 2 and method in ("cash", "bank", "sbp", "ysbp", "yookassa"):
            return await pay_months(student, periods, method, addr)

        ledgers = await payment_service.ledger_for(student, period)
        chosen = {k: v for k, v in ledgers.items() if not keys or k in keys}
        # плательщик мог отметить отдельные занятия: у такой позиции берём только их,
        # у остальных — весь остаток (абонемент всегда целиком)
        picked = set(lesson_ids)
        amount = 0
        for key, ledger in chosen.items():
            marks = payment_ledger.lesson_marks(ledger.items, ledger.paid, payment_ledger.linked_ids(ledger.paid_rows))
            mine = [m for m in marks if m["lesson_id"] in picked and not m["paid"]]
            if mine:
                amount += sum(m["amount"] for m in mine)
                await payment_service.set_payment_intent(student, period, key, [m["lesson_id"] for m in mine])
            else:
                amount += ledger.remainder
                if ledger.pending and ledger.pending.lesson_ids:      # снимаем прошлое намерение
                    await payment_service.set_payment_intent(student, period, key, [])
        if amount <= 0:
            return _json({"error": "nothing_to_pay"}, status=409)

        from bot.utils.format import format_money
        breakdown = "\n".join(f"  • {v.name} — {format_money(v.remainder)}" for v in chosen.values() if v.remainder)
        if method == "cash":
            if bot is None:
                return _json({"error": "bot_unavailable"}, status=503)
            # повторный тап (запрос к таблицам идёт несколько секунд) не должен слать
            # админам второе уведомление: одна открытая заявка на ученика и месяц
            pending_repo = _dp_get(dp, "pending_repo")
            if pending_repo is not None:
                try:
                    already = [a for a in await pending_repo.get_open()
                               if a.student_id == student.student_id and a.period_month == period
                               and a.kind == KIND_CASH]
                except Exception:
                    already = []
                if already:
                    logger.info("Кабинет родителя: наличные уже заявлены (%s) — повтор не шлём",
                                already[0].action_id)
                    return _json({"ok": True, "amount": already[0].amount,
                                  "notified": 0, "duplicate": True})
            # админу — те же кнопки, что из бота: подтверждает он одним нажатием,
            # частичная оплата зачитывается только на выбранные строки-остатки
            open_keys = [k for k, v in ledgers.items() if v.remainder > 0]
            partial = len(chosen) < len(open_keys) or amount < sum(v.remainder for v in chosen.values())
            pids = ".".join(str(v.pending_pid) for v in chosen.values() if v.pending_pid)
            action = await queue_action(pending_repo, KIND_CASH, student, period,
                                        amount=amount, method=CASH, parent_addr=fmt_addr(addr),
                                        teacher_keys=list(chosen) if partial else None)
            rows = admin_confirm_rows(student.student_id, period, pids, partial,
                                      addr, amount, CASH,
                                      action_id=action.action_id if action else "")
            text = cash_notice(student.name, period, amount, breakdown)
            admins = [u.tg_id for u in await user_repo.get_admins()]
            await notify(bot, admins, text, reply_markup=to_aiogram_markup(rows))
            logger.info("Кабинет родителя: наличные %s ₽ — %s %s", amount, student.student_id, period)
            return _json({"ok": True, "amount": amount, "notified": len(admins)})

        if method in ("yookassa", "ysbp"):
            if not (settings.yookassa_shop_id and settings.yookassa_secret_key):
                return _json({"error": "payments_disabled"}, status=503)
            await payment_service.get_or_create_invoices_for_student_period(student, period)
            phone, email = await client_contact(student, client_repo)
            try:
                url, payment_id = await payment_service.create_yookassa_payment(
                    student.student_id, student.name, period, amount, sbp=(method == "ysbp"),
                    customer_phone=phone, customer_email=email, return_url=_return_url(addr),
                    teacher_ids=list(chosen) if keys else None,
                    lesson_ids=lesson_ids or None,
                )
            except Exception as exc:
                logger.error("Кабинет родителя: ошибка платежа ЮКасса: %s", exc)
                return _json({"error": "payment_failed"}, status=502)
            if bot is not None:
                from bot.services.payment_watcher import start_payment_watch
                start_payment_watch(payment_id, student.student_id, student.name, period,
                                    payment_service, bot, user_repo, parent_addr=addr,
                                    teacher_ids=list(chosen) if keys else None)
            logger.info("Кабинет родителя: платёж %s ₽ — %s %s", amount, student.student_id, period)
            return _json({"url": url, "amount": amount})

        if method in ("bank", "sbp"):
            details = (settings.payment_bank_details if method == "bank" else settings.payment_sbp_details)
            qr = qr_png(student.name, period, amount) if method == "bank" else None
            details = details.replace("\\n", "\n") + f"\n\nНазначение платежа (скопируйте):\n{payment_purpose(student.name, period)}"
            return _json({"amount": amount, "details": details,
                          "qr": ("data:image/png;base64," + b64encode(qr).decode()) if qr else "",
                          "hint": "После перевода прикрепите чек кнопкой ниже — администратор подтвердит оплату."})
        return _json({"error": "bad_request", "message": "Неизвестный способ оплаты"}, status=400)

    async def receipt(request: web.Request, addr, children) -> web.Response:
        """Чек об оплате по реквизитам/СБП из кабинета: multipart (studentId, ym, method, amount, file).

        Файл уходит администраторам в Telegram с теми же кнопками, что чек из бота, и ставится
        в очередь решений с file_id — в кабинете администратора чек виден картинкой.
        `periods` («2026-09,2026-10») — один чек за несколько месяцев сразу: на каждый месяц своя заявка
        на его остаток (оплата зачитывается по месяцам), администратору — по сообщению на месяц.
        """
        if bot is None:
            return _json({"error": "bot_unavailable"}, status=503)
        try:
            form = await request.post()
        except Exception:
            return _json({"error": "bad_request"}, status=400)
        student = _child(children, str(form.get("studentId") or ""))
        period = str(form.get("ym") or current_period())
        method = str(form.get("method") or "bank")
        upload = form.get("file")
        if student is None or method not in ("bank", "sbp") or not hasattr(upload, "file"):
            return _json({"error": "bad_request"}, status=400)
        data = upload.file.read()
        if not data or len(data) > _RECEIPT_MAX_BYTES:
            return _json({"error": "file_too_big" if data else "bad_request"}, status=400)
        ctype = (upload.content_type or "").lower()
        is_image = ctype.startswith("image/")
        if not is_image and ctype != "application/pdf":
            return _json({"error": "bad_file_type"}, status=400)
        try:
            amount = int(str(form.get("amount") or 0))
        except ValueError:
            amount = 0
        filename = upload.filename or ("receipt.jpg" if is_image else "receipt.pdf")
        if not str(form.get("force") or ""):
            online = await recent_online_payment(payment_repo, student.student_id)
            if online is not None:                      # чек ЮКассы после СБП онлайн — платёж уже зачтён
                return _json({"error": "online_recent", "amount": online.total_amount, "ym": online.period_month,
                              "periodLabel": period_label(online.period_month)}, status=409)
        admins = [u.tg_id for u in await user_repo.get_admins()]

        periods = [x for x in str(form.get("periods") or "").split(",") if x and not history_hidden(x)]
        multiple = len(periods) >= 2
        actions = []

        async def submit(period: str, amount: int) -> dict:
            """Один месяц: заявка в очередь и сообщения админам. {"error"} — отказ, иначе итог для родителя."""
            pending_repo = _dp_get(dp, "pending_repo")
            if await open_receipt(pending_repo, student.student_id, period):
                return {"ok": True, "duplicate": True, "amount": amount, "notified": 0}
            if amount <= 0:
                amount, _ = await unpaid_for(student, period, payment_service)
            bills = await payment_service.compute_bills_for_student_period(student.student_id, period)
            ledgers = await payment_service.ledger_for(student, period)
            caption = receipt_caption(method, student.name, period, amount,
                                      "\n".join(breakdown_lines(bills, list(bills), ledgers=ledgers)))
            if not admins:
                return {"error": "bot_unavailable"}

            async def send(admin_id: int, markup):
                payload = BufferedInputFile(data, filename=filename)
                if is_image:
                    return await bot.send_photo(admin_id, payload, caption=caption, reply_markup=markup)
                return await bot.send_document(admin_id, payload, caption=caption, reply_markup=markup)

            # первому админу — без кнопок, чтобы получить file_id для очереди; затем кнопки по номеру решения
            first, file_id, file_type = None, "", "photo" if is_image else "document"
            try:
                first = await send(admins[0], None)
                file_id = (first.photo[-1].file_id if is_image else first.document.file_id) if first else ""
            except Exception as exc:
                logger.warning("Кабинет родителя: чек не ушёл админу %s: %s", admins[0], exc)
            action = await queue_action(pending_repo, KIND_RECEIPT, student, period, amount=amount,
                                        method=method, parent_addr=fmt_addr(addr), file_id=file_id, file_type=file_type,
                                        defer_receipt_check=multiple)
            if multiple and action is not None:
                actions.append(action)
            rows = admin_confirm_rows(student.student_id, period, "", False, addr, amount, method,
                                      action_id=action.action_id if action else "")
            markup = to_aiogram_markup(rows)
            sent = 0
            if first is not None:
                try:
                    await bot.edit_message_reply_markup(chat_id=admins[0], message_id=first.message_id, reply_markup=markup)
                    sent += 1
                except Exception as exc:
                    logger.warning("Кабинет родителя: кнопки к чеку не добавились: %s", exc)
            for admin_id in admins[1:]:
                try:
                    await send(admin_id, markup)
                    sent += 1
                except Exception as exc:
                    logger.warning("Кабинет родителя: чек не ушёл админу %s: %s", admin_id, exc)
            logger.info("Кабинет родителя: чек %s ₽ — %s %s (%s), админов: %d", amount, student.student_id, period, method, sent)
            return {"ok": True, "amount": amount, "notified": sent}

        if multiple:
            results = []
            for ym in periods:
                due, _ = await unpaid_for(student, ym, payment_service)
                if due > 0:
                    results.append(await submit(ym, due))
            receipt_check.schedule_group(actions)
            if not results:
                return _json({"error": "nothing_to_pay"}, status=409)
            if any("error" in r for r in results):
                return _json({"error": "bot_unavailable"}, status=503)
            return _json({"ok": True, "months": len(results), "amount": sum(r["amount"] for r in results),
                          "notified": sum(r["notified"] for r in results),
                          "duplicate": all(r.get("duplicate") for r in results)})
        result = await submit(period, amount)
        if "error" in result:
            return _json({"error": result["error"]}, status=503)
        return _json(result)

    for method, path, handler in (
        ("POST", "/pay", pay),
        ("POST", "/receipt", receipt),
    ):
        app.router.add_route(method, prefix + path, guard(handler))
