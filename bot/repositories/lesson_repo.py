from typing import Optional

from gspread.exceptions import APIError

from bot.models import Lesson
from bot.models.enums import LessonType
from bot.utils import attendee_ids
from bot.utils.attendees import parse_attendees
from .base import BaseRepository, _RETRY_NETWORK_ERRORS


class SameDayGroupError(ValueError):
    def __init__(self) -> None:
        super().__init__("Такое групповое занятие уже записано на эту дату. Записать ещё одно?")


def _group_session_key(lesson: Lesson) -> tuple:
    attendees = parse_attendees(lesson.attendees, default_duration=lesson.duration_min)
    return (
        lesson.teacher_id,
        lesson.date,
        frozenset(lesson.group_ids),
        lesson.duration_min,
        frozenset(attendees),
    )


def ensure_group_lesson_is_new(lesson: Lesson, existing: list[Lesson]) -> None:
    if lesson.type != LessonType.GROUP or not lesson.group_id:
        return
    key = _group_session_key(lesson)
    if any(row.type == LessonType.GROUP and row.teacher_id == lesson.teacher_id
           and row.date == lesson.date and _group_session_key(row) == key for row in existing):
        raise SameDayGroupError()


def _row_to_lesson(row: dict) -> Lesson:
    return Lesson(
        lesson_id=str(row["lesson_id"]),
        teacher_id=str(row["teacher_id"]),
        teacher_name=str(row["teacher_name"]),
        type=LessonType(str(row["type"])),
        student_1_id=str(row["student_1_id"]) if row.get("student_1_id") else None,
        student_1_name=str(row["student_1_name"]) if row.get("student_1_name") else None,
        student_2_id=str(row["student_2_id"]) if row.get("student_2_id") else None,
        student_2_name=str(row["student_2_name"]) if row.get("student_2_name") else None,
        date=str(row["date"]),
        duration_min=int(row["duration_min"]),
        earned=int(row.get("earned") or 0),
        recorded_at=str(row["recorded_at"]),
        updated_at=str(row["updated_at"]),
        attendees=str(row["attendees"]) if row.get("attendees") else None,
        group_id=str(row.get("group_id") or ""),
        student_3_id=str(row["student_3_id"]) if row.get("student_3_id") else None,
        student_3_name=str(row["student_3_name"]) if row.get("student_3_name") else None,
        student_4_id=str(row["student_4_id"]) if row.get("student_4_id") else None,
        student_4_name=str(row["student_4_name"]) if row.get("student_4_name") else None,
        merged_groups=str(row.get("merged_groups") or ""),
    )


class LessonRepository(BaseRepository):
    async def get_all(self) -> list[Lesson]:
        return await self._parsed_all(_row_to_lesson)

    async def get_by_id(self, lesson_id: str) -> Optional[Lesson]:
        for ls in await self.get_all():
            if ls.lesson_id == lesson_id:
                return ls
        return None

    async def get_by_teacher(self, teacher_id: str) -> list[Lesson]:
        return [ls for ls in await self.get_all() if ls.teacher_id == teacher_id]

    async def get_by_teacher_and_period(self, teacher_id: str, period_month: str) -> list[Lesson]:
        return [
            ls for ls in await self.get_all()
            if ls.teacher_id == teacher_id and ls.date.startswith(period_month)
        ]

    async def get_by_student_and_period(self, student_id: str, period_month: str) -> list[Lesson]:
        out: list[Lesson] = []
        for ls in await self.get_all():
            if not ls.date.startswith(period_month):
                continue
            if student_id in (ls.student_1_id, ls.student_2_id, ls.student_3_id, ls.student_4_id):
                out.append(ls)
                continue
            if ls.type == LessonType.GROUP and ls.attendees \
                    and student_id in attendee_ids(ls.attendees):
                out.append(ls)
        return out

    async def get_existing_ids(self) -> list[str]:
        return [ls.lesson_id for ls in await self.get_all()]

    async def individual_lesson_exists(self, teacher_id: str, student_id: str, lesson_date: str) -> bool:
        # Считаем только настоящие соло-занятия (1 ученик). Парные индивидуальные
        # не блокируют — ученик может быть в паре И в соло в один день.
        for ls in await self.get_all():
            if ls.teacher_id != teacher_id or ls.date != lesson_date:
                continue
            if ls.type != LessonType.INDIVIDUAL:
                continue
            sids = [sid for sid in (
                ls.student_1_id, ls.student_2_id, ls.student_3_id, ls.student_4_id,
            ) if sid]
            if len(sids) == 1 and sids[0] == student_id:
                return True
        return False

    async def add_new(self, lesson: Lesson, *, allow_group_repeat: bool = False) -> Lesson:
        """Проверить повтор, выдать номер и сохранить занятие под одним замком листа."""
        from bot.utils import generate_lesson_id
        async with self._sheet_lock():
            lessons = await self.get_all()
            if lesson.lesson_id:
                existing = next((row for row in lessons if row.lesson_id == lesson.lesson_id), None)
                if existing is not None:
                    return existing
            if not allow_group_repeat:
                ensure_group_lesson_is_new(lesson, lessons)
            if not lesson.lesson_id:
                lesson.lesson_id = generate_lesson_id([row.lesson_id for row in lessons])
            if lesson.type == LessonType.GROUP and not lesson.lesson_id.startswith("LES-SCH-"):
                await self._append_group_lesson(lesson)
            else:
                await self.add(lesson)
        return lesson

    async def _append_group_lesson(self, lesson: Lesson) -> None:
        # При потере ответа запись могла пройти. Сверяем ID с листом до следующей попытки.
        try:
            await self.add(lesson, retry=False)
        except (APIError, *_RETRY_NETWORK_ERRORS) as exc:
            if isinstance(exc, APIError) and exc.response.status_code < 500:
                raise
            self._invalidate_cache()
            await self.refresh()
            if await self.get_by_id(lesson.lesson_id) is None:
                raise

    async def add(self, lesson: Lesson, *, retry: bool = True) -> Lesson:
        values = [
            lesson.lesson_id,
            lesson.teacher_id,
            lesson.teacher_name,
            lesson.type.value,
            lesson.student_1_id or "",
            lesson.student_1_name or "",
            lesson.student_2_id or "",
            lesson.student_2_name or "",
            lesson.date,
            lesson.duration_min,
            lesson.earned,
            lesson.recorded_at,
            lesson.updated_at,
            lesson.attendees or "",
            lesson.group_id or "",
            lesson.student_3_id or "",
            lesson.student_3_name or "",
            lesson.student_4_id or "",
            lesson.student_4_name or "",
            lesson.merged_groups or "",
        ]
        # Черновики расписания сверяют постоянный ID после сбоя самостоятельно.
        await self._append_row(values, retry=retry and not lesson.lesson_id.startswith("LES-SCH-"))
        return lesson

    async def delete(self, lesson_id: str) -> bool:
        async with self._locked_row(lesson_id=lesson_id) as row_idx:
            if row_idx is None:
                return False
            await self._delete_row(row_idx)
            return True

    async def update_attendees(self, lesson_id: str, attendees: str) -> bool:
        async with self._locked_row(lesson_id=lesson_id) as row_idx:
            if row_idx is None:
                return False
            await self._update_cell(row_idx, 14, attendees)
            return True

    async def update(self, lesson: Lesson) -> bool:
        async with self._locked_row(lesson_id=lesson.lesson_id) as row_idx:
            if row_idx is None:
                return False
            await self._update_row(row_idx, [
                lesson.lesson_id,
                lesson.teacher_id,
                lesson.teacher_name,
                lesson.type.value,
                lesson.student_1_id or "",
                lesson.student_1_name or "",
                lesson.student_2_id or "",
                lesson.student_2_name or "",
                lesson.date,
                lesson.duration_min,
                lesson.earned,
                lesson.recorded_at,
                lesson.updated_at,
                lesson.attendees or "",
                lesson.group_id or "",
                lesson.student_3_id or "",
                lesson.student_3_name or "",
                lesson.student_4_id or "",
                lesson.student_4_name or "",
                lesson.merged_groups or "",
            ])
            return True
