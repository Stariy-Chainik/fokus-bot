from dataclasses import dataclass, field
from typing import Optional
from .enums import LessonType, PaymentStatus, RequestStatus, GroupBillingMode, StudentGroupTier


@dataclass
class User:
    user_id: str
    tg_id: int
    is_admin: bool
    teacher_id: Optional[str]  # None если просто администратор


# Привязка к ID сохраняется при исправлении имени в справочнике педагогов.
_TEACHER_SPECIALIZATIONS = {
    "TCH-0001": "Стандарт",  # Река Станислав
    "TCH-0003": "Стандарт",  # Лобачев Иван
    "TCH-0014": "Стандарт",  # Власов Кирилл
    "TCH-0005": "Латино",    # Никишин Влад
    "TCH-0007": "Латино",    # Хуснутдинов Назар
    "TCH-0002": "Латино",    # Клецова Ангелина
    "TCH-0013": "Латино",    # Хрушкова Валерия
}


@dataclass
class Teacher:
    teacher_id: str
    tg_id: Optional[int]       # может быть пустым при создании
    name: str
    rate_group: int             # рублей за 45 мин
    rate_for_teacher: int       # рублей за 45 мин (индивидуальное)
    rate_for_student: int       # рублей за 45 мин (для счёта ученика)

    @property
    def specialization(self) -> str:
        return _TEACHER_SPECIALIZATIONS.get(self.teacher_id, "")


@dataclass
class Client:
    client_id: str
    name: str
    tg_id: Optional[int] = None
    created_at: str = ""
    phone: Optional[str] = None
    email: Optional[str] = None  # для фискальных чеков (колонка 6 листа clients)
    max_id: Optional[int] = None  # аккаунт родителя в MAX (колонка 7)


@dataclass
class Student:
    student_id: str
    name: str
    partner_id: Optional[str] = None
    group_ids: list[str] = field(default_factory=list)
    group_tier: StudentGroupTier = StudentGroupTier.FULL
    client_id: Optional[str] = None
    parent_tg_ids: list[int] = field(default_factory=list)
    athlete_tg_id: Optional[int] = None  # свой Telegram спортсмена (колонка 9)
    parent_max_ids: list[int] = field(default_factory=list)  # родители в MAX (колонка 10)
    kindergarten_group: str = ""  # группа в детском саду — номер или название (колонка 8)
    athlete_max_id: Optional[int] = None  # свой MAX спортсмена — кабинет в мини-приложении MAX (колонка 11)
    archived: str = ""  # YYYY-MM-DD — ушёл из школы, карточка в архиве (колонка 12; решение владельца 21.10.2026)
    # бальные танцы (решение владельца 08.11.2026): классы ФТСАРР Н-2 … M парные и соло, разряд, № книжки — колонки 13–18
    class_st: str = ""        # парный класс, стандарт (13)
    class_la: str = ""        # парный класс, латина (14)
    class_solo_st: str = ""   # класс соло, стандарт (15) — у солисток
    class_solo_la: str = ""   # класс соло, латина (16)
    sport_rank: str = ""      # спортивный разряд или звание (17)
    ftsarr_id: str = ""       # номер классификационной книжки ФТСАРР (18) — по нему сверка с базой
    birth_date: str = ""      # дата рождения YYYY-MM-DD (19; решение владельца 08.11.2026) — возраст, возрастная группа, дни рождения

    @property
    def is_archived(self) -> bool:
        return bool(self.archived)

    @property
    def is_athlete(self) -> bool:
        """Кабинет спортсмена заведён — в Telegram или в MAX."""
        return bool(self.athlete_tg_id or self.athlete_max_id)

    @property
    def athlete_addrs(self) -> list:
        """Куда слать спортсмену задания и оценки: [("tg", id)] и/или [("max", id)]."""
        return ([("tg", self.athlete_tg_id)] if self.athlete_tg_id else []) + \
            ([("max", self.athlete_max_id)] if self.athlete_max_id else [])

    @property
    def parent_addrs(self) -> list:
        """Адреса родителей: [("tg", id), ..., ("max", id), ...]."""
        return [("tg", i) for i in self.parent_tg_ids] + [("max", i) for i in self.parent_max_ids]


@dataclass
class Branch:
    branch_id: str
    name: str
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Group:
    group_id: str
    branch_id: str
    name: str
    created_at: str = ""
    updated_at: str = ""
    sort_order: int = 0
    billing_mode: GroupBillingMode = GroupBillingMode.NONE
    price_short: int = 0
    duration_short: int = 35
    price_full: int = 0
    duration_full: int = 60
    archived: bool = False   # группа не работает: скрыта из списков, история сохранена


@dataclass
class TeacherGroup:
    teacher_id: str
    group_id: str


@dataclass
class FinanceEntry:
    """Ручная запись дохода/расхода за месяц (экран «Прибыль»).

    Доходы — турниры и прочее (суммы произвольные, периодичность любая);
    расходы — аренда и др. kind: "income" | "expense".
    """
    entry_id: str              # FIN-XXXXXX
    period_month: str          # YYYY-MM
    kind: str                  # income | expense
    title: str                 # «Турнир …», «Аренда» …
    amount: int                # рублей
    created_at: str = ""


@dataclass
class SubscriptionOverride:
    """Переопределение цены абонемента на месяц или бессрочно.

    student_id пуст (None) — для всей группы; задан — для одного ученика.
    period_month = "*" — постоянное персональное переопределение; конкретный месяц имеет приоритет.
    amount = 0 — не начислять (освобождение).
    """
    group_id: str
    period_month: str          # YYYY-MM | * (бессрочно для ученика)
    student_id: Optional[str]
    amount: int                # рублей
    created_at: str = ""


@dataclass
class StudentGroup:
    student_id: str
    group_id: str
    joined_period: str = ""  # YYYY-MM, с какого месяца ученик в группе; пусто = «был всегда»
    left_period: str = ""    # YYYY-MM, с какого месяца ушёл (этот месяц уже не оплачивает)

    @property
    def is_active(self) -> bool:
        return not self.left_period

    def covers(self, period_month: str) -> bool:
        """Начислять ли абонемент за этот месяц: ученик числился в группе."""
        if self.joined_period and period_month < self.joined_period:
            return False
        return not (self.left_period and period_month >= self.left_period)


@dataclass
class Lesson:
    lesson_id: str
    teacher_id: str
    teacher_name: str
    type: LessonType
    student_1_id: Optional[str]
    student_1_name: Optional[str]
    student_2_id: Optional[str]
    student_2_name: Optional[str]
    date: str                  # YYYY-MM-DD
    duration_min: int          # 45 / 60 / 90
    earned: int                # рублей, целое
    recorded_at: str           # YYYY-MM-DD HH:MM:SS
    updated_at: str            # YYYY-MM-DD HH:MM:SS
    # CSV student_id присутствовавших — используется только для group-занятий;
    # для individual всегда пусто (учеников видно по student_1..4_id).
    attendees: Optional[str] = None
    group_id: str = ""  # заполнено только для групповых занятий, если педагог выбрал тренировочную группу
    # INDIVIDUAL занятие может содержать 1–4 учеников; student_3/4 — опциональные
    # дополнительные слоты (для разовых микрогрупп из солистов).
    student_3_id: Optional[str] = None
    student_3_name: Optional[str] = None
    student_4_id: Optional[str] = None
    student_4_name: Optional[str] = None
    # объединённое занятие (MERGEABLE_GROUPS): другие группы, чьи дети были на нём, через «|»
    merged_groups: str = ""

    @property
    def group_ids(self) -> list[str]:
        """Все группы занятия: своя и объединённые с ней."""
        extra = [g for g in self.merged_groups.split("|") if g and g != self.group_id]
        return ([self.group_id] if self.group_id else []) + extra


@dataclass
class Billing:
    billing_id: str
    lesson_id: str
    student_id: str
    student_name: str
    teacher_id: str
    teacher_name: str
    date: str                  # YYYY-MM-DD
    duration_min: int
    amount: int                # рублей, целое
    period_month: str          # YYYY-MM
    payment_id: Optional[str]  # проставляется после оплаты
    created_at: str
    updated_at: str
    lesson_type: Optional[str] = None  # "pair" | "soloist" | "group" — для отображения
    group_id: Optional[str] = None     # группа занятия (для подписи счёта названием группы)
    exact: float = 0.0                 # точная доля до округления (0 — amount точная); см. round_month


@dataclass
class TeacherPeriodSubmission:
    submission_id: str
    teacher_id: str
    period_month: str          # YYYY-MM
    submitted_at: str
    lessons_count: int
    total_earned: int


@dataclass
class StudentRequest:
    request_id: str
    teacher_id: str
    teacher_tg_id: int
    teacher_name: str
    student_name: str
    group_id: str
    status: RequestStatus
    created_at: str                # YYYY-MM-DD HH:MM:SS
    resolved_at: Optional[str] = None
    resolved_by_tg_id: Optional[int] = None
    admin_msgs_json: str = ""      # JSON: [[chat_id, message_id], ...]


@dataclass
class StudentPeriodPayment:
    payment_id: str
    student_id: str
    student_name: str
    period_month: str          # YYYY-MM
    total_amount: int
    status: PaymentStatus
    paid_at: Optional[str]
    confirmed_by_tg_id: Optional[int]
    comment: Optional[str]
    created_at: str
    updated_at: str
    teacher_id: str = ""
    teacher_name: str = ""
    payment_method: str = ""  # cash | receipt_bank | receipt_unknown | yookassa_* | provider_online | admin_manual
    # Занятия, за которые приняли эту оплату (LES-id через «|»). У строки-остатка —
    # намерение: какие занятия выбрал плательщик. Пусто — оплата закрывает занятия
    # по датам, с самых ранних (поведение до 20.09.2026).
    lesson_ids: str = ""

    @property
    def lesson_id_list(self) -> list[str]:
        return [x for x in (self.lesson_ids or "").replace(",", "|").split("|") if x]


@dataclass
class TeacherPayout:
    """Выплата зарплаты педагогу за месяц (может быть несколько: аванс + остаток)."""
    payout_id: str        # PO-XXXXXX
    teacher_id: str
    period_month: str     # YYYY-MM
    amount: int           # рублей
    paid_at: str          # YYYY-MM-DD HH:MM:SS
    paid_by_tg_id: int
    comment: str = ""


@dataclass
class TrainingEntry:
    """Запись дневника спортсмена: самостоятельная тренировка в зале."""
    entry_id: str              # TE-XXXXXX
    student_id: str
    date: str                  # YYYY-MM-DD
    minutes: int
    topics: list[str] = field(default_factory=list)    # танцы/темы
    task_ids: list[str] = field(default_factory=list)  # отработанные задания
    comment: str = ""
    created_at: str = ""
    grade: Optional[int] = None        # 1–5, ставит педагог
    grade_comment: str = ""
    graded_by: str = ""                # teacher_id или ADM:<tg_id>
    graded_at: str = ""


@dataclass
class AthleteTask:
    """Задание педагога спортсмену: упражнение + минуты. Открыто, пока педагог не закроет."""
    task_id: str               # TK-XXXXXX
    student_id: str
    teacher_id: str
    exercise: str
    minutes: int
    comment: str = ""
    source: str = "teacher"    # teacher | lecture
    created_at: str = ""
    status: str = "open"       # open | closed
    closed_at: str = ""
    # домашнее задание группе (решение владельца 15.10.2026): одна выдача — общий batch_id у всех учениц
    batch_id: str = ""         # HW-XXXXXX; пусто — задание одному спортсмену
    group_id: str = ""         # группа, которой выдано
    grade: int = 0             # оценка педагога за выполнение, 1–5; 0 — не оценено
    grade_comment: str = ""
    graded_at: str = ""
    # видео выполнения от спортсмена (решение владельца 02.11.2026): ссылки на файлы Telegram через `|` —
    # `video:<file_id>` / `note:<file_id>` (кружок) / `doc:<file_id>` (файлом); хранит Telegram, сервер не качает
    video_ids: str = ""

    @property
    def videos(self) -> list[str]:
        return [v for v in self.video_ids.split("|") if v]
