"""Администратор меняет только неоплаченный абонемент конкретного ученика за прошлый месяц."""
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess

import pytest

from bot.models.enums import GroupBillingMode, LessonType, PaymentStatus
from bot.utils.dates import last_periods
from tests.fakes import mk_group, mk_lesson, mk_payment
from tests.test_admin_api import PARENT_TG, _call, make_api

GID = "GRP-0029"
SID = "STU-0001"
KEY = f"SUB:{GID}"
GROUP = f"/api/admin/groups/{GID}"
URL = GROUP + "/overrides"
CURRENT, LAST, EARLIER, BEFORE = last_periods(4)
PRICE = {"periodMonth": LAST, "studentId": SID, "amount": 4125}


@pytest.fixture
def school(monkeypatch):
    dp, _ = make_api(monkeypatch)
    dp["group_repo"].items.append(mk_group(GID, billing_mode=GroupBillingMode.SUBSCRIPTION, price_full=5500))
    memberships = dp["student_group_repo"].rows
    memberships.extend([replace(m, group_id=GID, joined_period=EARLIER) for m in memberships])
    for ym in (BEFORE, EARLIER, LAST, CURRENT):
        dp["lesson_repo"].items.append(mk_lesson(ym, dp["teacher_repo"].items[0], f"{ym}-01", 60,
                                                LessonType.GROUP, group_id=GID))
    dp["payment_repo"].rows.extend([
        mk_payment("nov", SID, LAST, KEY, 5500),
        mk_payment("dec", SID, CURRENT, KEY, 5500),
        mk_payment("other", SID, LAST, "SUB:GRP-0002", 1500, PaymentStatus.PAID),
        mk_payment("another", "STU-0002", LAST, KEY, 5500, PaymentStatus.PAID),
    ])
    return dp


def billing(dp):
    status, data = _call(dp, "GET", GROUP + "?billing=1")
    assert status == 200
    return {m["id"]: m["unpaidPast"] for m in data["members"]}, data["overrides"]


def test_unpaid_history_and_invoice(school):
    dp = school
    assert billing(dp)[0] == {SID: {LAST: 5500, EARLIER: 5500}, "STU-0002": {EARLIER: 5500}}
    assert _call(dp, "PUT", URL, json=PRICE)[0] == 200
    assert billing(dp)[0][SID] == {LAST: 4125, EARLIER: 5500}
    assert _call(dp, "GET", f"/api/admin/bill/{SID}?ym={LAST}")[1]["total"] == 4125
    assert dp["payment_repo"].updated == [("nov", 4125)]
    assert dp["payment_repo"].rows[1].total_amount == 5500
    assert _call(dp, "PUT", URL, json={**PRICE, "periodMonth": EARLIER})[0] == 200
    assert not dp["payment_repo"].added
    assert _call(dp, "DELETE", URL, json=PRICE)[0] == 200
    assert dp["payment_repo"].rows[0].total_amount == 5500
    assert dp["group_repo"].items[-1].price_full == 5500


@pytest.mark.parametrize("paid", [1, 4125, 5500])
def test_payment_after_opening_blocks_save_and_removal(school, paid):
    dp = school
    assert _call(dp, "PUT", URL, json=PRICE)[0] == 200
    assert LAST in billing(dp)[0][SID]
    dp["payment_repo"].rows.append(mk_payment("received", SID, LAST, KEY, paid, PaymentStatus.PAID))
    for method in ("PUT", "DELETE"):
        status, result = _call(dp, method, URL, json={**PRICE, "amount": 7000})
        assert status == 409 and result["error"] == "subscription_paid"
    months, overrides = billing(dp)
    assert LAST not in months[SID] and overrides[0]["locked"] and overrides[0]["amount"] == 4125
    assert dp["payment_repo"].updated == [("nov", 4125)]


def test_exemption_clears_only_the_unpaid_invoice(school):
    dp = school
    assert _call(dp, "PUT", URL, json={**PRICE, "amount": 0})[0] == 200
    assert LAST not in billing(dp)[0][SID]
    assert dp["payment_repo"].updated == [("nov", 0)]
    assert _call(dp, "DELETE", URL, json=PRICE)[0] == 200
    assert dp["payment_repo"].updated[-1] == ("nov", 5500)


def test_student_who_changed_groups_can_only_edit_months_in_the_old_group(school):
    dp = school
    memberships = dp["student_group_repo"].rows
    memberships[:] = [replace(m, left_period=LAST) if (m.student_id, m.group_id) == (SID, GID) else m
                      for m in memberships]
    assert billing(dp)[0][SID] == {EARLIER: 5500}
    assert _call(dp, "PUT", URL, json=PRICE)[0] == 409
    assert _call(dp, "PUT", URL, json={**PRICE, "periodMonth": EARLIER})[0] == 200


def test_past_prices_require_admin_and_existing_individual_charge(school):
    dp = school
    assert _call(dp, "PUT", URL, tg_id=PARENT_TG, json=PRICE)[0] == 403
    for extra, code in [({"studentId": None}, 400), ({"periodMonth": BEFORE}, 409),
                        ({"periodMonth": "2025-13"}, 400), ({"amount": -1}, 400)]:
        assert _call(dp, "PUT", URL, json={**PRICE, **extra})[0] == code
    assert not dp["subscription_override_repo"].items
    assert _call(dp, "PUT", URL, json={**PRICE, "periodMonth": CURRENT, "studentId": None})[0] == 200
    assert _call(dp, "PUT", URL, json={**PRICE, "periodMonth": "*"})[0] == 200
    assert not dp["payment_repo"].updated


def test_past_subscription_selector():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the Mini App form")
    subprocess.run([node, str(Path(__file__).with_name("miniapp_past_subscriptions.cjs"))], check=True, timeout=5)
