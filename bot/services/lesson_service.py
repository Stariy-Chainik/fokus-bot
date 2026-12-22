from __future__ import annotations
import logging
from datetime import date

from bot.models import Group, Lesson, Teacher
from bot.models.enums import GroupBillingMode, LessonType, StudentGroupTier
from bot.repositories import (
    LessonRepository, TeacherRepository, TeacherPeriodSubmissionRepository,
)
from bot.utils import AttendeeEntry, now_str, parse_attendees, period_month_from_date, serialize_attendees
from config.settings import settings

from . import activity
logger = logging.getLogger(__name__)


class SameDaySoloError(ValueError):
    """Второе индивидуальное занятие с тем же учеником у того же педагога в тот же день.

    Раньше запрещалось совсем; с 10.10.2026 (решение владельца, случай Хуснутдинова — три урока Бущук в один
    день) — записывается после подтверждения (`allow_same_day=True`). От двойного «Сохранить» защищает
    отдельная проверка повтора запроса (bot/api/record.py)."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(f"В этот день уже есть индивидуальное занятие с {', '.join(names)}. Записать ещё одно?")


class LessonService:
    def __init__(
        self,
        lesson_repo: LessonRepository,
        submission_repo: TeacherPeriodSubmissionRepository,
        teacher_repo: TeacherRepository,
        salary_service=None,
    ) -> None:
        self._lesson_repo = lesson_repo
        self._submission_repo = submission_repo
        self._teacher_repo = teacher_repo
        self._salary_service = salary_service

    async def _ensure_not_submitted(self, teacher_id: str, period_month: str) -> None:
        if not settings.teacher_period_submit_enabled:      # сдача периода выключена — замков нет
            return
        sub = await self._submission_repo.get_by_teacher_and_period(teacher_id, period_month)
        if sub is not None:
            raise PermissionError(f"Период {period_month} уже сдан на оплату")

    # ─── Создание занятий ─────────────────────────────────────────────────

    async def create(
        self,
        teacher: Teacher,
        lesson_type: LessonType,
        lesson_date: str,
        duration_min: int,
        student_1_id: str | None = None,
        student_1_name: str | None = None,
        student_2_id: str | None = None,
        student_2_name: str | None = None,
        student_3_id: str | None = None,
        student_3_name: str | None = None,
        student_4_id: str | None = None,
        student_4_name: str | None = None,
        attendees: str | None = None,
        group_id: str = "",
        bypass_period_lock: bool = False,
        allow_same_day: bool = False,
        merged_groups: list[str] | None = None,
        lesson_id: str = "",
    ) -> Lesson:
        if lesson_id:
            existing = await self._lesson_repo.get_by_id(lesson_id)
            if existing is not None:
                return existing
        if date.fromisoformat(lesson_date) > date.today():
            raise ValueError(f"Дата {lesson_date} в будущем — запрещено")

        # Здесь гард «соло против соло»: пара/микрогруппа и соло с тем же
        # учеником в один день допустимы в любом порядке. Второе соло в день — после подтверждения.
        participants = [sid for sid in (student_1_id, student_2_id, student_3_id, student_4_id) if sid]
        if lesson_type == LessonType.INDIVIDUAL and len(participants) == 1 and not allow_same_day:
            if await self._lesson_repo.individual_lesson_exists(teacher.teacher_id, participants[0], lesson_date):
                raise SameDaySoloError([student_1_name or participants[0]])

        if not bypass_period_lock:
            await self._ensure_not_submitted(teacher.teacher_id, period_month_from_date(lesson_date))

        now = now_str()
        lesson = Lesson(
            lesson_id=lesson_id,              # обычно номер выдаёт add_new под замком листа
            teacher_id=teacher.teacher_id,
            teacher_name=teacher.name,
            type=lesson_type,
            student_1_id=student_1_id,
            student_1_name=student_1_name,
            student_2_id=student_2_id,
            student_2_name=student_2_name,
            date=lesson_date,
            duration_min=duration_min,
            earned=0,
            recorded_at=now,
            updated_at=now,
            attendees=attendees,
            group_id=group_id,
            student_3_id=student_3_id,
            student_3_name=student_3_name,
            student_4_id=student_4_id,
            student_4_name=student_4_name,
            merged_groups="|".join(merged_groups or []),
        )

        if lesson_type == LessonType.GROUP:
            stored = await self._lesson_repo.add_new(lesson, allow_group_repeat=allow_same_day)
        else:
            stored = await self._lesson_repo.add_new(lesson)
        if stored is not lesson:
            return stored
        lesson_id = lesson.lesson_id
        logger.info("Создано занятие %s teacher=%s date=%s",
                    lesson_id, teacher.teacher_id, lesson_date)
        await activity.record(activity.LESSON, (
            f"Отмечено занятие: {teacher.teacher_id} · {lesson_date} · {' + '.join(lesson.group_ids) or ' + '.join(participants)}"
            f" · {duration_min} мин" + (" · за педагога" if bypass_period_lock else "")), ref=lesson_id)
        return lesson

    async def create_pair_batch(
        self,
        teacher: Teacher,
        lesson_date: str,
        duration_min: int,
        pairs: list[tuple[str, str, str, str]],
        bypass_period_lock: bool = False,
    ) -> list[Lesson]:
        created: list[Lesson] = []
        for a_id, a_name, b_id, b_name in pairs:
            lesson = await self.create(
                teacher=teacher,
                lesson_type=LessonType.INDIVIDUAL,
                lesson_date=lesson_date,
                duration_min=duration_min,
                student_1_id=a_id,
                student_1_name=a_name,
                student_2_id=b_id,
                student_2_name=b_name,
                bypass_period_lock=bypass_period_lock,
            )
            created.append(lesson)
        return created

    async def create_shared_individual(
        self,
        teacher: Teacher,
        lesson_date: str,
        duration_min: int,
        students: list[tuple[str, str]],
        bypass_period_lock: bool = False,
        lesson_id: str = "",
    ) -> Lesson:
        """Одно INDIVIDUAL-занятие на 2-4 солистов (счёт делится поровну).

        Слоты student_1..4 канонизируются: сортировка по student_id,
        недостающие — None.
        """
        ordered = sorted(students, key=lambda s: s[0])
        ids = [sid for sid, _ in ordered] + [None] * (4 - len(ordered))
        names = [name for _, name in ordered] + [None] * (4 - len(ordered))
        return await self.create(
            teacher=teacher,
            lesson_type=LessonType.INDIVIDUAL,
            lesson_date=lesson_date,
            duration_min=duration_min,
            student_1_id=ids[0], student_1_name=names[0],
            student_2_id=ids[1], student_2_name=names[1],
            student_3_id=ids[2], student_3_name=names[2],
            student_4_id=ids[3], student_4_name=names[3],
            bypass_period_lock=bypass_period_lock,
            lesson_id=lesson_id,
        )

    async def create_soloist_batch(
        self,
        teacher: Teacher,
        lesson_date: str,
        duration_min: int,
        students: list[tuple[str, str]],
        bypass_period_lock: bool = False,
        allow_same_day: bool = False,
    ) -> list[Lesson]:
        if not allow_same_day:
            # проверка до записи: иначе часть солистов сохранилась бы, а на занятом ученике — ошибка
            busy = [sname for sid, sname in students
                    if await self._lesson_repo.individual_lesson_exists(teacher.teacher_id, sid, lesson_date)]
            if busy:
                raise SameDaySoloError(busy)
        created: list[Lesson] = []
        for sid, sname in students:
            lesson = await self.create(
                teacher=teacher,
                lesson_type=LessonType.INDIVIDUAL,
                lesson_date=lesson_date,
                duration_min=duration_min,
                student_1_id=sid,
                student_1_name=sname,
                bypass_period_lock=bypass_period_lock,
                allow_same_day=allow_same_day,
            )
            created.append(lesson)
        return created

    # ─── Гость в сохранённом групповом занятии ───────────────────────────

    async def add_guest(
        self, lesson: Lesson, student_id: str, group: Group | None, trial: bool = False,
        student_tier: StudentGroupTier = StudentGroupTier.FULL,
    ) -> str | None:
        """Добавить ученика в сохранённое групповое занятие; None — уже отмечен.

        В PER_VISIT-группе учитывается тариф ученика (`StudentGroupTier.SHORT` при price_short > 0,
        как в `build_group_attendees_csv`); `trial=True` — пробное, всегда 0 ₽. Возвращает новую строку attendees.
        """
        if trial or not group or group.billing_mode != GroupBillingMode.PER_VISIT:
            dur, amount = lesson.duration_min, 0
        elif student_tier == StudentGroupTier.SHORT and group.price_short > 0:
            dur, amount = group.duration_short, group.price_short
        else:
            dur, amount = lesson.duration_min, group.price_full
        existing = parse_attendees(lesson.attendees or "", default_duration=lesson.duration_min)
        if any(entry.student_id == student_id for entry in existing):
            return None
        existing.append(AttendeeEntry(student_id=student_id, duration_min=dur, amount=amount))
        new_attendees = serialize_attendees(existing)
        await self._lesson_repo.update_attendees(lesson.lesson_id, new_attendees)
        await activity.record(activity.LESSON, f"Гость в занятии: {student_id} · {lesson.teacher_id} · {lesson.date}"
                              f" · {lesson.group_id}{' · пробное' if trial else ''}", ref=lesson.lesson_id)
        return new_attendees

    # ─── Удаление ─────────────────────────────────────────────────────────

    async def delete(self, lesson_id: str, bypass_period_lock: bool = False) -> bool:
        lesson = await self._lesson_repo.get_by_id(lesson_id)
        if lesson is None:
            logger.warning("Занятие %s не найдено при удалении", lesson_id)
            return False
        if not bypass_period_lock:
            await self._ensure_not_submitted(lesson.teacher_id, period_month_from_date(lesson.date))

        deleted = await self._lesson_repo.delete(lesson_id)
        if deleted:
            logger.info("Удалено занятие %s", lesson_id)
            who = lesson.group_id or " + ".join(
                i for i in (lesson.student_1_id, lesson.student_2_id, lesson.student_3_id, lesson.student_4_id) if i)
            await activity.record(activity.LESSON, (
                f"Удалено занятие: {lesson.teacher_id} · {lesson.date} · {who} · {lesson.duration_min} мин"
                + (" · администратором" if bypass_period_lock else "")), ref=lesson_id)
        return deleted

    # ─── Сдача периода ───────────────────────────────────────────────────

    @staticmethod
    def can_submit_period(today: date, period_month: str) -> bool:
        """Сдать период можно с 25-го числа этого периода; прошлые месяцы — всегда."""
        year, month = (int(p) for p in period_month.split("-"))
        return today >= date(year, month, 25)

    # ─── Сводка периода ──────────────────────────────────────────────────

    async def preview_period(self, teacher_id: str, period_month: str) -> tuple[list[Lesson], Teacher, int]:
        """Готовим сводку для подтверждения сдачи: занятия + сумма earned (расчётная)."""
        teacher = await self._teacher_repo.get_by_id(teacher_id)
        if teacher is None:
            raise ValueError(f"Педагог {teacher_id} не найден")
        lessons = await self._lesson_repo.get_by_teacher_and_period(teacher_id, period_month)
        if self._salary_service is not None:
            total_earned = await self._salary_service.total_for(teacher, period_month)
        else:
            from .salary_service import compute_salary_lines, salary_total
            total_earned = salary_total(compute_salary_lines(teacher, lessons))
        return lessons, teacher, total_earned
