from datetime import date
import json
import re
from typing import Optional
from pydantic_settings import BaseSettings
from pydantic import BaseModel, Field

_YM_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_SHIFT_RANGE_RE = re.compile(r"^(\d+)-(\d+)$")


def _valid_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _valid_ym_or_date(value: str) -> bool:
    return bool(_YM_RE.match(value)) or _valid_iso_date(value)


class SchedulePilotAccount(BaseModel):
    teacher_id: str = Field(pattern=r"^TCH-[0-9]+$")
    tg_id: int = Field(gt=0)
    accept_weekday: bool = True
    accept_plain_title: bool = False
    accept_weekly: bool = False


class IndividualLessonPayer(BaseModel):
    payer_id: str = Field(pattern=r"^STU-[0-9]+$")
    since: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")


class Settings(BaseSettings):
    bot_token: str = Field(..., alias="BOT_TOKEN")

    # Google Sheets
    google_credentials_json: str = Field(..., alias="GOOGLE_CREDENTIALS_JSON")
    spreadsheet_id: str = Field(..., alias="SPREADSHEET_ID")

    # Sheet names
    sheet_users: str = Field(default="users", alias="SHEET_USERS")
    sheet_teachers: str = Field(default="teachers", alias="SHEET_TEACHERS")
    sheet_students: str = Field(default="students", alias="SHEET_STUDENTS")
    sheet_lessons: str = Field(default="lessons", alias="SHEET_LESSONS")
    sheet_billing: str = Field(default="billing", alias="SHEET_BILLING")
    sheet_payments: str = Field(default="student_period_payments", alias="SHEET_PAYMENTS")
    sheet_activity_log: str = Field(default="activity_log", alias="SHEET_ACTIVITY_LOG")
    sheet_group_schedule: str = Field(default="group_schedule", alias="SHEET_GROUP_SCHEDULE")
    lesson_reminders_enabled: bool = Field(default=True, alias="LESSON_REMINDERS_ENABLED")
    teacher_reminder_time: str = Field(default="21:00", alias="TEACHER_REMINDER_TIME")
    admin_digest_time: str = Field(default="10:00", alias="ADMIN_DIGEST_TIME")
    reminder_tz: str = Field(default="Europe/Moscow", alias="REMINDER_TZ")
    schedule_pilot_chat_id: int = Field(default=0, alias="SCHEDULE_PILOT_CHAT_ID")
    schedule_pilot_tg_id: int = Field(default=0, alias="SCHEDULE_PILOT_TG_ID")
    schedule_pilot_teacher_id: str = Field(default="", alias="SCHEDULE_PILOT_TEACHER_ID")
    schedule_pilot_db: str = Field(default="", alias="SCHEDULE_PILOT_DB")
    schedule_pilot_accounts: list[SchedulePilotAccount] = Field(default_factory=list, alias="SCHEDULE_PILOT_ACCOUNTS")
    sheet_teacher_period_submissions: str = Field(
        default="teacher_period_submissions", alias="SHEET_TEACHER_PERIOD_SUBMISSIONS",
    )
    sheet_branches: str = Field(default="branches", alias="SHEET_BRANCHES")
    sheet_groups: str = Field(default="groups", alias="SHEET_GROUPS")
    sheet_teacher_groups: str = Field(default="teacher_groups", alias="SHEET_TEACHER_GROUPS")
    sheet_student_groups: str = Field(default="student_groups", alias="SHEET_STUDENT_GROUPS")
    sheet_student_requests: str = Field(default="student_requests", alias="SHEET_STUDENT_REQUESTS")
    sheet_clients: str = Field(default="clients", alias="SHEET_CLIENTS")
    sheet_subscription_overrides: str = Field(
        default="subscription_overrides", alias="SHEET_SUBSCRIPTION_OVERRIDES",
    )
    sheet_finance_entries: str = Field(
        default="finance_entries", alias="SHEET_FINANCE_ENTRIES",
    )
    sheet_teacher_payouts: str = Field(default="teacher_payouts", alias="SHEET_TEACHER_PAYOUTS")
    sheet_teacher_rate_history: str = Field(
        default="teacher_rate_history", alias="SHEET_TEACHER_RATE_HISTORY",
    )
    # Бот в мессенджере MAX (кабинет родителя). Пусто — MAX не запускается.
    max_bot_token: str = Field(default="", alias="MAX_BOT_TOKEN")

    # AI API (OpenAI GPT — приоритетный; Claude — запасной при отсутствии OPENAI_API_KEY):
    # используется для сверки чеков (bot/services/receipt_check.py) и гибридного разбора расписаний
    # (bot/services/schedule_ai.py). Если ключи пустые — бот работает полностью штатно без AI.
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_base_url: str = Field(default="https://api.openai.com/v1", alias="OPENAI_BASE_URL")
    openai_receipt_model: str = Field(default="gpt-4o-mini", alias="OPENAI_RECEIPT_MODEL")
    openai_schedule_model: str = Field(default="gpt-4o-mini", alias="OPENAI_SCHEDULE_MODEL")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    receipt_check_model: str = Field(default="claude-opus-5-5", alias="RECEIPT_CHECK_MODEL")

    @property
    def receipt_check_enabled(self) -> bool:
        return bool(self.openai_api_key or self.anthropic_api_key)

    @property
    def schedule_ai_enabled(self) -> bool:
        return bool(self.openai_api_key)

    # Турниры ФТСАРР (решение владельца 10.11.2026, bot/services/competition_results.py): раз в день в
    # FTSARR_SYNC_TIME (МСК) обход результатов турниров текущего и прошлого месяца по регионам FTSARR_REGIONS
    # (коды ФТСАРР: 50 — Московская область, 77 — Москва; «all» — все), находки — в лист competition_results.
    sheet_competition_results: str = Field(default="competition_results", alias="SHEET_COMPETITION_RESULTS")
    sheet_competition_scans: str = Field(default="competition_scans", alias="SHEET_COMPETITION_SCANS")
    ftsarr_sync_enabled: bool = Field(default=True, alias="FTSARR_SYNC_ENABLED")
    ftsarr_sync_time: str = Field(default="07:30", alias="FTSARR_SYNC_TIME")
    ftsarr_regions: str = Field(default="50,77", alias="FTSARR_REGIONS")
    ftsarr_lookback_months: int = Field(default=2, alias="FTSARR_LOOKBACK_MONTHS")

    # «💬 Написать руководителю» (решение владельца 11.11.2026): обращения родителей уходят только руководителю —
    # FEEDBACK_TG_IDS (tg_id через запятую); пусто — Telegram педагога из OWNER_TEACHER_IDS, иначе администраторы.
    sheet_parent_feedback: str = Field(default="parent_feedback", alias="SHEET_PARENT_FEEDBACK")
    feedback_tg_ids: str = Field(default="", alias="FEEDBACK_TG_IDS")

    @property
    def feedback_tg_id_set(self) -> set:
        out = set()
        for chunk in self.feedback_tg_ids.replace("|", ",").split(","):
            if chunk.strip().isdigit():
                out.add(int(chunk.strip()))
        return out

    # Кабинет спортсмена: дневник тренировок и задания педагога
    sheet_training_entries: str = Field(default="training_entries", alias="SHEET_TRAINING_ENTRIES")
    sheet_athlete_tasks: str = Field(default="athlete_tasks", alias="SHEET_ATHLETE_TASKS")
    sheet_pending_actions: str = Field(default="pending_actions", alias="SHEET_PENDING_ACTIONS")

    # Payments — Telegram Payments (legacy)
    payment_provider_token: str = Field(default="", alias="PAYMENT_PROVIDER_TOKEN")

    # ЮКасса
    yookassa_shop_id: str = Field(default="", alias="YOOKASSA_SHOP_ID")
    yookassa_secret_key: str = Field(default="", alias="YOOKASSA_SECRET_KEY")
    yookassa_return_url: str = Field(default="https://t.me/fokus_bot", alias="YOOKASSA_RETURN_URL")
    # Email для фискального чека ЮКассы, когда у клиента нет телефона в базе
    yookassa_receipt_email: str = Field(default="", alias="YOOKASSA_RECEIPT_EMAIL")
    payment_webhook_port: int = Field(default=8081, alias="PAYMENT_WEBHOOK_PORT")

    # CloudKassir (онлайн-касса)
    cloudkassir_public_id: str = Field(default="", alias="CLOUDKASSIR_PUBLIC_ID")
    cloudkassir_api_secret: str = Field(default="", alias="CLOUDKASSIR_API_SECRET")

    # Контроль оплат
    # Долги считаются начиная с этого периода (YYYY-MM); пусто — за всё время.
    # Нужен, чтобы месяцы до внедрения учёта оплат не показывались как «долг».
    debtors_since_period: str = Field(default="", alias="DEBTORS_SINCE_PERIOD")
    # С какого месяца родитель видит счета в кабинете (раньше — архив школы, не его дело)
    parent_bills_since_period: str = Field(default="2026-09", alias="PARENT_BILLS_SINCE_PERIOD")

    # Секрет для ссылок-приглашений в группу (t.me/bot?start=g_...).
    # Пусто — используется BOT_TOKEN. Смена секрета отзывает все ссылки.
    group_link_secret: str = Field(default="", alias="GROUP_LINK_SECRET")
    # Mini App: tg_id, под которым принимается заголовок `Authorization: dev` (только локально; на проде пусто)
    miniapp_dev_tg_id: Optional[int] = Field(default=None, alias="MINIAPP_DEV_TG_ID")
    # Публичный HTTPS-адрес Mini App (страница /app/); пусто — кнопки кабинета в боте нет
    miniapp_url: str = Field(default="", alias="MINIAPP_URL")
    # Мини-приложение MAX (кабинет спортсмена, решение владельца 13.10.2026): включается, когда страница кабинета
    # подключена к боту на платформе MAX — тогда бот MAX показывает кнопку «🏃 Дневник спортсмена».
    max_miniapp_enabled: bool = Field(default=False, alias="MAX_MINIAPP_ENABLED")
    # Локально: MAX-id, под которым принимается заголовок `Authorization: devmax` (на проде пусто)
    miniapp_dev_max_id: Optional[int] = Field(default=None, alias="MINIAPP_DEV_MAX_ID")

    # Педагоги, которым разрешено выставлять счета ученикам своих групп
    # (teacher_id через запятую или |, например: TCH-0009). Пусто — счета только у админов.
    billing_teacher_ids: str = Field(default="", alias="BILLING_TEACHER_IDS")

    # Сдача периода педагогом («📤 Сдать период», замок на месяц). Отключена по решению
    # владельца 25.09.2026: кнопки и API нет, уже сданные месяцы остаются закрытыми,
    # открыть их может администратор.
    teacher_period_submit_enabled: bool = Field(default=False, alias="TEACHER_PERIOD_SUBMIT_ENABLED")

    @property
    def billing_teacher_id_set(self) -> set:
        return {t.strip() for t in self.billing_teacher_ids.replace("|", ",").split(",") if t.strip()}

    # Спортивные группы: их ученики могут завести кабинет спортсмена
    # (сами находят себя по фамилии). group_id через запятую или |.
    athlete_group_ids: str = Field(default="GRP-0001", alias="ATHLETE_GROUP_IDS")

    @property
    def athlete_group_id_set(self) -> set:
        return {g.strip() for g in self.athlete_group_ids.replace("|", ",").split(",") if g.strip()}

    # Группы, где школа предпочитает наличные: в кабинете родителя этот способ
    # показывается первым и подписан как удобный (остальные способы остаются).
    cash_preferred_group_ids: str = Field(
        default="GRP-0001,GRP-0004,GRP-0002", alias="CASH_PREFERRED_GROUP_IDS",
    )

    @property
    def cash_preferred_group_id_set(self) -> set:
        return {g.strip() for g in self.cash_preferred_group_ids.replace("|", ",").split(",") if g.strip()}

    # Группы, где наличные не принимаются: способ не показывается родителю совсем.
    cash_disabled_group_ids: str = Field(default="", alias="CASH_DISABLED_GROUP_IDS")

    @property
    def cash_disabled_group_id_set(self) -> set:
        return {g.strip() for g in self.cash_disabled_group_ids.replace("|", ",").split(",") if g.strip()}

    # Абонементные / бесплатные группы, где педагог отмечает присутствующих (решение владельца
    # 04.10.2026, Современные танцы Фоминой): мастер показывает состав, attendees пишутся старым
    # CSV из id (сумма 0 — на абонемент и счета не влияет), родитель видит занятие в «Занятиях».
    attendance_group_ids: str = Field(default="", alias="ATTENDANCE_GROUPS")

    @property
    def attendance_group_id_set(self) -> set:
        return {g.strip() for g in self.attendance_group_ids.replace("|", ",").split(",") if g.strip()}

    # Группы по посещению с одной ценой за занятие (решение владельца 06.11.2026, «БП БТ Спортивная — Никишин»):
    # в мастере записи у ученика нет кнопки тарифа «60 мин ↕ / 🆓 пробное» — каждый отмеченный идёт по полной
    # цене группы, тариф из запроса сервер не учитывает.
    fixed_price_groups: str = Field(default="", alias="FIXED_PRICE_GROUPS")

    @property
    def fixed_price_group_id_set(self) -> set:
        return {g.strip() for g in self.fixed_price_groups.replace("|", ",").split(",") if g.strip()}

    # Зарплата педагога — процент от начисленных абонементов группы за месяц (решение владельца 11.10.2026:
    # Яковлева в Боброво, ВБ ХГ — 30 % с октября 2026): `GRP-XXXX:процент:с месяца,...`. С этого месяца
    # занятия группы в зарплату не идут (ни по ставке, ни сменой) — SalaryService добавляет строку «share».
    subscription_share_groups: str = Field(default="", alias="SUBSCRIPTION_SHARE_GROUPS")

    @property
    def subscription_share_map(self) -> dict:
        """group_id → (процент, с какого месяца YYYY-MM; пусто — всегда)."""
        out: dict[str, tuple[int, str]] = {}
        for chunk in self.subscription_share_groups.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 2 and parts[0] and parts[1].isdigit():
                out[parts[0]] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
        return out

    def subscription_share(self, group_id: str, period: str) -> int | None:
        """Процент от абонементов группы для месяца/даты `period` или None — обычный расчёт зарплаты."""
        hit = self.subscription_share_map.get(group_id) if group_id else None
        if hit is None or (hit[1] and period[:7] < hit[1]):
            return None
        return hit[0]

    # Группы, которые педагог может объединить в одно занятие (решение владельца 11.10.2026, садовые
    # группы Яковлевой в Южной Битце): `GRP-A+GRP-B,GRP-C+GRP-D`. Одно занятие — одна зарплата, каждый
    # ребёнок платит по цене своей группы, занятие засчитывается обеим группам (lessons.merged_groups).
    mergeable_groups: str = Field(default="", alias="MERGEABLE_GROUPS")

    @property
    def mergeable_group_map(self) -> dict:
        """group_id → {группы, с которыми её можно объединить}."""
        out: dict[str, set] = {}
        for chunk in self.mergeable_groups.replace("|", ",").split(","):
            gids = {g.strip() for g in chunk.split("+") if g.strip()}
            for gid in gids:
                out.setdefault(gid, set()).update(gids - {gid})
        return {gid: others for gid, others in out.items() if others}

    # Педагоги, чьи ИНДИВИДУАЛЬНЫЕ занятия родители оплачивают напрямую педагогу
    # (мимо школы): не попадают в счета/долги/прибыль, зарплата школы = 0.
    direct_pay_teacher_ids: str = Field(default="", alias="DIRECT_PAY_TEACHER_IDS")

    @property
    def direct_pay_teacher_id_set(self) -> set:
        return {t.strip() for t in self.direct_pay_teacher_ids.replace("|", ",").split(",") if t.strip()}

    # Руководитель школы, ведущий занятия как педагог: его зарплата в «Прибыли»
    # не вычитается из выручки, а остаётся в прибыли (показывается отдельной строкой).
    owner_teacher_ids: str = Field(default="", alias="OWNER_TEACHER_IDS")

    @property
    def owner_teacher_id_set(self) -> set:
        return {t.strip() for t in self.owner_teacher_ids.replace("|", ",").split(",") if t.strip()}

    # Аренда зала при прямой оплате: ставка за каждый начатый час индивидуального занятия.
    # В «Прибыли» это выручка школы. Формат: TCH-0002:500
    hall_rent_per_lesson: str = Field(default="", alias="HALL_RENT_PER_LESSON")
    # Аренда считается только с этого месяца включительно (YYYY-MM); пусто — за всё время.
    hall_rent_since_period: str = Field(default="", alias="HALL_RENT_SINCE_PERIOD")
    # У Клецовой с Мадатовой и Филатовой за 45/60 минут 800 ₽, за 90 минут 1600 ₽.
    # Четвёртая часть — с какого дня (YYYY-MM-DD) или месяца (YYYY-MM) действует ставка.
    # Явные настройки сервера сохраняют исторические даты начала действия.
    hall_rent_student_rates: str = Field(
        default="TCH-0002:STU-0012:800:2026-12,TCH-0002:STU-0320:800:2026-12",
        alias="HALL_RENT_STUDENT_RATES",
    )
    # С этого месяца (YYYY-MM) аренда сводится помесячно (решение владельца 27.10.2026): педагог перечисляет
    # её школе одной суммой в конце месяца, администратор отмечает «аренда получена» (лист hall_rent_payments),
    # педагогу — статус и напоминание. Пусто — суммы только справочные. На проде: 2026-11.
    hall_rent_settle_since_period: str = Field(default="", alias="HALL_RENT_SETTLE_SINCE_PERIOD")
    sheet_hall_rent_payments: str = Field(default="hall_rent_payments", alias="SHEET_HALL_RENT_PAYMENTS")

    @property
    def hall_rent_student_map(self) -> dict:
        """(teacher_id, student_id) → (ставка за начатый час, «с какого дня/месяца» или "")."""
        out = {}
        for chunk in self.hall_rent_student_rates.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 3 and parts[0] and parts[1] and parts[2].isdigit():
                out[(parts[0], parts[1])] = (int(parts[2]), parts[3] if len(parts) > 3 else "")
        return out

    # Шкала оценки за домашнее задание группе по педагогам, по умолчанию 1–5:
    # TCH-0011:10 — Яковлева ставит по 10-балльной (решение владельца 15.10.2026)
    homework_grade_scales: str = Field(default="", alias="HOMEWORK_GRADE_SCALE")

    def homework_scale(self, teacher_id: str) -> int:
        for chunk in self.homework_grade_scales.replace("|", ",").split(","):
            tid, _, value = chunk.partition(":")
            if tid.strip() == teacher_id and value.strip().isdigit() and 2 <= int(value) <= 100:
                return int(value)
        return 5

    @property
    def hall_rent_map(self) -> dict:
        out = {}
        for chunk in self.hall_rent_per_lesson.replace("|", ",").split(","):
            if ":" in chunk:
                tid, amount = chunk.split(":", 1)
                if tid.strip() and amount.strip().isdigit():
                    out[tid.strip()] = int(amount.strip())
        return out

    # Группы, где зарплата педагога = процент от сбора с учеников за занятие
    # (а не ставка × время). Формат: GRP-0020:50,GRP-0021:40
    revenue_share_groups: str = Field(default="", alias="REVENUE_SHARE_GROUPS")

    # Смена: группы внахлёст, интервалы в минутах от начала смены.
    # Зарплата за день = ставка группы × объединение интервалов проведённых групп.
    # Формат: GRP-0021:0-60,GRP-0022:0-120,GRP-0023:60-180
    shift_groups: str = Field(default="", alias="SHIFT_GROUPS")
    shift_label: str = Field(default="Смена", alias="SHIFT_LABEL")
    sheet_salary_overrides: str = Field(default="salary_day_overrides", alias="SHEET_SALARY_OVERRIDES")
    # Премии педагогам сверх зарплаты месяца (scripts/setup_teacher_bonuses.py)
    sheet_teacher_bonuses: str = Field(default="teacher_bonuses", alias="SHEET_TEACHER_BONUSES")

    @property
    def shift_group_map(self) -> dict:
        from bot.services.salary_service import parse_shift_groups
        return parse_shift_groups(self.shift_groups)

    # Группы с фиксированной длительностью для зарплаты педагога (минуты),
    # независимо от выбранной при записи. Формат: GRP-0022:90,GRP-0023:90
    salary_duration_groups: str = Field(default="", alias="SALARY_DURATION_GROUPS")

    @property
    def salary_duration_group_map(self) -> dict:
        out = {}
        for chunk in self.salary_duration_groups.replace("|", ",").split(","):
            if ":" in chunk:
                gid, minutes = chunk.split(":", 1)
                if gid.strip() and minutes.strip().isdigit():
                    out[gid.strip()] = int(minutes.strip())
        return out

    # Персональная цена ученика у педагога — вместо rate_for_student (₽ за 45 мин).
    # Формат: TCH-XXXX:STU-XXXX:ставка[:с какого дня или месяца]. На зарплату педагога не влияет.
    # Мадатова и Филатова у Клецовой платят пропорционально времени по ставке 2600 ₽ за 45 минут.
    student_lesson_rates: str = Field(
        default=(
            "TCH-0005:STU-0019:3500:2026-09,TCH-0005:STU-0031:3500:2026-09,"
            "TCH-0002:STU-0012:2600:2026-12,TCH-0002:STU-0320:2600:2026-12"
        ),
        alias="STUDENT_LESSON_RATES",
    )

    @property
    def student_rate_map(self) -> dict:
        """{(teacher_id, student_id): (ставка, «с какого месяца» или "")}"""
        out: dict = {}
        for chunk in self.student_lesson_rates.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 3 and parts[0] and parts[1] and parts[2].isdigit():
                since = parts[3] if len(parts) > 3 else ""
                out[(parts[0], parts[1])] = (int(parts[2]), since)
        return out

    # Доли конкретной пары за целый урок (не ставка за 45 мин), с даты включительно.
    # teacher:student1:amount1:student2:amount2:YYYY-MM-DD[:аренда за целый урок]
    pair_lesson_prices: str = Field(default="", alias="PAIR_LESSON_PRICES")

    # Ставки конкретной пары за 45 минут и зарплата педагога за 45 минут, с даты включительно.
    # teacher:student1:rate1:student2:rate2:YYYY-MM-DD:teacher_rate; доля 0 — ученик не платит.
    pair_lesson_rates: str = Field(default="", alias="PAIR_LESSON_RATES")

    # Личная окончательная цена за целое индивидуальное занятие, в том числе в паре.
    # teacher:student:amount:YYYY-MM-DD; не меняет долю остальных участников и аренду.
    student_lesson_prices: str = Field(default="", alias="STUDENT_LESSON_PRICES")

    individual_lesson_payers: dict[str, IndividualLessonPayer] = Field(
        default_factory=dict, alias="INDIVIDUAL_LESSON_PAYERS",
    )

    # Постоянная скидка ученика на всё, что ему начисляет школа: посещения, индивидуальные, абонемент.
    # Формат: STU-0191:10:2026-10 — 10 % с октября 2026 (месяц необязателен — за всё время).
    # Зарплату педагога не меняет. Явная цена ученика (переопределение абонемента, STUDENT_LESSON_RATES) — без скидки.
    student_discounts: str = Field(default="", alias="STUDENT_DISCOUNTS")

    @property
    def student_discount_map(self) -> dict:
        """{student_id: (процент, «с какого месяца» или "")}"""
        out: dict = {}
        for chunk in self.student_discounts.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 2 and parts[0] and parts[1].isdigit() and 0 < int(parts[1]) < 100:
                out[parts[0]] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
        return out

    # Своя ставка педагога за занятия конкретной группы (₽ за 45 мин, как rate_group).
    # Формат: GRP-0019:1500 — «БП Джаз»: 60 мин = 2000 ₽. С месяца: GRP-0021:1050:2026-10 — ставка действует
    # с октября 2026, раньше — прежняя (у группы может быть несколько строк). Для групп смены (SHIFT_GROUPS) —
    # ставка часа смены (решение владельца 12.10.2026: Боброво у Яковлевой 1400 ₽/ч с октября 2026).
    group_salary_rates: str = Field(default="", alias="GROUP_SALARY_RATES")

    @property
    def group_salary_rate_rows(self) -> dict:
        """group_id → [(с какого месяца или "", ставка)] по возрастанию месяца."""
        out: dict[str, list[tuple[str, int]]] = {}
        for chunk in self.group_salary_rates.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 2 and parts[0] and parts[1].isdigit():
                out.setdefault(parts[0], []).append((parts[2] if len(parts) > 2 else "", int(parts[1])))
        return {gid: sorted(rows) for gid, rows in out.items()}

    def group_salary_rate(self, group_id: str, period: str | None = None) -> int | None:
        """Ставка группы на дату/месяц `period` (последняя строка, чей месяц ≤ period); None — ставка педагога."""
        rows = self.group_salary_rate_rows.get(group_id) if group_id else None
        if not rows:
            return None
        if period is None:
            return rows[-1][1]
        hit = [rate for since, rate in rows if not since or since <= period[:7]]
        return hit[-1] if hit else None

    # Ставка по числу пришедших детей (решение владельца 02.11.2026: Яковлева в саду ЮБ — 2000 ₽ за занятие,
    # когда в группе 12 и больше детей, меньше — 1700 как обычно). Формат: GRP-XXXX:мин_детей:ставка[:с месяца],
    # ставка — ₽ за 45 мин, как rate_group (1500 = 2000 ₽/ч); у группы может быть несколько строк по месяцам.
    # Дети считаются по attendees занятия, у объединённого занятия двух групп — обеих.
    group_headcount_rates: str = Field(default="", alias="GROUP_HEADCOUNT_RATES")

    @property
    def group_headcount_rate_rows(self) -> dict:
        """group_id → [(с какого месяца или "", минимум детей, ставка)] по возрастанию месяца."""
        out: dict[str, list[tuple[str, int, int]]] = {}
        for chunk in self.group_headcount_rates.replace("|", ",").split(","):
            parts = [p.strip() for p in chunk.split(":")]
            if len(parts) >= 3 and parts[0] and parts[1].isdigit() and parts[2].isdigit():
                out.setdefault(parts[0], []).append((parts[3] if len(parts) > 3 else "", int(parts[1]), int(parts[2])))
        return {gid: sorted(rows) for gid, rows in out.items()}

    def group_headcount_rate(self, group_id: str, period: str | None = None) -> tuple[int, int] | None:
        """(минимум детей, ставка) на дату/месяц `period` — последняя строка, чей месяц ≤ period; None — правила нет."""
        rows = self.group_headcount_rate_rows.get(group_id) if group_id else None
        if not rows:
            return None
        if period is None:
            return rows[-1][1], rows[-1][2]
        hit = [(n, rate) for since, n, rate in rows if not since or since <= period[:7]]
        return hit[-1] if hit else None

    # Абонемент «2 раза в неделю» (цена ниже, чем за 3): GRP-XXXX:цена,... На проде — ХГ Боброво по сайту:
    # Начальная 5000, Средняя и Спортивная 6000 (цена группы = 3 раза). Переключатель — в карточке ученика.
    subscription_twice_prices: str = Field(default="", alias="SUBSCRIPTION_TWICE_PRICES")
    # Старшие тренеры (TCH-XXXX через запятую): в своём кабинете меняют ученикам своих групп «2 / 3 раза в неделю».
    senior_teacher_ids: str = Field(default="", alias="SENIOR_TEACHER_IDS")

    # Педагоги со счетами, которые видят полный счёт ученика своих групп (включая занятия у других педагогов)
    # и получают в Telegram уведомление о каждой оплате таких учеников (решение владельца 30.09.2026).
    full_bill_teacher_ids: str = Field(default="", alias="FULL_BILL_TEACHER_IDS")

    @property
    def full_bill_teacher_id_set(self) -> set:
        return {t.strip() for t in self.full_bill_teacher_ids.replace("|", ",").split(",") if t.strip()}

    # Педагоги, которым приходят уведомления об оплатах учеников их групп без полного счёта
    # (решение владельца 03.10.2026: Яковлева, Фомина). FULL_BILL_* получают их и так.
    payment_notify_teacher_ids: str = Field(default="", alias="PAYMENT_NOTIFY_TEACHER_IDS")

    @property
    def payment_notify_teacher_id_set(self) -> set:
        return {t.strip() for t in self.payment_notify_teacher_ids.replace("|", ",").split(",") if t.strip()}

    # С какого месяца сумма занятий ученика у педагога округляется за месяц целиком, а не по каждому
    # занятию (billing_service.round_month). Раньше — прежние суммы: те месяцы уже оплачены.
    month_rounding_since: str = Field(default="2026-09", alias="MONTH_ROUNDING_SINCE")

    # Полный счёт и уведомления об оплатах — только для учеников отдельных групп: TCH-XXXX:GRP-XXXX,...
    # (пара на каждую группу). На проде Лобачева — ЮБ школа (решение владельца 30.09.2026).
    full_bill_groups: str = Field(default="", alias="FULL_BILL_GROUPS")

    @property
    def full_bill_group_map(self) -> dict:
        """teacher_id → {group_id}: у учеников этих групп педагог видит полный счёт и получает уведомления об оплатах."""
        out: dict[str, set] = {}
        for pair in self.full_bill_groups.replace("|", ",").split(","):
            tid, _, gid = pair.strip().partition(":")
            if tid.strip() and gid.strip():
                out.setdefault(tid.strip(), set()).add(gid.strip())
        return out

    # Педагог без счетов, которому можно менять абонемент на месяц ученикам отдельных своих групп
    # (решение владельца 09.10.2026). Формат: TCH-0002:GRP-0025,...
    subscription_edit_groups: str = Field(default="", alias="SUBSCRIPTION_EDIT_GROUPS")

    @property
    def subscription_edit_group_map(self) -> dict:
        """teacher_id → {group_id}: в этих группах педагог ставит ученику сумму абонемента на месяц."""
        out: dict[str, set] = {}
        for pair in self.subscription_edit_groups.replace("|", ",").split(","):
            tid, _, gid = pair.strip().partition(":")
            if tid.strip() and gid.strip():
                out.setdefault(tid.strip(), set()).add(gid.strip())
        return out

    @property
    def senior_teacher_id_set(self) -> set:
        return {t.strip() for t in self.senior_teacher_ids.replace("|", ",").split(",") if t.strip()}

    @property
    def subscription_twice_map(self) -> dict:
        out = {}
        for chunk in self.subscription_twice_prices.replace("|", ",").split(","):
            if ":" in chunk:
                gid, price = chunk.split(":", 1)
                if gid.strip() and price.strip().isdigit():
                    out[gid.strip()] = int(price.strip())
        return out

    @property
    def revenue_share_group_map(self) -> dict:
        out = {}
        for chunk in self.revenue_share_groups.replace("|", ",").split(","):
            if ":" in chunk:
                gid, pct = chunk.split(":", 1)
                if gid.strip() and pct.strip().isdigit():
                    out[gid.strip()] = int(pct.strip())
        return out

    # Способы оплаты
    payment_cash_enabled: bool = Field(default=True, alias="PAYMENT_CASH_ENABLED")
    # Email родителя для фискальных чеков: кнопка «✉️ Email для чеков» в меню и шаг
    # при регистрации по ссылке группы. False — родителю чеки не упоминаются.
    parent_receipt_email: bool = Field(default=True, alias="PARENT_RECEIPT_EMAIL")
    # Родитель в Telegram работает только через кабинет (решение владельца 01.10.2026): меню бота — кнопка
    # «Открыть кабинет», старые кнопки счетов/оплаты/занятий/дневника и файлы в чат отвечают подсказкой.
    # Нужен MINIAPP_URL. Код бота не удалён — выключается переменной. MAX не затрагивается.
    parent_cabinet_only: bool = Field(default=False, alias="PARENT_CABINET_ONLY")
    # То же в MAX (решение владельца 14.10.2026): меню бота — «📱 Открыть кабинет» (мини-приложение MAX) и
    # «Добавить ребёнка», старые кнопки и файлы в чат отвечают подсказкой. Работает вместе с MAX_MINIAPP_ENABLED.
    max_parent_cabinet_only: bool = Field(default=False, alias="MAX_PARENT_CABINET_ONLY")

    @property
    def max_cabinet_only(self) -> bool:
        return self.max_parent_cabinet_only and self.max_miniapp_enabled
    # Педагог работает только через кабинет (решение владельца 01.10.2026): в боте — одна кнопка «Войти в кабинет»,
    # прежние кнопки меню отвечают подсказкой. Администратора (в т.ч. в режиме педагога) не затрагивает. Нужен MINIAPP_URL.
    teacher_cabinet_only: bool = Field(default=False, alias="TEACHER_CABINET_ONLY")
    # Администратор и спортсмен — тоже только кабинет (решение владельца 21.10.2026: «Telegram-бот только как
    # мини-приложение»): /start и меню — одна кнопка кабинета, прежние кнопки меню отвечают подсказкой; кнопки
    # решений в уведомлениях (чек, наличные, заявки) работают. Нужен MINIAPP_URL. Код меню бота не удалён.
    admin_cabinet_only: bool = Field(default=False, alias="ADMIN_CABINET_ONLY")
    athlete_cabinet_only: bool = Field(default=False, alias="ATHLETE_CABINET_ONLY")
    payment_bank_details: str = Field(default="", alias="PAYMENT_BANK_DETAILS")
    payment_qr_image_url: str = Field(default="", alias="PAYMENT_QR_IMAGE_URL")
    payment_qr_data: str = Field(default="", alias="PAYMENT_QR_DATA")
    payment_sbp_details: str = Field(default="", alias="PAYMENT_SBP_DETAILS")

    # Server / Railway
    # Если задан — бот запускается в webhook-режиме (рекомендуется для продакшена).
    # Пример: https://fokus-bot.railway.app
    # Если не задан — используется polling (удобно для локальной разработки).
    webhook_url: Optional[str] = Field(default=None, alias="WEBHOOK_URL")
    # Секретный заголовок X-Telegram-Bot-Api-Secret-Token для webhook; пусто — вычисляется HMAC от BOT_TOKEN
    webhook_secret: str = Field(default="", alias="WEBHOOK_SECRET")
    port: int = Field(default=8080, alias="PORT")  # Railway пробрасывает PORT автоматически

    # Redis (опционально)
    # Если задан — FSM-состояния хранятся в Redis и переживают перезапуск бота.
    # Если не задан — используется MemoryStorage (состояния сбрасываются при рестарте).
    redis_url: Optional[str] = Field(default=None, alias="REDIS_URL")

    @property
    def google_credentials_dict(self) -> dict:
        return json.loads(self.google_credentials_json)

    def validate_dsl(self) -> list[str]:
        """Проверяет синтаксис всех строковых DSL-настроек из .env.

        Возвращает список человекочитаемых ошибок; пустой список — все правила распознаны.
        Нужна, чтобы опечатка в .env (лишнее двоеточие, неверная дата/процент) не терялась молча.
        """
        errors: list[str] = []

        def chunks(raw: str) -> list[str]:
            return [c.strip() for c in raw.replace("|", ",").split(",") if c.strip()]

        for chunk in chunks(self.subscription_share_groups):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (2, 3) and parts[0] and parts[1].isdigit() and 0 < int(parts[1]) <= 100
                    and (len(parts) == 2 or not parts[2] or _YM_RE.match(parts[2]))):
                errors.append(f"SUBSCRIPTION_SHARE_GROUPS: некорректная запись {chunk!r}")

        for chunk in chunks(self.mergeable_groups):
            gids = [g.strip() for g in chunk.split("+") if g.strip()]
            if len(gids) < 2 or len(gids) != len(set(gids)):
                errors.append(f"MERGEABLE_GROUPS: нужно ≥2 разных групп через '+', получено {chunk!r}")

        for chunk in chunks(self.hall_rent_per_lesson):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) == 2 and parts[0] and parts[1].isdigit()):
                errors.append(f"HALL_RENT_PER_LESSON: некорректная запись {chunk!r}")

        for chunk in chunks(self.hall_rent_student_rates):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (3, 4) and parts[0] and parts[1] and parts[2].isdigit()
                    and (len(parts) == 3 or not parts[3] or _valid_ym_or_date(parts[3]))):
                errors.append(f"HALL_RENT_STUDENT_RATES: некорректная запись {chunk!r}")

        for chunk in chunks(self.homework_grade_scales):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) == 2 and parts[0] and parts[1].isdigit() and 2 <= int(parts[1]) <= 100):
                errors.append(f"HOMEWORK_GRADE_SCALE: некорректная запись {chunk!r}")

        for chunk in chunks(self.shift_groups):
            parts = [p.strip() for p in chunk.split(":")]
            m = _SHIFT_RANGE_RE.match(parts[1]) if len(parts) == 2 else None
            if not (len(parts) == 2 and parts[0] and m and int(m.group(1)) < int(m.group(2))):
                errors.append(f"SHIFT_GROUPS: некорректная запись {chunk!r}")

        for chunk in chunks(self.salary_duration_groups):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) == 2 and parts[0] and parts[1].isdigit()):
                errors.append(f"SALARY_DURATION_GROUPS: некорректная запись {chunk!r}")

        for chunk in chunks(self.student_lesson_rates):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (3, 4) and parts[0] and parts[1] and parts[2].isdigit()
                    and (len(parts) == 3 or not parts[3] or _valid_ym_or_date(parts[3]))):
                errors.append(f"STUDENT_LESSON_RATES: некорректная запись {chunk!r}")

        for chunk in chunks(self.pair_lesson_prices):
            parts = [p.strip() for p in chunk.split(":")]
            ok = (
                len(parts) in (6, 7) and all(parts[:6])
                and parts[2].isdigit() and parts[4].isdigit() and _valid_iso_date(parts[5])
                and (len(parts) == 6 or (parts[6].isdigit() and int(parts[6]) <= int(parts[2]) + int(parts[4])))
            )
            if not ok:
                errors.append(f"PAIR_LESSON_PRICES: некорректная запись {chunk!r}")

        for chunk in chunks(self.pair_lesson_rates):
            parts = [p.strip() for p in chunk.split(":")]
            ok = (
                len(parts) == 7 and all(parts)
                and parts[2].isdigit() and parts[4].isdigit() and parts[6].isdigit()
                and _valid_iso_date(parts[5])
            )
            if not ok:
                errors.append(f"PAIR_LESSON_RATES: некорректная запись {chunk!r}")

        for chunk in chunks(self.student_lesson_prices):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) == 4 and parts[0] and parts[1] and parts[2].isdigit() and _valid_iso_date(parts[3])):
                errors.append(f"STUDENT_LESSON_PRICES: некорректная запись {chunk!r}")

        for chunk in chunks(self.student_discounts):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (2, 3) and parts[0] and parts[1].isdigit() and 0 < int(parts[1]) < 100
                    and (len(parts) == 2 or not parts[2] or _YM_RE.match(parts[2]))):
                errors.append(f"STUDENT_DISCOUNTS: некорректная запись {chunk!r}")

        for chunk in chunks(self.group_salary_rates):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (2, 3) and parts[0] and parts[1].isdigit()
                    and (len(parts) == 2 or not parts[2] or _YM_RE.match(parts[2]))):
                errors.append(f"GROUP_SALARY_RATES: некорректная запись {chunk!r}")

        for chunk in chunks(self.group_headcount_rates):
            parts = [p.strip() for p in chunk.split(":")]
            if not (len(parts) in (3, 4) and parts[0] and parts[1].isdigit() and parts[2].isdigit()
                    and int(parts[1]) > 0 and (len(parts) == 3 or not parts[3] or _YM_RE.match(parts[3]))):
                errors.append(f"GROUP_HEADCOUNT_RATES: некорректная запись {chunk!r}")

        for name, raw in (
            ("SUBSCRIPTION_TWICE_PRICES", self.subscription_twice_prices),
            ("REVENUE_SHARE_GROUPS", self.revenue_share_groups),
        ):
            for chunk in chunks(raw):
                parts = [p.strip() for p in chunk.split(":")]
                if not (len(parts) == 2 and parts[0] and parts[1].isdigit()):
                    errors.append(f"{name}: некорректная запись {chunk!r}")

        for name, raw in (
            ("FULL_BILL_GROUPS", self.full_bill_groups),
            ("SUBSCRIPTION_EDIT_GROUPS", self.subscription_edit_groups),
        ):
            for chunk in chunks(raw):
                parts = [p.strip() for p in chunk.split(":")]
                if not (len(parts) == 2 and parts[0] and parts[1]):
                    errors.append(f"{name}: некорректная запись {chunk!r}")

        return errors

    model_config = {"env_file": ".env", "populate_by_name": True}


settings = Settings()
