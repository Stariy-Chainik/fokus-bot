"""Оплаты в кабинете администратора: подтверждение, счёт ученика, должники.

Маршруты /api/admin/{pay,payments,bill,debtors}. Суммы и отметки считает PaymentService; зачёт идёт под общим
замком `payment_lock` ученика и месяца.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, cast

from aiohttp import web

from bot.api.common import billing_mode as _mode, dp_get as _dp_get, json_response as _json
from bot.handlers.admin.bills.helpers import _send_bill_to_parents, _student_group_names
from bot.services import payment_ledger
from bot.services.payment_methods import ADMIN_MANUAL
from bot.services.payment_service import payment_lock
from bot.services.pending_queue import rest_for_keys, settle_actions
from bot.services.rosters import group_members
from bot.utils.dates import current_period
from bot.utils.locks import InProgressGuard
from config.settings import settings
from bot.services.parent_notifier import notify_payment_confirmed

logger = logging.getLogger(__name__)

_confirming = InProgressGuard()


def _bill_summary(bills: dict, payments: list) -> dict:
    """Итоги счёта месяца: начислено / оплачено / остаток (read-only, без синхронизации строк)."""
    paid_map = payment_ledger.paid_sums(payments)
    total = sum(agg.total for agg in bills.values())
    paid = sum(min(paid_map.get(key, 0), agg.total) for key, agg in bills.items())
    rest = sum(max(agg.total - paid_map.get(key, 0), 0) for key, agg in bills.items())
    return {"total": total, "paid": paid, "rest": rest}


async def student_bill(payment_service, payment_repo, student_id: str, period: str) -> tuple[dict, dict]:
    bills = await payment_service.compute_bills_for_student_period(student_id, period)
    payments = await payment_repo.get_by_student_and_period(student_id, period)
    return bills, _bill_summary(bills, payments)


def register_payment_routes(app: web.Application, dp, guard, prefix: str, bot=None) -> None:
    student_repo = dp["student_repo"]
    group_repo = dp["group_repo"]
    branch_repo = dp["branch_repo"]
    student_group_repo = dp["student_group_repo"]
    payment_repo = dp["payment_repo"]
    payment_service = dp["payment_service"]
    client_repo = dp["client_repo"]

    async def pay_breakdown(request: web.Request, user) -> web.Response:
        """Оплаты месяца: филиалы → группы → ученики (плитка «Не оплатили за …»)."""
        from bot.services.payment_breakdown import month_breakdown
        return _json(await month_breakdown(dp, request.query.get("ym") or current_period()))

    # ── подтверждение оплаты ─────────────────────────────────────────────
    async def pay_groups(request: web.Request, user) -> web.Response:
        branches = sorted(await branch_repo.get_all(), key=lambda b: b.name)
        groups = await group_repo.get_all()
        counts: dict[str, int] = {}
        for gids in (await student_group_repo.get_map_by_student()).values():
            for gid in gids:
                counts[gid] = counts.get(gid, 0) + 1
        out = []
        for b in branches:
            out.append({"id": b.branch_id, "name": b.name, "groups": [
                {"id": g.group_id, "name": g.name, "mode": _mode(g), "price": g.price_full,
                 "students": counts.get(g.group_id, 0)}
                for g in sorted(groups, key=lambda g: (g.sort_order, g.name)) if g.branch_id == b.branch_id
            ]})
        return _json({"branches": out})

    async def pay_students(request: web.Request, user) -> web.Response:
        period = request.query.get("ym") or current_period()
        group_id = request.query.get("group") or ""
        if group_id:
            members = await group_members(student_repo, student_group_repo, group_id)
        else:
            members = sorted(await student_repo.get_all(), key=lambda s: s.name.lower())
        # одна карта «начислено/оплачено» на всех: счёт по каждому ученику отдельно («Все ученики» —
        # 150 расчётов по всем занятиям) открывал экран несколько секунд
        ledger = await payment_service.compute_ledger_map(since_period=period, until_period=period)
        totals: dict[str, dict] = {}
        for (sid, _tid, ym), (accrued, paid) in ledger.items():
            if ym != period:
                continue
            t = totals.setdefault(sid, {"total": 0, "paid": 0, "rest": 0})
            t["total"] += accrued
            t["paid"] += min(paid, accrued)
            t["rest"] += max(accrued - paid, 0)
        out = [{"id": s.student_id, "name": s.name, **totals.get(s.student_id, {"total": 0, "paid": 0, "rest": 0})}
               for s in members]
        return _json({"period": period, "students": out})

    async def pay_student(request: web.Request, user) -> web.Response:
        sid = request.match_info["sid"]
        period = request.query.get("ym") or current_period()
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        ledgers = await payment_service.ledger_for(student, period)
        positions = []
        for key, ledger in ledgers.items():
            positions.append({
                "key": key, "name": ledger.name, "group": ledger.group, "subscription": ledger.subscription,
                "accrued": ledger.accrued, "paid": ledger.paid, "remainder": ledger.remainder,
                "paidRows": [{"id": p.payment_id, "amount": p.total_amount, "date": (p.paid_at or "")[:10],
                              "method": p.payment_method or ""} for p in ledger.paid_rows],
                "pending": {"id": ledger.pending.payment_id, "amount": ledger.pending.total_amount} if ledger.pending else None,
                "unpaidLessons": sum(1 for m in payment_ledger.lesson_marks(
                    ledger.items, ledger.paid, payment_ledger.linked_ids(ledger.paid_rows)) if not m["paid"]),
            })
        return _json({"student": {"id": sid, "name": student.name}, "period": period, "positions": positions})

    async def pay_marks(request: web.Request, user) -> web.Response:
        sid = request.match_info["sid"]
        period = request.query.get("ym") or current_period()
        key = request.query.get("key", "")
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        marks, ledger = await payment_service.teacher_lesson_marks(student, period, key)
        if ledger is None:
            return _json({"error": "not_found"}, status=404)
        return _json({
            "student": {"id": sid, "name": student.name}, "period": period,
            "ledger": {"key": key, "name": ledger.name, "group": ledger.group,
                       "accrued": ledger.accrued, "paid": ledger.paid, "remainder": ledger.remainder},
            "marks": [{"lessonId": m["lesson_id"], "date": m["date"], "durationMin": m["duration_min"],
                       "amount": m["amount"], "paid": m["paid"], "lessonType": m.get("lesson_type")} for m in marks],
        })

    async def pay_confirm(request: web.Request, user) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json({"error": "bad_request"}, status=400)
        sid, period, key = body.get("studentId"), body.get("periodMonth"), body.get("key")
        amount = body.get("amount")
        method = body.get("method") or ADMIN_MANUAL
        lessons = [x for x in (body.get("lessonIds") or []) if isinstance(x, str)]
        if not all(isinstance(x, str) and x for x in (sid, period, key)) or not isinstance(amount, int) or amount <= 0:
            return _json({"error": "bad_request"}, status=400)
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        async with payment_lock(sid, period):             # общий замок с педагогом и очередью решений
            # экран мог устареть (оплату уже отметил другой админ или педагог): лишнее не проводим молча
            rest = rest_for_keys(await payment_service.ledger_for(student, period), [key])
            if amount > rest and not bool(body.get("force")):
                return _json({"error": "overpay", "needsConfirm": True, "amount": amount, "rest": rest}, status=409)
            credited, rows = await payment_service.record_payment(
                sid, student.name, period, amount, user.tg_id, [key], "отмечено вручную", method,
                lesson_ids=lessons,
            )
        logger.info("Mini App: админ %s отметил оплату %d руб.: %s %s %s", user.tg_id, credited, sid, period, key)
        # заявка родителя (наличные/чек), которую покрыла эта отметка, уходит из «Ждут решения»
        await settle_actions(_dp_get(dp, "pending_repo"), payment_service, student, period, credited, user.tg_id)
        await notify_payment_confirmed(_dp_get(dp, "notifier"), student, period, credited)
        return _json({"credited": credited, "rows": rows, "overpaid": max(0, credited - rest)})

    async def pay_cancel(request: web.Request, user) -> web.Response:
        """«Убрать оплату»: снять ошибочную отметку — строка удаляется, остаток месяца пересчитывается."""
        pid = request.match_info["pid"]
        row = await payment_service.cancel_payment(pid, user.tg_id, (request.query.get("reason") or "")[:120])
        if row is None:
            return _json({"error": "not_found", "message": "Оплата не найдена или уже снята"}, status=404)
        logger.info("Mini App: админ %s снял оплату %s — %d ₽, %s %s", user.tg_id, pid, row.total_amount,
                    row.student_id, row.period_month)
        return _json({"ok": True, "amount": row.total_amount, "studentId": row.student_id, "period": row.period_month})

    async def pay_confirm_invoice(request: web.Request, user) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json({"error": "bad_request"}, status=400)
        payment_id = body.get("paymentId")
        method = body.get("method") or ADMIN_MANUAL
        if not isinstance(payment_id, str) or not payment_id:
            return _json({"error": "bad_request"}, status=400)
        if payment_id in _confirming:
            return _json({"error": "in_progress"}, status=409)
        _confirming.add(payment_id)
        try:
            payment = await payment_repo.get_by_id(payment_id)
            ok = await payment_service.confirm_payment(payment_id, user.tg_id, method)
        finally:
            _confirming.discard(payment_id)
        if ok and payment is not None:
            student = await student_repo.get_by_id(payment.student_id)
            await settle_actions(_dp_get(dp, "pending_repo"), payment_service, student, payment.period_month,
                                 payment.total_amount, user.tg_id)
            await notify_payment_confirmed(_dp_get(dp, "notifier"), student, payment.period_month, payment.total_amount)
        return _json({"ok": ok})

    # ── счёт ученика ─────────────────────────────────────────────────────
    async def bill(request: web.Request, user) -> web.Response:
        sid = request.match_info["sid"]
        period = request.query.get("ym") or current_period()
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        bills, summary = await student_bill(payment_service, payment_repo, sid, period)
        pay_rows = await payment_repo.get_by_student_and_period(sid, period)
        paid_map, linked = payment_ledger.paid_sums(pay_rows), payment_ledger.paid_lesson_ids(pay_rows)
        rows = []
        for key, agg in bills.items():
            paid = paid_map.get(key, 0)
            rows.append({
                "key": key, "name": agg.name, "group": getattr(agg, "group", False), "subscription": agg.subscription,
                "total": agg.total, "paid": min(paid, agg.total), "rest": max(agg.total - paid, 0),
                # галочки в счёте нажимаются: lessonId — чтобы отметить оплату именно за эти занятия
                "items": [{"lessonId": m["lesson_id"], "date": m["date"], "durationMin": m["duration_min"],
                           "amount": m["amount"], "paid": m["paid"]}
                          for m in payment_ledger.lesson_marks(agg.items, paid, linked.get(key, set()))],
            })
        # Прямая оплата видна в счёте, но не входит в выбор оплаты и сбор школы.
        direct_rows = []
        for direct in await payment_service.direct_pay_rows(sid, period):
            direct_rows.append({
                "teacherId": direct.teacher_id, "name": direct.name, "total": direct.total,
                "items": [{"lessonId": item.lesson_id, "date": item.date, "durationMin": item.duration_min,
                           "amount": item.amount} for item in direct.lessons],
            })
        return _json({
            "student": {"id": sid, "name": student.name}, "period": period,
            "groups": await _student_group_names(sid, student_group_repo, group_repo),
            "rows": rows, "directRows": direct_rows, **summary,
        })

    async def bill_send(request: web.Request, user) -> web.Response:
        if bot is None:
            return _json({"error": "bot_unavailable"}, status=503)
        sid = request.match_info["sid"]
        period = request.query.get("ym") or current_period()
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        group_names = await _student_group_names(sid, student_group_repo, group_repo)
        result = await _send_bill_to_parents(
            cast(Any, SimpleNamespace(bot=bot)), student, period, group_names, payment_service, client_repo,
        )
        if result.skip_reason == "settled":
            return _json({"error": "nothing_to_send", "message": "Счёт уже оплачен"}, status=409)
        if result.skip_reason:
            return _json({"error": "nothing_to_send"}, status=409)
        return _json({"recipients": result.recipients, "sentTo": result.sent_to})

    # ── должники ─────────────────────────────────────────────────────────
    async def debtors(request: web.Request, user) -> web.Response:
        period = current_period()
        debt_map = await payment_service.compute_debt_map(since_period=settings.debtors_since_period or None)
        students_by_id = {s.student_id: s for s in await student_repo.get_all()}
        groups_of = await student_group_repo.get_map_by_student()          # для фильтра по филиалу/группе
        out = []
        for sid, months in debt_map.items():
            s = students_by_id.get(sid)
            if s is None or not months:
                continue
            closed = sum(a for ym, a in months.items() if ym < period)
            out.append({"id": sid, "name": s.name, "months": dict(sorted(months.items())),
                        "closedTotal": closed, "currentTotal": months.get(period, 0), "hasParent": bool(s.parent_addrs),
                        "groups": list(groups_of.get(sid, []))})
        out.sort(key=lambda r: (-r["closedTotal"], -r["currentTotal"], r["name"]))
        return _json({"period": period, "debtors": out})

    for method, path, handler in (
        ("GET", "/pay/breakdown", pay_breakdown),
        ("GET", "/pay/groups", pay_groups),
        ("GET", "/pay/students", pay_students),
        ("GET", "/pay/student/{sid}", pay_student),
        ("GET", "/pay/marks/{sid}", pay_marks),
        ("POST", "/pay/confirm", pay_confirm),
        ("POST", "/pay/confirm-invoice", pay_confirm_invoice),
        ("DELETE", "/payments/{pid}", pay_cancel),
        ("GET", "/bill/{sid}", bill),
        ("POST", "/bill/{sid}/send", bill_send),
        ("GET", "/debtors", debtors),
    ):
        app.router.add_route(method, prefix + path, guard(handler))
