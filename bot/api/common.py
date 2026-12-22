"""Общие помощники HTTP API кабинетов: ответ, авторизация, зависимости, мелкие DTO."""
from __future__ import annotations

from aiohttp import web

from bot.services import competition_results
from bot.utils.telegram_auth import verify_init_data
from config.settings import settings


def json_response(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def dp_get(dp, key: str):
    """Необязательная зависимость из Dispatcher или словаря; нет её (тесты, выключенный лист) — None."""
    data = getattr(dp, "workflow_data", dp)
    return data.get(key) if hasattr(data, "get") else None


def billing_mode(group) -> str:
    return getattr(group.billing_mode, "value", str(group.billing_mode))


def find_child(children, student_id: str):
    """Ребёнок из списка детей родителя; чужой — None."""
    return next((s for s in children if s.student_id == student_id), None)


async def student_competitions(dp, student_id: str, limit: int = 10) -> list[dict]:
    """Результаты турниров ФТСАРР ученика — свежие первыми (лист competition_results)."""
    repo = dp_get(dp, "competition_result_repo")
    if repo is None:
        return []
    names = {s.student_id: s.name for s in await dp["student_repo"].get_all(include_archived=True)}
    return competition_results.view(await repo.get_for_student(student_id), names)[:limit]


def auth_tg_id(request: web.Request) -> int | None:
    """tg_id из проверенного initData; в dev-режиме — из настроек по заголовку `dev`."""
    header = request.headers.get("Authorization", "")
    if header.startswith("tma "):
        parsed = verify_init_data(header[4:], settings.bot_token)
        if not parsed or not isinstance(parsed.get("user"), dict):
            return None
        tg_id = parsed["user"].get("id")
        return tg_id if isinstance(tg_id, int) else None
    if header == "dev" and settings.miniapp_dev_tg_id:
        return settings.miniapp_dev_tg_id
    return None


def auth_max_id(request: web.Request) -> int | None:
    """MAX user id из проверенного initData мини-приложения MAX (`Authorization: max <initData>`).

    Подпись — тем же алгоритмом, что у Telegram, ключ — токен бота MAX (dev.max.ru/docs/webapps/validation).
    Кабинеты администратора, педагога и родителя этот заголовок не принимают — только спортсмена."""
    header = request.headers.get("Authorization", "")
    if header.startswith("max ") and settings.max_bot_token:
        parsed = verify_init_data(header[4:], settings.max_bot_token)
        if not parsed or not isinstance(parsed.get("user"), dict):
            return None
        max_id = parsed["user"].get("id")
        return max_id if isinstance(max_id, int) else None
    if header == "devmax" and settings.miniapp_dev_max_id:
        return settings.miniapp_dev_max_id
    return None


def max_user_name(request: web.Request) -> str:
    """Имя пользователя MAX из initData — для сообщения администраторам о новой привязке."""
    header = request.headers.get("Authorization", "")
    parsed = verify_init_data(header[4:], settings.max_bot_token) if header.startswith("max ") else None
    user = (parsed or {}).get("user") or {}
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
    return name + (f" @{user['username']}" if user.get("username") else "")
