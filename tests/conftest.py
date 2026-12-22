"""Изоляция тестов от локального .env: настройки-списки (педагоги/группы)
сбрасываются в пустые, чтобы прод-конфиг не менял ожидания тестов."""
import pytest

from config.settings import settings

_RESET = {
    "individual_lesson_payers": {},
    "direct_pay_teacher_ids": "",
    "billing_teacher_ids": "",
    "full_bill_teacher_ids": "",
    "full_bill_groups": "",
    "revenue_share_groups": "",
    "salary_duration_groups": "",
    "shift_groups": "",
    "hall_rent_per_lesson": "",
    "student_lesson_rates": "",
    "parent_bills_since_period": "",     # границу истории родителя тесты включают явно
    "teacher_period_submit_enabled": True,   # на проде выключено; тесты сдачи периода включают явно
    "hall_rent_since_period": "",
    "hall_rent_student_rates": "",
    "parent_receipt_email": True,
    "athlete_group_ids": "GRP-0001",
    "subscription_edit_groups": "",
    "mergeable_groups": "",
    "subscription_share_groups": "",
    "max_miniapp_enabled": False,          # кнопки мини-приложения MAX тесты включают явно
    "max_parent_cabinet_only": False,
}


@pytest.fixture(autouse=True)
def _neutral_settings(monkeypatch):
    for name, value in _RESET.items():
        monkeypatch.setattr(settings, name, value)
    from bot.services import activity, payment_events, pending_queue, rate_history
    payment_events._deps.clear()
    rate_history.load([])
    activity.setup(None)      # лента изменений: тест DI включает её на живой лист — сбрасываем до и после
    pending_queue.setup(None)
    from bot.api import record
    record._recent.clear()    # память о недавних «Сохранить» общая для процесса — между тестами не переносим
    yield
    rate_history.load([])
    activity.setup(None)
