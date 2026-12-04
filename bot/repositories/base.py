"""
Базовый репозиторий.

Ключевые решения для продакшена:
- Все public-методы async: gspread-вызовы уходят в asyncio.to_thread(),
  event loop не блокируется.
- TTL-кеш (300 сек / 5 мин, см. _CACHE_TTL) на get_all_records: снижает
  нагрузку на Sheets API (лимит 60 req/min). Инвалидируется при любой записи.
- Retry с backoff для HTTP 429 / 503: временные сбои API не долетают до пользователя.
- Запись по ключу (`_locked_row`): под замком листа, индекс строки проверяется по живому
  листу перед записью — конкурентные удаления/вставки не сдвигают запись в чужую строку (I1).
"""
from __future__ import annotations
import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Any

import gspread
import requests.exceptions
from gspread.utils import ValueInputOption
from urllib3.exceptions import ProtocolError

from .sheets_client import SheetsClient

logger = logging.getLogger(__name__)

_CACHE_TTL: float = 300.0     # секунды кеширования чтений (инвалидируется при любой записи)
# Устаревший кеш (старше TTL, но моложе этого порога) отдаётся сразу, а лист дочитывается в фоне
# (stale-while-revalidate, 14.10.2026): запрос кабинета не ждёт Google 0,3–10 с. Старше порога —
# прогрев, видимо, не работает: ждём свежие данные.
_STALE_MAX: float = 1800.0
_READ_RETRIES_ON_WRITE: int = 3   # чтение совпало с записью — перечитать (иначе кеш потерял бы запись)
_RETRY_ATTEMPTS: int = 3
_RETRY_STATUSES: frozenset[int] = frozenset({429, 500, 503})
_RETRY_NETWORK_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    ProtocolError,
)


def _retry_wait(status: int, attempt: int) -> int:
    """Пауза перед повтором: 429 (квота «запросов в минуту») ждём 10 → 20 → 40 с — окно квоты
    в минуту должно успеть обновиться; 500/503 и сеть — 5 → 10 → 20 с."""
    return (10 if status == 429 else 5) * (2 ** attempt)


def _with_retry(func, *args, **kwargs):
    """
    Синхронный retry для gspread-вызовов внутри потока.
    При 429/500/503 и сетевых разрывах делает экспоненциальный backoff (см. _retry_wait).
    """
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            return func(*args, **kwargs)
        except gspread.exceptions.APIError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 0)
            if status in _RETRY_STATUSES and attempt < _RETRY_ATTEMPTS - 1:
                wait = _retry_wait(status, attempt)
                logger.warning(
                    "Sheets API error %s, retry %d/%d in %ds",
                    status, attempt + 1, _RETRY_ATTEMPTS, wait,
                )
                time.sleep(wait)
            else:
                raise
        except _RETRY_NETWORK_ERRORS as exc:
            if attempt < _RETRY_ATTEMPTS - 1:
                wait = 5 * (2 ** attempt)
                logger.warning(
                    "Network error, retry %d/%d in %ds: %s",
                    attempt + 1, _RETRY_ATTEMPTS, wait, exc,
                )
                time.sleep(wait)
            else:
                raise


def _norm(value: Any) -> str:
    """Значение ключа как строка: None → '', целые из float-ячеек ('850.0') → '850'."""
    s = "" if value is None else str(value).strip()
    if s.endswith(".0") and s[:-2].lstrip("-").isdigit():
        return s[:-2]
    return s


class BaseRepository:
    # Кеш разделяется между всеми инстансами: sheet_name → (records, timestamp)
    _cache: dict[str, tuple[list, float]] = {}
    # Разобранные строки (dataclass'ы) поверх кеша записей: номер версии листа растёт при любой
    # правке/сбросе кеша — пока он тот же и список записей тот же, парсинг не повторяется.
    _gen: dict[str, int] = {}
    _parsed: dict[str, tuple[int, int, list]] = {}
    # Замок на лист: «найти строку → записать» не перемешивается между корутинами
    _locks: dict[str, asyncio.Lock] = {}
    # Заголовки листов (строка 1) — для проверки ключевой ячейки по живому листу
    _headers: dict[str, list[str]] = {}
    # Одно чтение листа на всех (single-flight): параллельные запросы ждут уже идущее чтение
    _inflight: dict[str, asyncio.Task] = {}
    # Сильные ссылки на фоновые задачи stale-while-revalidate, чтобы GC не отменил их до завершения
    _bg_tasks: set[asyncio.Task] = set()
    # Счётчик записей в лист: чтение, во время которого была запись, кеш не перезаписывает
    _writes: dict[str, int] = {}

    def __init__(self, client: SheetsClient, sheet_name: str) -> None:
        self._client = client
        self._sheet_name = sheet_name

    @property
    def _ws(self) -> gspread.Worksheet:
        return self._client.get_worksheet(self._sheet_name)

    # ── Синхронные хелперы (выполняются внутри потока) ────────────────────────

    def _ws_ready(self) -> gspread.Worksheet:
        """Лист с повтором: первое обращение читает описание таблицы — тот же запрос к Google, что упирается
        в минутную квоту (429); без повтора ошибка вылетала мимо `_with_retry` вызова чтения/записи."""
        return _with_retry(self._client.get_worksheet, self._sheet_name)

    def _sync_all_records(self) -> list[dict[str, Any]]:
        t0 = time.monotonic()
        try:
            result = _with_retry(self._ws_ready().get_all_records, default_blank=None)
            logger.info("SHEETS read %s: %d rows in %.0f ms",
                        self._sheet_name, len(result), (time.monotonic() - t0) * 1000)
            return result
        except Exception as exc:
            logger.error("Ошибка чтения листа %s: %s", self._sheet_name, exc)
            raise

    def _sync_append_rows(self, rows: list[list[Any]]) -> None:
        t0 = time.monotonic()
        try:
            _with_retry(self._ws_ready().append_rows, rows, value_input_option="USER_ENTERED")
            logger.info("SHEETS append %s ×%d in %.0f ms",
                        self._sheet_name, len(rows), (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error("Ошибка добавления строк в %s: %s", self._sheet_name, exc)
            raise

    def _sync_append_row(self, values: list[Any], *, retry: bool = True) -> None:
        t0 = time.monotonic()
        try:
            append = self._ws_ready().append_row
            if retry:
                _with_retry(append, values, value_input_option="USER_ENTERED")
            else:
                append(values, value_input_option=ValueInputOption.user_entered)
            logger.info("SHEETS append %s in %.0f ms",
                        self._sheet_name, (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error("Ошибка записи в лист %s: %s", self._sheet_name, exc)
            raise

    def _sync_update_row(self, row_index: int, values: list[Any]) -> None:
        t0 = time.monotonic()
        try:
            _with_retry(self._ws_ready().update, f"A{row_index}", [values])
            logger.info("SHEETS update_row %s row=%d in %.0f ms",
                        self._sheet_name, row_index, (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error("Ошибка обновления строки %d в листе %s: %s", row_index, self._sheet_name, exc)
            raise

    def _sync_delete_row(self, row_index: int) -> None:
        t0 = time.monotonic()
        try:
            _with_retry(self._ws_ready().delete_rows, row_index)
            logger.info("SHEETS delete_row %s row=%d in %.0f ms",
                        self._sheet_name, row_index, (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error("Ошибка удаления строки %d в листе %s: %s", row_index, self._sheet_name, exc)
            raise

    def _sync_update_cell(self, row_index: int, col: int, value: Any) -> None:
        t0 = time.monotonic()
        try:
            _with_retry(self._ws_ready().update_cell, row_index, col, value)
            logger.info("SHEETS update_cell %s (%d,%d) in %.0f ms",
                        self._sheet_name, row_index, col, (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error(
                "Ошибка обновления ячейки (%d,%d) в листе %s: %s",
                row_index, col, self._sheet_name, exc,
            )
            raise

    def _sync_update_cells(self, row_index: int, cells: dict[int, Any], raw: bool = False) -> None:
        """Несколько ячеек строки — одним запросом (batch_update): каждое update_cell — ~0,25 с,
        подтверждение оплаты писало 10–15 ячеек подряд и отвечало 4–13 с.
        raw=True — текст как есть: иначе таблица превращает «2026-09» или «1-2» в дату."""
        from gspread.utils import rowcol_to_a1
        t0 = time.monotonic()
        data = [{"range": rowcol_to_a1(row_index, col), "values": [[value]]} for col, value in cells.items()]
        try:
            _with_retry(self._ws_ready().batch_update, data, raw=raw)       # по умолчанию USER_ENTERED — как update_cell
            logger.info("SHEETS update_cells %s row=%d cols=%s in %.0f ms", self._sheet_name, row_index,
                        ",".join(str(c) for c in cells), (time.monotonic() - t0) * 1000)
        except Exception as exc:
            logger.error("Ошибка обновления ячеек строки %d в листе %s: %s", row_index, self._sheet_name, exc)
            raise

    def _sync_row_values(self, row_index: int) -> list:
        return _with_retry(self._ws_ready().row_values, row_index)

    # ── Запись по ключу (I1) ──────────────────────────────────────────────────

    def _sheet_lock(self) -> asyncio.Lock:
        return BaseRepository._locks.setdefault(self._sheet_name, asyncio.Lock())

    async def _headers_of(self) -> list[str]:
        headers = BaseRepository._headers.get(self._sheet_name)
        if headers is None:
            headers = [str(h) for h in await asyncio.to_thread(self._sync_row_values, 1)]
            BaseRepository._headers[self._sheet_name] = headers
        return headers

    @staticmethod
    def _matches(row: dict, key: dict) -> bool:
        return all(_norm(row.get(col)) == _norm(value) for col, value in key.items())

    async def _verified_row_index(self, key: dict) -> int | None:
        """Индекс строки по ключу: из кеша, но перед возвратом ключевые ячейки перечитываются
        с живого листа. Не совпало (лист сдвинулся) — кеш сбрасывается и поиск повторяется."""
        for attempt in (1, 2):
            records = await self._all_records()
            idx = next((i + 2 for i, row in enumerate(records) if self._matches(row, key)), None)
            if idx is None:
                return None
            headers = await self._headers_of()
            live = await asyncio.to_thread(self._sync_row_values, idx)
            live_row = {h: (live[i] if i < len(live) else "") for i, h in enumerate(headers)}
            if self._matches(live_row, key):
                return idx
            logger.warning("SHEETS %s: строка %d не совпала с ключом %s — лист изменился, перечитываю (%d/2)",
                           self._sheet_name, idx, key, attempt)
            self._invalidate_cache()
            BaseRepository._headers.pop(self._sheet_name, None)
        logger.error("SHEETS %s: строка по ключу %s не найдена после перечитывания — запись отменена",
                     self._sheet_name, key)
        return None

    @asynccontextmanager
    async def _locked_row(self, **key):
        """`async with self._locked_row(group_id=gid) as row_idx:` — строка для записи.

        Держит замок листа на время блока, так что «найти → записать» атомарно относительно
        других корутин; row_idx = None — строки нет (лист не трогаем).
        """
        async with self._sheet_lock():
            yield await self._verified_row_index(key)

    async def _delete_all_where(self, **key) -> int:
        """Удалить все строки по ключу (каждая — заново найдена и проверена)."""
        deleted = 0
        while True:
            async with self._locked_row(**key) as row_idx:
                if row_idx is None:
                    return deleted
                await self._delete_row(row_idx)
                deleted += 1

    # ── Инвалидация кеша ──────────────────────────────────────────────────────

    def _bump(self) -> None:
        BaseRepository._gen[self._sheet_name] = BaseRepository._gen.get(self._sheet_name, 0) + 1

    def _invalidate_cache(self) -> None:
        self._bump()
        self._mark_write()
        BaseRepository._cache.pop(self._sheet_name, None)

    def _mark_write(self) -> None:
        BaseRepository._writes[self._sheet_name] = BaseRepository._writes.get(self._sheet_name, 0) + 1

    # ── Правка кеша на месте (экономит чтение листа после каждой записи) ─────
    # Сохраняем семантику get_all_records(default_blank=None): пусто → None,
    # целые числа → int. Ключевые ячейки перед каждой записью всё равно сверяются
    # с живым листом (_verified_row_index), так что расхождение кеша не опасно.

    @staticmethod
    def _coerce(value: Any) -> Any:
        if value is None or value == "":
            return None
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
        return value

    def _cached_records(self) -> list | None:
        cached = BaseRepository._cache.get(self._sheet_name)
        return cached[0] if cached else None

    def _patch_cache(self, row_index: int, values: list[Any] | None = None,
                     cell: tuple[int, Any] | None = None, delete: bool = False, append: bool = False) -> None:
        self._bump()
        self._mark_write()
        records = self._cached_records()
        headers = BaseRepository._headers.get(self._sheet_name)
        if records is None or headers is None:
            self._invalidate_cache()
            return
        if append:
            records.append({h: self._coerce(values[i] if values and i < len(values) else None)
                            for i, h in enumerate(headers)})
            return
        idx = row_index - 2
        if not 0 <= idx < len(records):
            self._invalidate_cache()
            return
        if delete:
            del records[idx]
        elif cell is not None:
            col, value = cell
            if not 1 <= col <= len(headers):
                self._invalidate_cache()
                return
            records[idx][headers[col - 1]] = self._coerce(value)
        elif values is not None:
            records[idx] = {h: self._coerce(values[i] if i < len(values) else None) for i, h in enumerate(headers)}

    # ── Async public helpers (вызываются из async-методов репозиториев) ───────

    async def refresh(self) -> None:
        """Перечитать лист в кеш независимо от возраста — для фонового прогрева.

        Обычный get_all() при живом кеше в таблицу не ходит, поэтому прогрев раз в
        240 с при TTL 300 с ничего не обновлял: лист протухал на 300-й секунде и до
        480-й каждый запрос кабинета читал Google сам (по 0,3–0,7 с на лист).
        """
        await self._load()

    @classmethod
    async def refresh_many(
        cls, repos: list[BaseRepository], *, parallel: int = 4,
    ) -> dict[str, BaseException | None]:
        """Обновить кеши одним batchGet на клиент, сохранив single-flight каждого листа.

        Задачи резервируются до первого await: запрос экрана присоединится к тому же
        чтению. Уже идущее чтение не дублируется, а запись во время batchGet приводит
        к обычной безопасной перечитке только изменённого листа.
        """
        loop = asyncio.get_running_loop()
        fallback_sem = asyncio.Semaphore(parallel)
        tasks: dict[str, asyncio.Task] = {}
        groups: dict[SheetsClient, list[BaseRepository]] = {}
        seen: set[str] = set()
        for repo in repos:
            name = repo._sheet_name
            if name in seen:
                continue
            seen.add(name)
            task = cls._inflight.get(name)
            if task is not None and not task.done() and task.get_loop() is loop:
                tasks[name] = task
            else:
                groups.setdefault(repo._client, []).append(repo)
        for client, group in groups.items():
            names = [repo._sheet_name for repo in group]
            epochs = {name: cls._writes.get(name, 0) for name in names}
            batch = loop.create_task(asyncio.to_thread(_with_retry, client.get_all_records_batch, names))
            for repo in group:
                name = repo._sheet_name
                task = loop.create_task(repo._read_batch_into_cache(batch, epochs[name], fallback_sem))
                cls._inflight[name] = task
                tasks[name] = task

                def forget(t, name=name):
                    if cls._inflight.get(name) is t:
                        cls._inflight.pop(name, None)
                task.add_done_callback(forget)
        results = await asyncio.gather(*(asyncio.shield(task) for task in tasks.values()), return_exceptions=True)
        return {name: value if isinstance(value, BaseException) else None
                for name, value in zip(tasks, results, strict=True)}

    async def _read_batch_into_cache(
        self, batch: asyncio.Task, epoch: int, fallback_sem: asyncio.Semaphore,
    ) -> list[dict[str, Any]]:
        name = self._sheet_name
        try:
            results = await asyncio.shield(batch)
        except Exception as exc:
            if isinstance(exc, gspread.exceptions.APIError) and exc.response.status_code == 429:
                # Retry уже исчерпан; 25 отдельных запросов в то же окно только
                # усугубят квоту. Старый кеш остаётся, следующий цикл повторит batch.
                raise
            logger.warning("Пакетный прогрев %s недоступен, читаю отдельно: %s", name, exc)
            async with fallback_sem:
                return await self._read_into_cache()
        records = results[name]
        if isinstance(records, Exception):
            raise records
        if BaseRepository._writes.get(name, 0) != epoch:
            async with fallback_sem:
                return await self._read_into_cache()
        self._bump()
        BaseRepository._cache[name] = (records, time.monotonic())
        return records

    async def _load(self) -> list[dict[str, Any]]:
        """Прочитать лист в кеш. Одно чтение на всех: если лист уже читается — ждём его (single-flight)."""
        name = self._sheet_name
        loop = asyncio.get_running_loop()
        task = BaseRepository._inflight.get(name)
        if task is None or task.done() or task.get_loop() is not loop:
            task = loop.create_task(self._read_into_cache())
            BaseRepository._inflight[name] = task

            def _forget(t, name=name):
                if BaseRepository._inflight.get(name) is t:
                    BaseRepository._inflight.pop(name, None)
            task.add_done_callback(_forget)
        return await asyncio.shield(task)

    async def _read_into_cache(self) -> list[dict[str, Any]]:
        """Чтение листа; если во время него была запись — перечитать: иначе старые строки затёрли бы
        в кеше только что записанное (запись правит кеш на месте, а чтение кладёт свой снимок поверх)."""
        name = self._sheet_name
        records: list[dict[str, Any]] = []
        for _ in range(_READ_RETRIES_ON_WRITE):
            epoch = BaseRepository._writes.get(name, 0)
            records = await asyncio.to_thread(self._sync_all_records)
            if BaseRepository._writes.get(name, 0) == epoch:
                break
            logger.info("Лист %s: во время чтения была запись — перечитываю", name)
        self._bump()
        BaseRepository._cache[name] = (records, time.monotonic())
        return records

    def _refresh_in_background(self) -> None:
        """Устаревший кеш уже отдали — дочитать лист в фоне (ошибку только записать в журнал)."""
        if self._sheet_name in BaseRepository._inflight:
            return

        async def run() -> None:
            try:
                await self._load()
            except Exception as exc:
                logger.warning("Фоновое обновление листа %s не удалось: %s", self._sheet_name, exc)
        task = asyncio.get_running_loop().create_task(run())
        BaseRepository._bg_tasks.add(task)
        task.add_done_callback(BaseRepository._bg_tasks.discard)

    async def _parsed_all(self, parse) -> list:
        """Все строки листа, разобранные `parse`, — один раз на версию листа (копия списка).

        Сводка педагога вызывала get_all() занятий 124 раза за запрос: 235 тыс. dataclass'ов.
        Объекты общие между вызовами — менять их можно только перед записью в лист.
        """
        records = await self._all_records()
        sheet = getattr(self, "_sheet_name", None)
        if sheet is None:
            return [parse(r) for r in records]
        gen = BaseRepository._gen.get(sheet, 0)
        memo = BaseRepository._parsed.get(sheet)
        if memo is not None and memo[0] == gen and memo[1] == id(records):
            return list(memo[2])
        items = [parse(r) for r in records]
        BaseRepository._parsed[sheet] = (gen, id(records), items)
        return list(items)

    async def _all_records(self) -> list[dict[str, Any]]:
        """Все записи листа: свежий кеш — сразу; устаревший (до _STALE_MAX) — сразу и фоновое чтение;
        кеша нет или он совсем старый — одно общее чтение листа (single-flight)."""
        cached = BaseRepository._cache.get(self._sheet_name)
        if cached:
            age = time.monotonic() - cached[1]
            if age < _CACHE_TTL:
                return cached[0]
            if age < _STALE_MAX:
                self._refresh_in_background()
                return cached[0]
        return await self._load()

    async def _append_row(self, values: list[Any], *, retry: bool = True) -> None:
        if retry:
            await asyncio.to_thread(self._sync_append_row, values)
        else:
            await asyncio.to_thread(self._sync_append_row, values, retry=False)
        self._patch_cache(0, values=values, append=True)

    async def _append_rows(self, rows: list[list[Any]]) -> None:
        """Несколько строк одним запросом к Google (а не по запросу на строку)."""
        if not rows:
            return
        await asyncio.to_thread(self._sync_append_rows, rows)
        for values in rows:
            self._patch_cache(0, values=values, append=True)

    async def _find_row_index(self, col_header: str, value: str) -> int | None:
        """
        Ищет строку по значению в колонке col_header.
        Использует кешированные данные — без лишнего API-вызова.
        Возвращает 1-based row index (с учётом заголовка) или None.
        """
        records = await self._all_records()
        for i, row in enumerate(records):
            if str(row.get(col_header) or "").strip() == str(value):
                return i + 2  # строка 1 = заголовок, данные с 2
        return None

    async def _update_row(self, row_index: int, values: list[Any]) -> None:
        await asyncio.to_thread(self._sync_update_row, row_index, values)
        self._patch_cache(row_index, values=values)

    async def _delete_row(self, row_index: int) -> None:
        await asyncio.to_thread(self._sync_delete_row, row_index)
        self._patch_cache(row_index, delete=True)

    async def _update_cell(self, row_index: int, col: int, value: Any) -> None:
        await asyncio.to_thread(self._sync_update_cell, row_index, col, value)
        self._patch_cache(row_index, cell=(col, value))

    async def _update_cells(self, row_index: int, cells: dict[int, Any], raw: bool = False) -> None:
        """Записать несколько ячеек строки одним запросом к Google ({колонка: значение})."""
        if not cells:
            return
        await asyncio.to_thread(self._sync_update_cells, row_index, cells, raw)
        for col, value in cells.items():
            self._patch_cache(row_index, cell=(col, value))
