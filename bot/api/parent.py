"""HTTP API кабинета родителя Telegram Mini App — /api/parent/*.

Тонкий слой над теми же сервисами, что и бот: суммы и остатки считает
`PaymentService` (`ledger_for`, `student_lesson_marks`), дневник — `DiaryService`,
поэтому кабинет, бот и MAX всегда показывают одно и то же. Родитель видит только
своих детей (`students.parent_tg_ids`; в мини-приложении MAX — `students.parent_max_ids`, вход
`Authorization: max <initData>`, решение владельца 14.10.2026).

Оплата: онлайн через ЮКассу (ссылка открывается прямо из кабинета) и «наличные»
(уведомление администратору, как в боте). Реквизиты и СБП показываются текстом —
чек по ним родитель присылает в бот, там его подтверждает администратор.

Авторизация — `Authorization: tma <initData>`; для локальной разработки `dev`.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from aiohttp import web

from bot.api.parent_payments import register_payment_routes
from bot.api.common import (
    auth_max_id, auth_tg_id, dp_get as _dp_get, find_child as _child, json_response as _json, max_user_name, student_competitions,
)
from bot.utils.attendees import student_duration
from bot.utils.groups import lesson_group_title
from bot.services import activity, payment_ledger
from bot.api.homework import homework_title, short
from bot.services.diary_service import place_icon
from bot.services.kindergarten import clean_value, kindergarten_group_names
from bot.services import birthdays, dance_rank
from bot.services import parent_unlink
from bot.services.parent_notifier import MAX, TG, fmt_addr
from bot.services.parent_views import cash_options, history_hidden, visible_periods
from bot.repositories.pending_action_repo import KIND_RECEIPT
from bot.services.pending_queue import KIND_CASH
from bot.utils.dates import current_period
from bot.utils.notify import notify
from config.settings import settings

logger = logging.getLogger(__name__)

PREFIX = "/api/parent"


def _visible_periods(count: int) -> list:
    """Месяцы для родителя: не раньше PARENT_BILLS_SINCE_PERIOD (до него — архив школы)."""
    return visible_periods(count)


def _hidden(period: str) -> bool:
    return history_hidden(period)


def register_parent_api(app: web.Application, dp, bot=None) -> None:
    student_repo = dp["student_repo"]
    payment_repo = dp["payment_repo"]
    teacher_repo = dp["teacher_repo"]
    group_repo = dp["group_repo"]
    user_repo = dp["user_repo"]
    client_repo = dp["client_repo"]
    payment_service = dp["payment_service"]
    diary_service = _dp_get(dp, "diary_service")

    def parent_only(handler):
        """Родитель = его адрес есть у ученика: Telegram (`parent_tg_ids`) или MAX (`parent_max_ids`).
        Обработчик получает адрес `("tg"|"max", id)` — по нему заявки, уведомления, «кто привязан», отвязка."""
        async def wrapped(request: web.Request) -> web.Response:
            tg_id = auth_tg_id(request)
            max_id = auth_max_id(request) if tg_id is None else None
            if tg_id is None and max_id is None:
                return _json({"error": "unauthorized"}, status=401)
            addr = (TG, tg_id) if tg_id is not None else (MAX, max_id)
            children = await student_repo.get_by_parent(addr)
            if not children:
                return _json({"error": "forbidden"}, status=403)
            try:
                return await handler(request, addr, children)
            except web.HTTPException:
                raise
            except Exception as exc:
                logger.exception("Parent API %s: %s", request.path, exc)
                return _json({"error": "internal"}, status=500)
        return wrapped

    async def _open_payments() -> list:
        pending_repo = _dp_get(dp, "pending_repo")
        if pending_repo is not None:
            try:
                return [a for a in await pending_repo.get_open() if a.kind in (KIND_CASH, KIND_RECEIPT)]
            except Exception as exc:
                logger.warning("Кабинет родителя: очередь решений недоступна: %s", exc)
        return []

    def _pending_payment(action, addr) -> dict:
        result = {"kind": action.kind, "amount": action.amount, "ym": action.period_month, "method": action.method}
        if action.kind == KIND_RECEIPT and action.parent_addr == fmt_addr(addr) and action.receipt_match is False:
            result.update(receiptAmount=action.receipt_amount, receiptGrouped=action.receipt_group)
            if action.receipt_group_claimed is not None:
                result["receiptClaimed"] = action.receipt_group_claimed
        return result

    async def _totals(student, period: str) -> dict:
        # только посчитать: строку-остаток пересчитывает сама оплата (pay), а запись на каждом открытии сводки
        # стоила 0,3–0,5 с на начисление и лишние запросы к таблице
        ledgers = await payment_service.ledger_for(student, period, sync=False)
        accrued, paid, rest = payment_ledger.ledger_totals(ledgers)
        return {"accrued": accrued, "paid": paid, "rest": rest}

    # ── профиль и сводка ─────────────────────────────────────────────────
    async def _kg(children) -> dict:
        """student_id → садовые группы школы, где ребёнок занимается (пусто — не садовый)."""
        groups = {g.group_id: g for g in await group_repo.get_all(include_archived=True)}
        return {s.student_id: await kindergarten_group_names(s.student_id, dp["student_group_repo"], groups)
                for s in children}

    async def me(request: web.Request, addr, children) -> web.Response:
        student_group_repo = dp["student_group_repo"]
        kg = await _kg(children)
        name = ""
        for s in children:                               # имя родителя — из карточки клиента школы
            if s.client_id:
                client = await client_repo.get_by_id(s.client_id)
                if client and client.name:
                    name = client.name
                    break
        return _json({
            "tgId": addr[1] if addr[0] == TG else None, "platform": addr[0], "name": name, "period": current_period(),
            "historySince": settings.parent_bills_since_period,   # раньше этого месяца экранов нет
            "children": [{
                "id": s.student_id, "name": s.name,
                "kindergarten": bool(kg[s.student_id]), "kgroup": s.kindergarten_group,
                # наличные: где-то приняты и предпочтительны, где-то не принимаются вовсе
                **dict(zip(("cashAllowed", "cashPreferred"),
                           await cash_options(s.student_id, student_group_repo), strict=False)),
            } for s in children],
            "methods": {
                "yookassa": bool(settings.yookassa_shop_id and settings.yookassa_secret_key),
                "cash": bool(settings.payment_cash_enabled),
                "bank": bool(settings.payment_bank_details),
                "sbp": bool(settings.payment_sbp_details),
            },
        })

    async def home(request: web.Request, addr, children) -> web.Response:
        """Сводка «Мои дети»: требует внимания (оплатить, ждёт подтверждения, новые оценки) →
        занятия (месяц и сегодня) → месяц по ребёнку (начислено / оплачено)."""
        period = current_period()
        today = date.today().isoformat()
        # заявленные наличные и присланные чеки, которые администратор ещё не подтвердил
        open_actions = await _open_payments()
        teachers = {t.teacher_id: t.name for t in await teacher_repo.get_all()}
        groups = {g.group_id: g.name for g in await group_repo.get_all(include_archived=True)}
        kids, rest_total = [], 0
        kg = await _kg(children)
        hw_numbers = await diary_service.homework_numbers() if diary_service is not None else {}
        for s in children:
            months = []
            for ym in _visible_periods(3):
                t = await _totals(s, ym)
                if t["accrued"] or t["paid"]:
                    months.append({"ym": ym, **t})
            rest = sum(m["rest"] for m in months)
            rest_total += rest
            month_lessons = [] if _hidden(period) else (
                await payment_service.student_lesson_marks(s.student_id, period)).lessons
            grades = []
            if diary_service is not None and s.is_athlete:      # оценки педагога за последнюю неделю
                for e in await diary_service.entries_for_student(s.student_id, days=7):
                    if e.grade:
                        grades.append({"date": e.date, "grade": e.grade, "topics": list(e.topics or []),
                                       "teacher": teachers.get(e.graded_by, ""), "comment": e.grade_comment or ""})
            if diary_service is not None:                       # оценки за домашние задания — всем детям
                week_ago = (date.today() - timedelta(days=7)).isoformat()
                for t in await diary_service.student_tasks(s.student_id):
                    if t.grade and t.graded_at[:10] >= week_ago:
                        title = homework_title(hw_numbers.get(t.batch_id, 0), t.created_at)
                        grades.append({"date": t.graded_at[:10], "grade": t.grade,
                                       "topics": [f"{title}: {short(t.exercise)}"],
                                       "teacher": teachers.get(t.teacher_id, ""), "comment": t.grade_comment,
                                       "homework": True, "scale": settings.homework_scale(t.teacher_id)})
            grades.sort(key=lambda g: g["date"], reverse=True)
            kids.append({
                "id": s.student_id, "name": s.name, "rest": rest,
                "thisMonth": next((m for m in months if m["ym"] == period), None),
                "months": months,
                "unpaid": [m for m in months if m["rest"]],              # закрытые месяцы первыми
                "pending": [_pending_payment(a, addr) for a in open_actions if a.student_id == s.student_id],
                "grades": grades,
                "parents": len(s.parent_addrs),                            # «Кто привязан» — p.family
                # группа в детском саду: родитель указывает сам (решение владельца 10.10.2026)
                "kindergarten": bool(kg[s.student_id]), "kgroup": s.kindergarten_group,
                "lessons": {
                    "month": len(month_lessons),
                    "minutes": sum(student_duration(ls, s.student_id) for ls in month_lessons),   # своя длительность (сад: 35)
                    "last": max((ls.date for ls in month_lessons), default=None),
                    "today": [{"type": ls.type.value, "durationMin": student_duration(ls, s.student_id),
                               "teacher": teachers.get(ls.teacher_id, ls.teacher_name),
                               "group": lesson_group_title(ls, groups)}
                              for ls in month_lessons if ls.date == today],
                },
            })
        return _json({"period": period, "today": today, "rest": rest_total, "children": kids})

    # ── счета ────────────────────────────────────────────────────────────
    async def bills(request: web.Request, addr, children) -> web.Response:
        sid = request.query.get("student") or ""
        student = _child(children, sid) or children[0]
        months = []
        for ym in _visible_periods(6):
            t = await _totals(student, ym)
            if t["accrued"] or t["paid"]:
                months.append({"ym": ym, **t})
        return _json({"student": {"id": student.student_id, "name": student.name}, "months": months})

    async def bill(request: web.Request, addr, children) -> web.Response:
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        period = request.match_info["ym"]
        if _hidden(period):
            return _json({"error": "not_found"}, status=404)
        ledgers = await payment_service.ledger_for(student, period, sync=False)    # просмотр — без записи остатка
        rows = []
        for key, ledger in sorted(ledgers.items(), key=lambda kv: kv[1].name):
            marks = payment_ledger.lesson_marks(
                ledger.items, ledger.paid,
                payment_ledger.paid_lesson_ids(
                    await payment_repo.get_by_student_and_period(student.student_id, period),
                ).get(key, set()),
            )
            rows.append({
                "key": key, "name": ledger.name, "subscription": ledger.subscription,
                "accrued": ledger.accrued, "paid": ledger.paid, "rest": ledger.remainder,
                "overpaid": ledger.overpaid,
                "lessons": [{"id": m["lesson_id"], "date": m["date"], "durationMin": m["duration_min"],
                             "amount": m["amount"], "paid": m["paid"],
                             "type": m.get("lesson_type") or ""}      # group | pair | soloist
                            for m in marks],
            })
        # Педагоги с прямой оплатой: в счёте видны как все (занятия и суммы),
        # но их строки не выбираются и в «К оплате» не входят — платят им лично.
        # Расчёт общий с ботом и MAX (`PaymentService.direct_pay_rows`).
        for direct in await payment_service.direct_pay_rows(student.student_id, period):
            rows.append({
                "key": f"DIRECT:{direct.teacher_id}", "name": direct.name, "subscription": False,
                "direct": True,                       # платит родитель лично педагогу
                "accrued": direct.total, "paid": 0, "rest": 0, "overpaid": 0,
                "lessons": [{"id": item.lesson_id, "date": item.date, "durationMin": item.duration_min,
                             "amount": item.amount, "paid": None, "type": "individual"}
                            for item in direct.lessons],
            })
        accrued, paid, rest = payment_ledger.ledger_totals(ledgers)
        pending = [_pending_payment(a, addr) for a in await _open_payments()
                   if a.student_id == student.student_id and a.period_month == period and a.kind == KIND_RECEIPT]
        return _json({
            "student": {"id": student.student_id, "name": student.name}, "period": period,
            "rows": rows, "accrued": accrued, "paid": paid, "rest": rest, "pending": pending,
        })

    # ── занятия и дневник ────────────────────────────────────────────────
    async def lessons(request: web.Request, addr, children) -> web.Response:
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        period = request.query.get("ym") or current_period()
        if _hidden(period):
            return _json({"student": {"id": student.student_id, "name": student.name},
                          "period": period, "lessons": []})
        month = await payment_service.student_lesson_marks(student.student_id, period)
        teachers = {t.teacher_id: t.name for t in await teacher_repo.get_all()}
        groups = {g.group_id: g.name for g in await group_repo.get_all(include_archived=True)}
        out = []
        for ls in month.lessons:                      # экран «Занятия» — расписание, без денег
            out.append({
                "id": ls.lesson_id, "date": ls.date, "durationMin": student_duration(ls, student.student_id),
                "type": ls.type.value, "teacherId": ls.teacher_id,
                "teacher": teachers.get(ls.teacher_id, ls.teacher_name),
                "group": lesson_group_title(ls, groups),
            })
        return _json({
            "student": {"id": student.student_id, "name": student.name}, "period": period,
            "lessons": out,
        })

    # ── «💬 Написать руководителю» (решение владельца 11.11.2026) ─────────────
    async def feedback_list(request: web.Request, addr, children) -> web.Response:
        from bot.services import parent_feedback
        repo = _dp_get(dp, "feedback_repo")
        rows = await repo.get_for_parent(fmt_addr(addr)) if repo is not None else []
        return _json({"kinds": parent_feedback.kinds_view(), "maxLen": parent_feedback.MAX_LEN,
                      "items": parent_feedback.view(rows)})

    async def feedback_send(request: web.Request, addr, children) -> web.Response:
        from bot.services import parent_feedback
        repo = _dp_get(dp, "feedback_repo")
        if repo is None:
            return _json({"error": "unavailable"}, status=503)
        body = await request.json()
        student = _child(children, str(body.get("studentId") or (children[0].student_id if len(children) == 1 else "")))
        if student is None:
            return _json({"error": "not_found"}, status=404)
        try:
            row = await parent_feedback.submit(
                feedback_repo=repo, user_repo=user_repo, student_repo=student_repo,
                student_group_repo=_dp_get(dp, "student_group_repo"), group_repo=group_repo, client_repo=client_repo,
                bot=bot, addr=addr, student=student, kind=str(body.get("kind") or ""), text=body.get("text"))
        except parent_feedback.RateLimited:
            return _json({"error": "rate_limited"}, status=429)
        except ValueError as exc:
            return _json({"error": str(exc)}, status=400)
        return _json({"ok": True, "id": row.feedback_id})

    async def diary(request: web.Request, addr, children) -> web.Response:
        if diary_service is None:
            return _json({"error": "unavailable"}, status=503)
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        period = request.query.get("ym") or current_period()
        if _hidden(period):
            return _json({"student": {"id": student.student_id, "name": student.name}, "period": period,
                          "athlete": student.is_athlete, "stats": {"sessions": 0, "minutes": 0, "points": 0,
                          "avgGrade": None, "byTopic": {}}, "place": None, "placeIcon": "", "entries": [], "openTasks": []})
        entries = await diary_service.entries_for_student(student.student_id, period=period)
        tasks = await diary_service.tasks_map(student.student_id)
        st = await diary_service.stats(student.student_id, period)
        board = await diary_service.leaderboard(period)
        row = next((r for r in board if r.student_id == student.student_id), None)
        teachers = {t.teacher_id: t.name for t in await teacher_repo.get_all()}
        hw_numbers = await diary_service.homework_numbers()
        all_groups = {g.group_id: g for g in await group_repo.get_all(include_archived=True)}
        dance = dance_rank.profile(student, await dance_rank.in_ballroom_group(
            student.student_id, dp["student_group_repo"], all_groups))
        return _json({
            "student": {"id": student.student_id, "name": student.name}, "period": period,
            "athlete": student.is_athlete,      # кабинет спортсмена заведён — дневник ведётся
            # класс и разряд бальника — цель ребёнка-спортсмена (решение владельца 08.11.2026)
            "dance": dance, "birth": birthdays.view(student, dance["ballroom"]),
            "competitions": await student_competitions(dp, student.student_id),   # результаты турниров ФТСАРР (10.11.2026)
            "stats": {"sessions": st.sessions, "minutes": st.total_minutes, "points": st.points,
                      "avgGrade": st.avg_grade, "byTopic": st.by_topic},
            "place": row.place if row else None, "placeIcon": place_icon(row.place) if row else "",
            "entries": [{"id": e.entry_id, "date": e.date, "minutes": e.minutes,
                         "topics": list(e.topics or []), "comment": e.comment, "grade": e.grade,
                         "gradeComment": e.grade_comment,
                         "gradedBy": teachers.get(e.graded_by, ""),
                         "tasks": [tasks[t].exercise for t in (e.task_ids or []) if t in tasks]}
                        for e in sorted(entries, key=lambda e: e.date, reverse=True)],
            "openTasks": [{"exercise": t.exercise, "minutes": t.minutes, "comment": t.comment}
                          for t in await diary_service.open_tasks(student.student_id)],
            # все задания педагогов (домашние группе и спортсмену) с оценкой за выполнение — 15.10.2026
            "homework": [{"id": t.task_id, "exercise": t.exercise, "minutes": t.minutes, "comment": t.comment,
                          "teacher": teachers.get(t.teacher_id, ""), "createdAt": t.created_at, "status": t.status,
                          "grade": t.grade, "gradeComment": t.grade_comment, "gradedAt": t.graded_at,
                          "number": hw_numbers.get(t.batch_id, 0), "scale": settings.homework_scale(t.teacher_id),
                          "videos": len(t.videos)}            # видео выполнения от спортсмена (02.11.2026)
                         for t in (await diary_service.student_tasks(student.student_id))[:30]],
        })

    # ── кто привязан к ребёнку и заявка на отвязку лишних (общая логика с MAX — parent_unlink) ──
    async def family(request: web.Request, addr, children) -> web.Response:
        """Кто привязан к каждому ребёнку: имя и @ник (Telegram), мессенджер, когда привязан,
        ждёт ли заявка на отвязку. Чужие tg_id наружу не отдаём — строку адресует `key`."""
        return _json({"children": await parent_unlink.family_view(
            children, addr, bot, client_repo, _dp_get(dp, "pending_repo"), _dp_get(dp, "activity_repo"),
            settings.bot_token)})

    async def unlink_request(request: web.Request, addr, children) -> web.Response:
        """Попросить отвязать другого родителя: решает администратор (решение владельца 06.10.2026)."""
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        status, action = await parent_unlink.submit_unlink(
            student, addr, str(body.get("key") or ""), str(body.get("reason") or ""),
            tg_bot=bot, user_repo=user_repo, client_repo=client_repo, pending_repo=_dp_get(dp, "pending_repo"),
            activity_repo=_dp_get(dp, "activity_repo"), secret=settings.bot_token,
            # из MAX имени через Bot API не узнать — берём его из данных входа мини-приложения
            requester_info={"name": max_user_name(request).split(" @")[0], "username": ""} if addr[0] == MAX else None)
        if status == "ok":
            return _json({"ok": True, "id": action.action_id})
        if status == "already":
            return _json({"error": "already", "id": action.action_id}, status=409)
        return _json({"error": status}, status={"self": 400, "not_found": 404}.get(status, 503))

    async def child_kgroup(request: web.Request, addr, children) -> web.Response:
        """Родитель указывает группу ребёнка в детском саду — номер или название (решение владельца 10.10.2026)."""
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        if not (await _kg([student]))[student.student_id]:
            return _json({"error": "not_kindergarten", "message": "Ребёнок не в садовой группе"}, status=400)
        try:
            body = await request.json()
        except Exception:
            body = None
        value = clean_value((body or {}).get("value"))
        if value is None:
            return _json({"error": "too_long", "message": "Не длиннее 40 символов"}, status=400)
        await student_repo.update_kindergarten_group(student.student_id, value, actor=addr[1] if addr[0] == TG else 0,
                                                     who="родитель" if addr[0] == TG else "родитель (MAX)")
        return _json({"ok": True, "value": value})

    async def unlink(request: web.Request, addr, children) -> web.Response:
        """«Это не мой ребёнок»: родитель сам снимает ошибочную привязку (решение владельца 03.10.2026).
        Снимается только его адрес; администраторам — сообщение, чтобы заметить и ошибку, и злоупотребление."""
        student = _child(children, request.match_info["sid"])
        if student is None:
            return _json({"error": "not_found"}, status=404)
        if not await student_repo.remove_parent(student.student_id, addr):
            return _json({"error": "not_found"}, status=404)
        # адрес мог быть и в карточке клиента — по нему уходили бы счета чужого ребёнка
        await parent_unlink.drop_client_addr(student_repo, client_repo, student, addr)
        where = f"{'Telegram' if addr[0] == TG else 'MAX'} {addr[1]}"
        await activity.record(activity.STUDENT, f"Родитель отвязался сам: {student.student_id} · {where}",
                              actor=addr[1] if addr[0] == TG else 0, ref=student.student_id)
        if bot is not None:
            await notify(bot, [u.tg_id for u in await user_repo.get_admins()],
                         f"↩️ Родитель отвязался от ученика\nУченик: {student.name}\n{where.replace(' ', ': ', 1)}\n"
                         f"Причина: «это не мой ребёнок» в кабинете. Если ошибка — привяжите заново ссылкой группы.")
        left = len(children) - 1
        logger.info("Кабинет родителя: %s отвязался от %s, осталось детей: %d", fmt_addr(addr), student.student_id, left)
        return _json({"ok": True, "left": left})

    routes = [
        ("GET", "/me", me), ("GET", "/home", home), ("DELETE", "/children/{sid}", unlink),
        ("GET", "/family", family), ("POST", "/children/{sid}/unlink-request", unlink_request),
        ("PUT", "/children/{sid}/kgroup", child_kgroup),
        ("GET", "/bills", bills), ("GET", "/bill/{sid}/{ym}", bill),
        ("GET", "/lessons/{sid}", lessons), ("GET", "/diary/{sid}", diary),
        ("GET", "/feedback", feedback_list), ("POST", "/feedback", feedback_send),
    ]
    for method, path, handler in routes:
        app.router.add_route(method, PREFIX + path, parent_only(handler))
    register_payment_routes(app, dp, parent_only, PREFIX, bot)
    logger.info("Parent API зарегистрирован: %d маршрутов на %s", len(routes), PREFIX)
