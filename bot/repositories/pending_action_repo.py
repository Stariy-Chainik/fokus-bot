"""Очередь решений администратора — лист `pending_actions`.

Раньше ожидающие решения жили только в сообщениях Telegram: пришёл чек или
уведомление о наличных — подтвердить можно было лишь с той кнопки. Здесь они
хранятся, поэтому очередь видна в кабинете и не теряется.

Строка закрывается, откуда бы решение ни пришло (кнопка в чате или кабинет),
так что очередь показывает только то, что действительно ждёт администратора.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .base import BaseRepository

logger = logging.getLogger(__name__)

# Колонки листа `pending_actions` (1-based):
# action_id | kind | student_id | student_name | period_month | amount | method |
# parent_addr | file_id | file_type | comment | created_at | status | decided_at | decided_by_tg_id |
# teacher_keys | held_by | receipt_check
_FILE_ID_COL = 9
_FILE_TYPE_COL = 10
_STATUS_COL = 13
_DECIDED_AT_COL = 14
_DECIDED_BY_COL = 15
_HELD_BY_COL = 17
_RECEIPT_CHECK_COL = 18

KIND_CASH = "cash"          # родитель сообщил об оплате наличными
KIND_RECEIPT = "receipt"    # родитель прислал чек о переводе
KIND_CHILD = "child"        # родитель просит привязать ещё одного ребёнка

OPEN = "open"
DONE = "done"
REJECTED = "rejected"


@dataclass
class PendingAction:
    action_id: str
    kind: str
    student_id: str
    student_name: str
    period_month: str
    amount: int
    method: str
    parent_addr: str          # «123» для Telegram, «m456» для MAX (parent_notifier.fmt_addr)
    file_id: str              # чек: file_id в Telegram
    file_type: str            # photo | document
    comment: str
    created_at: str
    status: str = OPEN
    decided_at: str = ""
    decided_by_tg_id: int = 0
    teacher_keys: str = ""    # за кого платили: ключи начислений через «|» (пусто — за всё по порядку имён);
                              # с 05.10.2026 — снимок остатков на момент заявки: `TCH-0013=2600|SUB:GRP-0019=800`
    held_by: str = ""         # наличные у педагога (teacher_id): зачтёт администратор, когда получит деньги
    receipt_check: str = ""   # сверка суммы в чеке (bot/services/receipt_check.py): `ok:7650` / `diff:4250` /
                              # `unread`; `:g` — чек на несколько заявок («Оплатить всё»), сумма сверена с их суммой
                              # `diff:4250:7650:g` — чек 4250 ₽, суммарно заявлено 7650 ₽

    @property
    def receipt_amount(self) -> Optional[int]:
        parts = self.receipt_check.split(":")
        return int(parts[1]) if parts[0] in ("ok", "diff") and len(parts) > 1 and parts[1].isdigit() else None

    @property
    def receipt_match(self) -> Optional[bool]:
        return {"ok": True, "diff": False}.get(self.receipt_check.split(":")[0])

    @property
    def receipt_group(self) -> bool:
        return self.receipt_check.endswith(":g")

    @property
    def receipt_group_claimed(self) -> Optional[int]:
        parts = self.receipt_check.split(":")
        if len(parts) == 4 and parts[0] == "diff" and parts[-1] == "g" and parts[2].isdigit():
            return int(parts[2])
        return None  # в старых групповых сверках сохранялась только сумма чека

    @property
    def keys(self) -> list[str]:
        return [k.split("=", 1)[0] for k in self.teacher_keys.split("|") if k]

    @property
    def key_amounts(self) -> dict[str, int]:
        """Сколько остатка было по каждому начислению, когда родитель подавал заявку (пусто — не записано).
        Подтверждение зачитывает ровно их: занятия, отмеченные после заявки, остаются неоплаченными
        под своим именем, а не «съедают» деньги за более ранние (случай Ким Алины 25.09.2026)."""
        out: dict[str, int] = {}
        for chunk in self.teacher_keys.split("|"):
            if "=" in chunk:
                k, v = chunk.rsplit("=", 1)
                if v.isdigit():
                    out[k] = int(v)
        return out


def _row_to_action(row: dict) -> PendingAction:
    return PendingAction(
        action_id=str(row.get("action_id") or ""),
        kind=str(row.get("kind") or ""),
        student_id=str(row.get("student_id") or ""),
        student_name=str(row.get("student_name") or ""),
        period_month=str(row.get("period_month") or ""),
        amount=int(row.get("amount") or 0),
        method=str(row.get("method") or ""),
        parent_addr=str(row.get("parent_addr") or ""),
        file_id=str(row.get("file_id") or ""),
        file_type=str(row.get("file_type") or ""),
        comment=str(row.get("comment") or ""),
        created_at=str(row.get("created_at") or ""),
        status=str(row.get("status") or OPEN),
        decided_at=str(row.get("decided_at") or ""),
        decided_by_tg_id=int(row.get("decided_by_tg_id") or 0),
        teacher_keys=str(row.get("teacher_keys") or ""),
        held_by=str(row.get("held_by") or ""),
        receipt_check=str(row.get("receipt_check") or ""),
    )


class PendingActionRepository(BaseRepository):
    async def get_all(self) -> list[PendingAction]:
        return [_row_to_action(r) for r in await self._all_records() if r.get("action_id")]

    async def get_open(self) -> list[PendingAction]:
        return [a for a in await self.get_all() if a.status == OPEN]

    async def get_by_id(self, action_id: str) -> Optional[PendingAction]:
        """Строка по id; если номер задвоился — сначала открытая копия, чтобы её можно было закрыть."""
        same = [a for a in await self.get_all() if a.action_id == action_id]
        return next((a for a in same if a.status == OPEN), same[0] if same else None)

    async def add(
        self, kind: str, student_id: str, student_name: str, period_month: str = "",
        amount: int = 0, method: str = "", parent_addr: str = "",
        file_id: str = "", file_type: str = "", comment: str = "", teacher_keys: str = "",
        held_by: str = "",
    ) -> PendingAction:
        # Номер выдаём под замком листа: два тапа родителя подряд (наличные «оплатить»
        # дважды в секунду) иначе читали один max и получали один ACT-номер на обоих.
        async with self._sheet_lock():
            rows = await self.get_all()
            action_id = f"ACT-{max((int(a.action_id.split('-')[-1]) for a in rows if a.action_id[4:].isdigit()), default=0) + 1:06d}"
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            await self._append_row([
                action_id, kind, student_id, student_name, period_month, amount, method,
                parent_addr, file_id, file_type, comment, now, OPEN, "", "", teacher_keys, held_by, "",
            ])
        return PendingAction(action_id, kind, student_id, student_name, period_month, amount,
                             method, parent_addr, file_id, file_type, comment, now,
                             teacher_keys=teacher_keys, held_by=held_by)

    async def set_file(self, action_id: str, file_id: str, file_type: str) -> bool:
        """Чек, пересланный администраторам в Telegram уже после создания заявки (MAX): записать file_id,
        чтобы кабинет показал его картинкой, как чеки из Telegram и кабинета (30.10.2026, чек Игнатовой)."""
        async with self._locked_row(action_id=action_id, status=OPEN) as row_idx:
            if row_idx is None:
                return False
            await self._update_cells(row_idx, {_FILE_ID_COL: file_id, _FILE_TYPE_COL: file_type})
            return True

    async def set_receipt_check(self, action_id: str, value: str) -> bool:
        """Результат сверки суммы в чеке с заявкой (`receipt_check`); только у открытой строки."""
        async with self._locked_row(action_id=action_id, status=OPEN) as row_idx:
            if row_idx is None:
                return False
            await self._update_cell(row_idx, _RECEIPT_CHECK_COL, value)
            return True

    async def set_held_by(self, action_id: str, teacher_id: str) -> bool:
        """Педагог подтвердил, что наличные у него: заявка остаётся открытой — ждёт администратора."""
        async with self._locked_row(action_id=action_id, status=OPEN) as row_idx:
            if row_idx is None:
                return False
            await self._update_cell(row_idx, _HELD_BY_COL, teacher_id)
            return True

    async def _close_open_rows(self, action_id: str, status: str, decided_by_tg_id: int) -> int:
        """Закрыть все ОТКРЫТЫЕ строки с этим id (задвоенные номера — тоже).

        Каждая строка ищется по ключу (id, status=open) и перед записью сверяется
        с живым листом, так что параллельное решение по той же заявке промахнётся
        и вернёт 0 — второго зачисления не будет.
        """
        closed = 0
        while True:
            async with self._locked_row(action_id=action_id, status=OPEN) as row_idx:
                if row_idx is None:
                    return closed
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                await self._update_cells(row_idx, {_STATUS_COL: status, _DECIDED_AT_COL: now,
                                                   _DECIDED_BY_COL: decided_by_tg_id})
                closed += 1

    async def claim(self, action_id: str, status: str, decided_by_tg_id: int = 0) -> bool:
        """Занять решение: `open` → status, один раз. False — кто-то решил раньше."""
        closed = await self._close_open_rows(action_id, status, decided_by_tg_id)
        if not closed:
            logger.info("Очередь решений: %s уже закрыта — повтор не проводим", action_id)
        return closed > 0

    async def close(self, action_id: str, status: str, decided_by_tg_id: int = 0) -> bool:
        return await self._close_open_rows(action_id, status, decided_by_tg_id) > 0

    async def close_for_period(
        self, student_id: str, period_month: str, status: str, decided_by_tg_id: int = 0,
        kinds: tuple = (KIND_CASH, KIND_RECEIPT),
    ) -> int:
        """Закрыть все открытые оплаты ученика за месяц — решение принято в чате или кабинете.

        Наличные у педагога (held_by) не трогаем: деньги ещё не у школы, заявку закрывает
        только решение по ней самой — иначе администратор потерял бы их из виду.
        """
        closed = 0
        for a in await self.get_open():
            if (a.student_id == student_id and a.period_month == period_month and a.kind in kinds
                    and not a.held_by):
                if await self.close(a.action_id, status, decided_by_tg_id):
                    closed += 1
        return closed
