from __future__ import annotations
import logging

from aiogram import Router

from bot.models import Teacher

logger = logging.getLogger(__name__)
router = Router(name="admin_teachers")


def teacher_card_header(teacher: Teacher) -> str:
    specialization = f"Специализация · <b>{teacher.specialization}</b>\n" if teacher.specialization else ""
    tg_info = f"@tg_id: {teacher.tg_id}" if teacher.tg_id else "Telegram не привязан"
    return f"👨‍🏫 <b>{teacher.name}</b>\n{specialization}ID: {teacher.teacher_id}\n{tg_info}\n\n"



