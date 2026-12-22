"""HTTP API кабинета администратора Telegram Mini App — /api/admin/*.

Тонкий слой над сервисами бота: суммы, остатки и отметки оплат считает тот же
PaymentService, что и Telegram-экраны, поэтому Mini App и бот всегда сходятся.
Авторизация — `Authorization: tma <initData>` (подпись Telegram проверяется на
каждый запрос) и роль admin из листа users. Для локальной разработки без
Telegram — `MINIAPP_DEV_TG_ID` + заголовок `Authorization: dev` (на проде пусто).
"""
from __future__ import annotations

import logging
import re
from datetime import date

from aiohttp import web

from bot.api.admin_activity import activity_count, register_activity_routes
from bot.api.admin_payments import register_payment_routes, student_bill
from bot.api.common import auth_tg_id, billing_mode as _mode, dp_get as _dp_get, json_response as _json, student_competitions
from bot.utils.groups import lesson_group_title
from bot.models.enums import LessonType, PaymentStatus
from bot.services.kindergarten import is_kindergarten_group
from bot.services import birthdays, schedule_pilot
from bot.services.dance_rank import is_ballroom_group, profile as dance_profile
from bot.services.payment_collection import debtors_summary, lesson_collection, period_collection, subscription_collection
from bot.services.student_flow import month_flow
from bot.services.profit_service import calculate_profit_lesson
from bot.services.student_service import has_short_tariff
from bot.utils.attendees import parse_attendees
from bot.utils.dates import current_period, last_periods, prev_period
from config.settings import settings
from bot.services.subscription_frequency import frequency_info, set_frequency

logger = logging.getLogger(__name__)

PREFIX = "/api/admin"
_background: set = set()          # фоновые задачи API (обход турниров) — ссылка, чтобы сборщик не отменил


def register_admin_api(app: web.Application, dp, bot=None) -> None:
    user_repo = dp["user_repo"]
    student_repo = dp["student_repo"]
    teacher_repo = dp["teacher_repo"]
    group_repo = dp["group_repo"]
    student_group_repo = dp["student_group_repo"]
    lesson_repo = dp["lesson_repo"]
    override_repo = dp["subscription_override_repo"]
    payment_repo = dp["payment_repo"]
    submission_repo = dp["submission_repo"]
    payment_service = dp["payment_service"]
    student_service = dp["student_service"]
    salary_service = dp["salary_service"]
    profit_service = dp["profit_service"]

    def admin_only(handler):
        async def wrapped(request: web.Request) -> web.Response:
            tg_id = auth_tg_id(request)
            if tg_id is None:
                return _json({"error": "unauthorized"}, status=401)
            user = await user_repo.get_by_tg_id(tg_id)
            if user is None or not user.is_admin:
                return _json({"error": "forbidden"}, status=403)
            try:
                return await handler(request, user)
            except web.HTTPException:
                raise
            except Exception as exc:
                logger.exception("Admin API %s: %s", request.path, exc)
                return _json({"error": "internal"}, status=500)
        return wrapped

    async def _groups_by_id() -> dict:
        return {g.group_id: g for g in await group_repo.get_all(include_archived=True)}

    # ── профиль и сводка ─────────────────────────────────────────────────
    async def me(request: web.Request, user) -> web.Response:
        # имя — из карточки педагога, если админ ведёт занятия (для приветствия в кабинете)
        teacher = await teacher_repo.get_by_id(user.teacher_id) if user.teacher_id else None
        return _json({"tgId": user.tg_id, "isAdmin": user.is_admin, "teacherId": user.teacher_id,
                      "name": teacher.name if teacher else ""})

    async def home(request: web.Request, user) -> web.Response:
        """Сводка: «требует внимания» (должники) → «сегодня» (занятия дня) → «месяц» (сбор оплат, прибыль).

        `?ym=` — плитки месяца (сбор оплат и прибыль) за прошлый месяц; должники и «сегодня» — всегда от текущего."""
        current = current_period()
        ym = request.query.get("ym") or ""
        period = ym if re.fullmatch(r"\d{4}-\d{2}", ym) and ym <= current else current
        prev = prev_period(current)
        ledger = await payment_service.compute_ledger_map(since_period=settings.debtors_since_period or None)
        collected = period_collection(ledger, period)
        subs = subscription_collection(ledger, period)
        lesson_col = lesson_collection(ledger, period)
        group_names = {g.group_id: g.name for g in await group_repo.get_all(include_archived=True)}
        teacher_names = {t.teacher_id: t.name for t in await teacher_repo.get_all()}
        debtors_count, debtors_total = debtors_summary(ledger, current)
        today = date.today().isoformat()
        lessons_today = [ls for ls in await lesson_repo.get_all() if ls.date == today]
        day = await profit_service.get_lesson_summary(today)      # только занятия дня
        month = await profit_service.get_month_summary(period)    # как экран «Прибыль»
        pilots = _dp_get(dp, "schedule_pilots")
        schedule_today = None
        if pilots is not None:
            m_today = schedule_pilot.moscow_today()
            pending_total = 0
            pending_teachers: list[str] = []
            for tid, pilot in pilots.by_teacher.items():
                p_cnt, _ = await pilot.today_summary(m_today)
                if p_cnt:
                    pending_total += p_cnt
                    pending_teachers.append(teacher_names.get(tid, tid))
            schedule_today = {"pending": pending_total, "teachers": sorted(pending_teachers)}
        return _json({
            "today": today, "period": period, "currentPeriod": current, "prevPeriod": prev,
            "canRecalculate": payment_service.subscription_recalculations is not None,
            "scheduleToday": schedule_today,
            "debtorsCount": debtors_count, "debtorsTotal": debtors_total,
            "lessonsToday": len(lessons_today), "todayTeachers": await _today_by_teacher(lessons_today),
            "incomeToday": day.total_income, "profitToday": day.profit,
            "pendingTotal": collected.rest,
            "collected": {"accrued": collected.accrued, "paid": collected.paid,
                          "rest": collected.rest, "percent": collected.percent,
                          # сколько учеников ещё не оплатили текущий месяц (плитка «К оплате»)
                          "unpaidStudents": len({k[0] for k, (a, pd) in ledger.items() if k[2] == period and a > pd})},
            "incomeMonth": month.total_income, "salaryMonth": month.salary, "profitMonth": month.profit,
            # диаграмма «Абонементы: собрано из плана» по группам за месяц (решение владельца 11.10.2026)
            "subscriptions": {
                "plan": sum(r[0] for r in subs.values()), "fact": sum(r[1] for r in subs.values()),
                "groups": sorted(({"id": gid, "name": group_names.get(gid, gid), "plan": p, "fact": f,
                                   "students": n, "paidFull": full} for gid, (p, f, n, full) in subs.items()),
                                 key=lambda x: (-x["plan"], x["name"])),
            },
            # та же диаграмма по занятиям (групповые по посещению и индивидуальные) — по педагогам
            "lessons": {
                "plan": sum(r[0] for r in lesson_col.values()), "fact": sum(r[1] for r in lesson_col.values()),
                "groups": sorted(({"id": tid, "name": teacher_names.get(tid, tid), "plan": p, "fact": f,
                                   "students": n, "paidFull": full} for tid, (p, f, n, full) in lesson_col.items()),
                                 key=lambda x: (-x["plan"], x["name"])),
            },
            "studentsCount": len(await student_repo.get_all()),
            "flow": (await _flow(period)).counts,                   # плитки «пришли / ушли» (16.10.2026)
            "activityToday": await activity_count(dp, today),
            "competitions": await _competition_month(period),       # плитка «🏆 Турниры» (10.11.2026)
            # колокольчик «События»: новые с последнего просмотра (?seen= — ts последнего просмотренного события)
            "activityNew": await activity_count(dp, request.query.get("seen") or today, strict=bool(request.query.get("seen"))),
        })

    FLOW_MONTHS = 6                                   # помесячная статистика на экране «Движение учеников»

    async def _flow_data(since: str) -> tuple:
        """Составы групп, лента событий с месяца `since` и имена — один раз на все месяцы."""
        repo = _dp_get(dp, "activity_repo")
        events: list = []
        if repo is not None:
            try:
                # с прошлого месяца: день ухода «со следующего месяца» записан месяцем раньше
                events = await repo.since(f"{prev_period(since)}-01")
            except Exception as exc:                  # лента вспомогательная — сводка важнее
                logger.warning("Лента изменений недоступна: %s", exc)
        return (await dp["student_group_repo"].get_all(), events,
                {s.student_id: s.name for s in await student_repo.get_all(include_archived=True)},
                {g.group_id: g.name for g in await group_repo.get_all(include_archived=True)})

    async def _flow(period: str):
        """Движение учеников за месяц: составы групп + лента событий месяца (`student_flow.month_flow`)."""
        return month_flow(period, *await _flow_data(period))

    async def flow(request: web.Request, user) -> web.Response:
        """Экран «Движение учеников»: пришли в школу / ушли за месяц + те же числа по последним месяцам
        (переводы между группами не показываются — решение владельца 16.10.2026)."""
        current = current_period()
        ym = request.query.get("ym") or ""
        period = ym if re.fullmatch(r"\d{4}-\d{2}", ym) and ym <= current else current
        months = sorted({*last_periods(FLOW_MONTHS), period}, reverse=True)
        data = await _flow_data(min(months))
        reports = {m: month_flow(m, *data) for m in months}
        return _json({**reports[period].as_dict(),
                      "months": [{"ym": m, **reports[m].counts} for m in months]})

    async def _today_by_teacher(lessons_today: list) -> list[dict]:
        """Раскрывающийся список на сводке: педагог → его занятия за сегодня и прибыль школы.

        Деньги считаются как на экране «Прибыль» (`calculate_profit_lesson`): абонементные
        занятия без выручки в суммы не входят, но в списке видны — они тоже «отмечены сегодня».
        """
        teachers = {t.teacher_id: t for t in await teacher_repo.get_all()}
        groups = await _groups_by_id()
        students = {s.student_id: s.name for s in await student_repo.get_all(include_archived=True)}
        blocks: dict[str, dict] = {}
        for ls in sorted(lessons_today, key=lambda x: x.recorded_at or ""):
            t = teachers.get(ls.teacher_id)
            prow = calculate_profit_lesson(ls, t) if t else None
            if ls.type == LessonType.GROUP:
                who = [students.get(e.student_id, e.student_id) for e in parse_attendees(ls.attendees or "")]
                title = lesson_group_title(ls, groups, "Группа")
            else:
                who = [n for n in (ls.student_1_name, ls.student_2_name, ls.student_3_name, ls.student_4_name) if n]
                title = " + ".join(who) or "Занятие"
            block = blocks.setdefault(ls.teacher_id, {
                "id": ls.teacher_id, "name": t.name if t else ls.teacher_name, "lessons": 0,
                "income": 0, "salary": 0, "profit": 0, "owner": bool(prow and prow.owner_income) or False,
                "ownerIncome": 0, "items": [],
            })
            block["lessons"] += 1
            if prow is not None:
                block["income"] += prow.income
                block["salary"] += prow.salary
                block["ownerIncome"] += prow.owner_income
                block["owner"] = block["owner"] or prow.owner_income > 0
            block["items"].append({
                "id": ls.lesson_id, "type": ls.type.value, "title": title, "durationMin": ls.duration_min,
                "attendees": len(who) if ls.type == LessonType.GROUP else 0,
                "billable": prow is not None,
                "income": prow.income if prow else 0,
                "salary": (prow.salary or prow.owner_income) if prow else 0,
            })
        for block in blocks.values():
            block["profit"] = block["income"] - block["salary"]
        return sorted(blocks.values(), key=lambda x: (-x["lessons"], x["name"]))

    # ── ученики ──────────────────────────────────────────────────────────
    async def students(request: web.Request, user) -> web.Response:
        """Список с фильтрами: q — по имени, branch — id филиала, group — id группы,
        noparent=1 — без родителя в боте, debt=1 — с долгом за закрытые месяцы (как в «Должниках»)."""
        q = request.query.get("q", "").strip().lower()
        branch_id = request.query.get("branch", "").strip()
        group_id = request.query.get("group", "").strip()
        no_parent = request.query.get("noparent") == "1"
        with_debt = request.query.get("debt") == "1"
        archived_only = request.query.get("archived") == "1"          # «📦 Архив»: только ушедшие
        groups = await _groups_by_id()
        by_student = await student_group_repo.get_map_by_student()
        debtors: set[str] = set()
        if with_debt:
            period = current_period()
            debt_map = await payment_service.compute_debt_map(since_period=settings.debtors_since_period or None)
            debtors = {sid for sid, m in debt_map.items() if any(ym < period and amt > 0 for ym, amt in m.items())}
        out = []
        for s in sorted(await student_repo.get_all(include_archived=archived_only), key=lambda x: x.name.lower()):
            if archived_only != bool(s.archived):
                continue
            gids = by_student.get(s.student_id, [])
            in_branch = not branch_id or any(g in groups and groups[g].branch_id == branch_id for g in gids)
            if (q and q not in s.name.lower()) or (group_id and group_id not in gids) or not in_branch \
                    or (no_parent and s.parent_addrs) or (with_debt and s.student_id not in debtors):
                continue
            out.append({
                "id": s.student_id, "name": s.name,
                "groups": [groups[g].name for g in gids if g in groups],
                "hasParent": bool(s.parent_addrs), "isAthlete": s.is_athlete, "archived": s.archived,
            })
        return _json({"students": out, "total": len(await student_repo.get_all())})

    async def student_lessons(request: web.Request, user) -> web.Response:
        """Занятия ученика за месяц (?ym=) — `student_lessons.month_lessons`."""
        sid = request.match_info["sid"]
        student = await student_repo.get_by_id(sid)
        if student is None:
            return _json({"error": "not_found"}, status=404)
        from bot.api.student_lessons import month_lessons
        d = await month_lessons(dp, sid, request.query.get("ym") or current_period())
        return _json({"student": {"id": sid, "name": student.name}, **d})

    async def _competition_month(period: str) -> dict:
        """Плитка сводки: сколько турниров и наших пар за месяц."""
        from bot.services import competition_results
        repo = _dp_get(dp, "competition_result_repo")
        rows = await repo.get_by_period(period) if repo is not None else []
        comps = competition_results.competitions_view(rows)
        return {"count": len(comps), "pairs": sum(len(c["pairs"]) for c in comps), "results": len(rows)}

    async def competitions(request: web.Request, user) -> web.Response:
        """Экран «🏆 Турниры»: турниры месяца с нашими парами (решение владельца 10.11.2026)."""
        from bot.services import competition_results
        ym = request.query.get("ym") or ""
        period = ym if re.fullmatch(r"\d{4}-\d{2}", ym) else current_period()
        repo, scans = _dp_get(dp, "competition_result_repo"), _dp_get(dp, "competition_scan_repo")
        rows = await repo.get_by_period(period) if repo is not None else []
        names = {s.student_id: s.name for s in await student_repo.get_all(include_archived=True)}
        last = max((sc.scanned_at for sc in await scans.get_all()), default="") if scans is not None else ""
        return _json({"period": period, "scanning": competition_results.sync_running(), "lastScan": last,
                      "competitions": competition_results.competitions_view(rows, names)})

    async def competitions_sync(request: web.Request, user) -> web.Response:
        """«🔄 Обновить»: обход турниров месяца (`?ym=`, иначе текущий и прошлый) фоном; идёт другой — 409 busy."""
        import asyncio
        from bot.services import competition_results
        ym = request.query.get("ym") or ""
        months = [ym] if re.fullmatch(r"\d{4}-\d{2}", ym) else competition_results.months_back(settings.ftsarr_lookback_months)
        if competition_results.sync_running():
            return _json({"error": "busy"}, status=409)
        task = asyncio.create_task(competition_results.sync(dp, months, bot=bot, force=bool(request.query.get("force"))))
        _background.add(task)
        task.add_done_callback(_background.discard)
        logger.info("Обход турниров ФТСАРР запущен администратором %s: %s", user.tg_id, months)
        return _json({"ok": True, "months": months})

    async def student_card(request: web.Request, user) -> web.Response:
        sid = request.match_info["sid"]
        card = await student_service.get_student_card(sid)
        if card is None:
            return _json({"error": "not_found"}, status=404)
        period = current_period()
        months = []
        for ym in last_periods(3):
            _, summary = await student_bill(payment_service, payment_repo, sid, ym)
            months.append({"period": ym, **summary})
        debt = sum(m["rest"] for m in months if m["period"] < period)
        s = card.student
        all_groups = {g.group_id: g for g in await dp["group_repo"].get_all(include_archived=True)}
        # история оплат в карточке (решение владельца 21.10.2026): последние 5 зачтённых платежей, как в «Истории оплат»
        paid_rows = sorted((p for p in await dp["payment_repo"].get_all()
                            if p.student_id == sid and p.status == PaymentStatus.PAID),
                           key=lambda p: (p.paid_at or "", p.period_month), reverse=True)
        recent = [{"id": p.payment_id, "period": p.period_month, "teacherId": p.teacher_id,
                   "teacherName": p.teacher_name or p.teacher_id, "amount": p.total_amount, "paidAt": p.paid_at,
                   "method": p.payment_method or "", "comment": p.comment or "", "byTgId": p.confirmed_by_tg_id}
                  for p in paid_rows[:5]]
        ballroom = any(g.group is not None and is_ballroom_group(g.group) for g in card.groups)
        return _json({
            "id": s.student_id, "name": s.name, "tier": getattr(s.group_tier, "value", str(s.group_tier)),
            "partner": {"id": card.partner.student_id, "name": card.partner.name} if card.partner else None,
            "client": {"id": card.client.client_id, "name": card.client.name, "phone": card.client.phone} if card.client else None,
            "parents": [{"platform": a[0], "id": a[1]} for a in s.parent_addrs],
            "isAthlete": s.is_athlete,
            "athlete": {"tg": bool(s.athlete_tg_id), "max": bool(s.athlete_max_id)},   # кабинет спортсмена по мессенджерам
            # группа в детском саду — у детей садовых групп школы (решение владельца 10.10.2026)
            "kindergarten": any(g.group is not None and is_kindergarten_group(g.group) for g in card.groups),
            "kgroup": s.kindergarten_group,
            # класс и разряд — у учеников бальных групп (решение владельца 08.11.2026)
            "dance": dance_profile(s, ballroom),
            # дата рождения — возраст и возрастная группа ФТСАРР у бальников (решение владельца 08.11.2026)
            "birth": birthdays.view(s, ballroom),
            "competitions": await student_competitions(dp, sid),   # результаты турниров ФТСАРР (решение владельца 10.11.2026)
            "teachers": card.teacher_names,
            "groups": [{"id": g.group_id, "name": g.group.name if g.group else g.group_id,
                        "branch": g.branch_name, "mode": _mode(g.group) if g.group else None,
                        "hasShort": has_short_tariff(g.group),                            # где тариф вообще есть
                        **(await _frequency(sid, g.group))} for g in card.groups],
            "months": months, "debt": debt,
            "recentPayments": recent, "paymentsTotal": len(paid_rows),
            # архив (решение владельца 21.10.2026): дата ухода и группы, откуда снят («ушёл с октября»)
            "archived": s.archived,
            "left": [{"id": sg.group_id, "name": all_groups[sg.group_id].name if sg.group_id in all_groups else sg.group_id,
                      "leftPeriod": sg.left_period}
                     for sg in await student_group_repo.get_all() if sg.student_id == sid and sg.left_period],
        })

    async def _frequency(sid: str, group) -> dict:
        return await frequency_info(override_repo, sid, group)

    async def student_frequency(request: web.Request, user) -> web.Response:
        """PUT {groupId, times: 2|3, since: YYYY-MM} — см. bot/services/subscription_frequency.py."""
        try:
            body = await request.json()
        except Exception:
            return _json({"error": "bad_request"}, status=400)
        ok = await set_frequency(override_repo, request.match_info["sid"], body.get("groupId"), body.get("times"),
                                 str(body.get("since") or ""), user.tg_id)
        return _json({"ok": True} if ok else {"error": "bad_request"}, status=200 if ok else 400)

    # ── педагоги ─────────────────────────────────────────────────────────
    async def teachers(request: web.Request, user) -> web.Response:
        prev = prev_period(current_period())
        groups = await _groups_by_id()
        tg_rows = await dp["teacher_group_repo"].get_all()
        out = []
        for t in sorted(await teacher_repo.get_all(), key=lambda x: x.name.lower()):
            submitted = await submission_repo.get_by_teacher_and_period(t.teacher_id, prev)
            gids = [r.group_id for r in tg_rows if r.teacher_id == t.teacher_id]
            out.append({
                "id": t.teacher_id, "name": t.name,
                "groups": [groups[g].name for g in gids if g in groups],
                "submittedPrev": submitted is not None,
                "isOwner": t.teacher_id in settings.owner_teacher_id_set,
                "directPay": t.teacher_id in settings.direct_pay_teacher_id_set,
            })
        return _json({"teachers": out, "prevPeriod": prev,
                      "periodSubmit": settings.teacher_period_submit_enabled})   # 🟢/🔴 только при включённой сдаче

    async def teacher_card(request: web.Request, user) -> web.Response:
        tid = request.match_info["tid"]
        t = await teacher_repo.get_by_id(tid)
        if t is None:
            return _json({"error": "not_found"}, status=404)
        period = current_period()
        groups = await _groups_by_id()
        gids = [r.group_id for r in await dp["teacher_group_repo"].get_all() if r.teacher_id == tid]
        # Внутренняя пометка только в защищённом API администратора, не в данных кабинета педагога.
        admin_notes = []
        for gid in gids:
            if gid not in groups or settings.salary_duration_group_map.get(gid) != 45:
                continue
            rate = settings.group_salary_rate(gid, date.today().isoformat())
            if rate is not None:
                amount = f"{rate:,}".replace(",", "\u202f")
                admin_notes.append(f"{groups[gid].name} — {amount} ₽ за занятие независимо от длительности")
        subs = (sorted({s.period_month for s in await submission_repo.get_by_teacher(tid)}, reverse=True)
                if settings.teacher_period_submit_enabled else [])       # сдача выключена — блока нет
        return _json({
            "id": t.teacher_id, "name": t.name, "tgId": t.tg_id,
            "specialization": t.specialization,
            "rates": {"group": t.rate_group, "teacher": t.rate_for_teacher, "student": t.rate_for_student},
            "groups": [{"id": g, "name": groups[g].name} for g in gids if g in groups],
            "adminNotes": admin_notes,
            "submitted": subs, "period": period,
            "salary": await salary_service.total_for(t, period),
            "isOwner": tid in settings.owner_teacher_id_set,
            "directPay": tid in settings.direct_pay_teacher_id_set,
            "periodSubmit": settings.teacher_period_submit_enabled,
        })

    routes = [
        ("GET", "/me", me), ("GET", "/home", home), ("GET", "/flow", flow),
        ("GET", "/students", students), ("GET", "/students/{sid}", student_card),
        ("GET", "/students/{sid}/lessons", student_lessons), ("PUT", "/students/{sid}/frequency", student_frequency),
        ("GET", "/teachers", teachers), ("GET", "/teachers/{tid}", teacher_card),
        ("GET", "/competitions", competitions), ("POST", "/competitions/sync", competitions_sync),
    ]
    for method, path, handler in routes:
        app.router.add_route(method, PREFIX + path, admin_only(handler))
    from bot.api.admin_finance import register_finance_routes
    from bot.api.admin_lessons import register_lesson_routes
    from bot.api.admin_manage import register_manage_routes
    from bot.api.admin_recalculation import register_recalculation_routes
    register_activity_routes(app, dp, admin_only, PREFIX, bot)
    register_payment_routes(app, dp, admin_only, PREFIX, bot)
    register_finance_routes(app, dp, admin_only, PREFIX, bot=bot)
    register_lesson_routes(app, dp, admin_only, PREFIX)
    register_manage_routes(app, dp, admin_only, PREFIX, bot)
    register_recalculation_routes(app, dp, admin_only, PREFIX)
    from bot.api.admin_inbox import register_inbox_routes
    register_inbox_routes(app, dp, admin_only, PREFIX, bot)
    logger.info("Admin API зарегистрирован: %d маршрутов под %s", len(routes), PREFIX)
