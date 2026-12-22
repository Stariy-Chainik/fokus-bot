"""Лента изменений в кабинете администратора — /api/admin/activity*."""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from aiohttp import web

from bot.api.common import dp_get as _dp_get, json_response as _json

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"\b(STU|GRP|TCH)-\d{4}\b")
_YM_RE = re.compile(r"\b(20\d{2}-\d{2})\b")


async def activity_count(dp, since: str, strict: bool = False) -> int:
    repo = _dp_get(dp, "activity_repo")
    if repo is None:
        return 0
    try:
        events = await repo.since(since)
        return sum(1 for e in events if e.ts > since) if strict else len(events)
    except Exception as exc:                  # лента вспомогательная — сводка важнее
        logger.warning("Лента изменений недоступна: %s", exc)
        return 0


def _activity_link(e) -> dict:
    """Куда ведёт тап по событию: ученик (оплата — его счёт за месяц из текста), группа, педагог;
    `hasFile` — к событию приложен чек (ref `STU-… file:<file_id>`)."""
    raw_ref = (e.ref or "").strip()
    ref = raw_ref.split()[0] if raw_ref else ""
    out: dict = {"hasFile": " file:" in (e.ref or "")}
    ym = _YM_RE.search(e.text or "")
    if ref.startswith("STU-"):
        out.update({"studentId": ref, "ym": ym.group(1) if ym and e.kind == "payment" else ""})
    elif ref.startswith("GRP-"):
        out["groupId"] = ref
    elif ref.startswith("TCH-"):
        out["teacherId"] = ref
    return out


def register_activity_routes(app: web.Application, dp, guard, prefix: str, bot=None) -> None:
    user_repo = dp["user_repo"]
    student_repo = dp["student_repo"]
    teacher_repo = dp["teacher_repo"]
    group_repo = dp["group_repo"]

    async def _activity_names() -> dict:
        names = {s.student_id: s.name for s in await student_repo.get_all(include_archived=True)}
        names.update({g.group_id: g.name for g in await group_repo.get_all(include_archived=True)})
        names.update({t.teacher_id: t.name for t in await teacher_repo.get_all()})
        return names

    async def _actor_labels(actors: set) -> dict:
        """tg_id → кто это: педагог по имени, администратор, родитель; 0 — система/ЮКасса."""
        users = {u.tg_id: u for u in await user_repo.get_all()}
        teachers = {t.teacher_id: t.name for t in await teacher_repo.get_all()}
        out = {}
        for tg in actors:
            u = users.get(tg)
            if not tg:
                out[tg] = ""
            elif u is not None and u.teacher_id and not u.is_admin:
                out[tg] = teachers.get(u.teacher_id, "педагог")
            elif u is not None and u.is_admin:
                out[tg] = "админ" + (f" ({teachers[u.teacher_id]})" if u.teacher_id in teachers else "")
            else:
                out[tg] = "родитель"
        return out

    async def activity(request: web.Request, user) -> web.Response:
        """Все изменения за N дней: оплаты, занятия, заявки, выплаты, ученики, группы, педагоги."""
        repo = _dp_get(dp, "activity_repo")
        if repo is None:
            return _json({"error": "unavailable"}, status=503)
        try:
            days = max(1, min(int(request.query.get("days") or 1), 90))
        except ValueError:
            return _json({"error": "bad_request"}, status=400)
        kind = request.query.get("kind") or ""
        since = (date.today() - timedelta(days=days - 1)).isoformat()
        events = [e for e in await repo.since(since) if not kind or e.kind == kind]
        names = await _activity_names()
        labels = await _actor_labels({e.actor for e in events})
        pretty = lambda text: _ID_RE.sub(lambda m: names.get(m.group(0), m.group(0)), text)  # noqa: E731
        out = [{"ts": e.ts, "kind": e.kind, "text": pretty(e.text),
                "who": labels.get(e.actor, "") or ("ЮКасса" if e.kind == "payment" and not e.actor else ""),
                "ref": e.ref, **_activity_link(e)} for e in events]
        return _json({"days": days, "since": since, "events": out, "latest": events[0].ts if events else ""})

    async def activity_file(request: web.Request, user) -> web.Response:
        """Чек, приложенный к событию (ts + ref из ленты): скачивается через Bot API, file_id наружу не уходит."""
        repo = _dp_get(dp, "activity_repo")
        ts, ref = request.query.get("ts") or "", request.query.get("ref") or ""
        if repo is None or " file:" not in ref:
            return _json({"error": "not_found"}, status=404)
        if not any(e.ts == ts and e.ref == ref for e in await repo.get_all()):
            return _json({"error": "not_found"}, status=404)
        if bot is None:
            return _json({"error": "bot_unavailable"}, status=503)
        try:
            file = await bot.get_file(ref.split(" file:", 1)[1])
            buf = await bot.download_file(file.file_path)
        except Exception as exc:
            logger.warning("Чек события %s не скачан: %s", ts, exc)
            return _json({"error": "file_unavailable"}, status=502)
        import mimetypes
        ctype = mimetypes.guess_type(file.file_path or "")[0] or "application/octet-stream"
        return web.Response(body=buf.read() if hasattr(buf, "read") else buf, content_type=ctype)

    for method, path, handler in (
        ("GET", "/activity", activity),
        ("GET", "/activity/file", activity_file),
    ):
        app.router.add_route(method, prefix + path, guard(handler))
