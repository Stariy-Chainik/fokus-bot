"""Cold-start quota, gspread conversion parity and safety of a shared batch warmup."""
from __future__ import annotations

import asyncio
import copy
import logging
import threading
from types import SimpleNamespace

import gspread
import pytest
from gspread.http_client import HTTPClient
from gspread.spreadsheet import Spreadsheet

from bot.repositories import sheets_client as sc_mod
from bot.repositories.base import BaseRepository
from bot.repositories.sheets_client import SheetsClient
from bot.services import bg_health


@pytest.fixture(autouse=True)
def _clean_caches():
    stores = (BaseRepository._cache, BaseRepository._gen, BaseRepository._parsed,
              BaseRepository._headers, BaseRepository._inflight, BaseRepository._writes)
    for store in stores:
        store.clear()
    bg_health.clear()
    yield
    for store in stores:
        store.clear()
    bg_health.clear()


class _Http(HTTPClient):
    """Real gspread Spreadsheet/Worksheet objects, with no network or credentials."""

    def __init__(self, sheets):
        self.sheets = sheets
        self.calls = {"metadata": 0, "batch": 0, "single": 0}
        self.batches = []
        self.batch_started = threading.Event()
        self.release_batch = None
        self.fail_batch = False
        self.incomplete_batch = False

    def fetch_sheet_metadata(self, _id, params=None):
        self.calls["metadata"] += 1
        return {"properties": {"title": "Test"}, "sheets": [
            {"properties": {"sheetId": i, "title": name, "gridProperties": {"rowCount": 100, "columnCount": 5}}}
            for i, name in enumerate(self.sheets)
        ]}

    @staticmethod
    def _title(range_name):
        return range_name[1:-1].replace("''", "'")

    def values_get(self, _id, range_name, params=None):
        self.calls["single"] += 1
        return {"range": range_name, "majorDimension": "ROWS",
                "values": copy.deepcopy(self.sheets[self._title(range_name)])}

    def values_batch_get(self, _id, ranges, params=None):
        self.calls["batch"] += 1
        self.batches.append(ranges)
        snapshot = [{"values": copy.deepcopy(self.sheets[self._title(name)])} for name in ranges]
        self.batch_started.set()
        if self.release_batch is not None:
            assert self.release_batch.wait(3), "test did not release batch response"
        if self.fail_batch:
            raise gspread.exceptions.GSpreadException("batch unavailable")
        return {"valueRanges": snapshot[:-1] if self.incomplete_batch else snapshot}


def _client(monkeypatch, data):
    http = _Http(data)
    cfg = SimpleNamespace(google_credentials_dict={}, spreadsheet_id="TEST-SHEET")
    monkeypatch.setattr(sc_mod.Credentials, "from_service_account_info", lambda *a, **k: object())
    monkeypatch.setattr(sc_mod.gspread, "authorize", lambda _creds: SimpleNamespace(
        open_by_key=lambda _key: Spreadsheet(http, {"id": "TEST-SHEET"}),
    ))
    return SheetsClient(cfg), http  # type: ignore[arg-type]


@pytest.mark.parametrize("values", [
    [], [[]],
    [["id", "number", "blank"], ["001", "12.5"], ["7", "1,234", ""]],
    [["id", "text"], [], ["2", "literal"]],
    [["id"], ["1", "extra"]],
    [["id", "id"], ["1", "2"]],
    [["id"], ["1", "", "extra"]],
])
def test_batch_records_match_real_gspread_get_all_records(monkeypatch, values):
    client, _http = _client(monkeypatch, {"O'Brien": values})
    worksheet = client.get_worksheet("O'Brien")
    try:
        expected = worksheet.get_all_records(default_blank=None)
    except gspread.exceptions.GSpreadException as expected_error:
        actual_error = client.get_all_records_batch(["O'Brien"])["O'Brien"]
        assert isinstance(actual_error, type(expected_error))
        assert str(actual_error) == str(expected_error)
    else:
        assert client.get_all_records_batch(["O'Brien"])["O'Brien"] == expected


def test_cold_warmup_reads_25_sheets_in_three_requests(monkeypatch):
    data = {f"sheet_{i}": [["id", "value"], [str(i), "x"]] for i in range(25)}
    client, http = _client(monkeypatch, data)
    repos = [BaseRepository(client, name) for name in data]
    results = asyncio.run(BaseRepository.refresh_many(repos + [repos[0]]))
    assert results == dict.fromkeys(data)
    assert http.calls == {"metadata": 2, "batch": 1, "single": 0}
    # Foreground reads and normal worksheet lookups reuse the batch caches/catalog.
    for repo in repos:
        assert len(asyncio.run(repo._all_records())) == 1
        client.get_worksheet(repo._sheet_name)
    assert http.calls == {"metadata": 2, "batch": 1, "single": 0}


def test_missing_sheet_does_not_break_other_sheets_and_is_discovered_later(monkeypatch):
    client, http = _client(monkeypatch, {"present": [["id"], ["1"]]})
    repos = [BaseRepository(client, name) for name in ("present", "new")]
    first = asyncio.run(BaseRepository.refresh_many(repos))
    assert first["present"] is None and isinstance(first["new"], gspread.exceptions.WorksheetNotFound)
    assert "new" not in BaseRepository._cache
    http.sheets["new"] = [["id"], ["2"]]
    assert asyncio.run(BaseRepository.refresh_many(repos)) == {"present": None, "new": None}
    assert BaseRepository._cache["new"][0] == [{"id": 2}]


@pytest.mark.parametrize("failure", ["fail_batch", "incomplete_batch"])
def test_batch_api_failure_falls_back_to_normal_sheet_reads(monkeypatch, failure):
    client, http = _client(monkeypatch, {"one": [["id"], ["1"]], "two": [["id"], ["2"]]})
    setattr(http, failure, True)
    repos = [BaseRepository(client, name) for name in ("one", "two")]
    assert asyncio.run(BaseRepository.refresh_many(repos)) == {"one": None, "two": None}
    assert http.calls == {"metadata": 2, "batch": 1, "single": 2}
    assert BaseRepository._cache["one"][0] == [{"id": 1}]
    assert BaseRepository._cache["two"][0] == [{"id": 2}]


def test_foreground_joins_batch_and_cancellation_does_not_cancel_shared_read(monkeypatch):
    client, http = _client(monkeypatch, {"one": [["id"], ["1"]]})
    repo = BaseRepository(client, "one")
    http.release_batch = threading.Event()

    async def run():
        warmer = asyncio.create_task(BaseRepository.refresh_many([repo]))
        assert await asyncio.to_thread(http.batch_started.wait, 2)
        foreground = asyncio.create_task(repo._all_records())
        cancelled = asyncio.create_task(repo._all_records())
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        http.release_batch.set()
        assert await warmer == {"one": None}
        assert await foreground == [{"id": 1}]
        await asyncio.sleep(0)
        assert "one" not in BaseRepository._inflight

    asyncio.run(run())
    assert http.calls["single"] == 0 and http.calls["batch"] == 1


def test_write_during_batch_rereads_only_changed_sheet(monkeypatch):
    client, http = _client(monkeypatch, {"one": [["id"], ["1"]], "two": [["id"], ["2"]]})
    repos = [BaseRepository(client, name) for name in ("one", "two")]
    http.release_batch = threading.Event()

    async def run():
        warmer = asyncio.create_task(BaseRepository.refresh_many(repos))
        assert await asyncio.to_thread(http.batch_started.wait, 2)
        http.sheets["one"].append(["3"])
        repos[0]._invalidate_cache()  # the normal write path increments the sheet epoch
        http.release_batch.set()
        assert await warmer == {"one": None, "two": None}
        assert await repos[0]._all_records() == [{"id": 1}, {"id": 3}]
        assert await repos[1]._all_records() == [{"id": 2}]

    asyncio.run(run())
    assert http.calls == {"metadata": 2, "batch": 1, "single": 1}


def test_batch_joins_existing_foreground_read_without_reading_sheet_twice(monkeypatch):
    client, http = _client(monkeypatch, {"one": [["id"], ["1"]], "two": [["id"], ["2"]]})
    repos = [BaseRepository(client, name) for name in ("one", "two")]
    single_started, release_single = threading.Event(), threading.Event()
    original_get = http.values_get

    def delayed_get(*args, **kwargs):
        single_started.set()
        assert release_single.wait(3)
        return original_get(*args, **kwargs)

    monkeypatch.setattr(http, "values_get", delayed_get)

    async def run():
        foreground = asyncio.create_task(repos[0]._all_records())
        assert await asyncio.to_thread(single_started.wait, 2)
        warmer = asyncio.create_task(BaseRepository.refresh_many(repos))
        assert await asyncio.to_thread(http.batch_started.wait, 2)
        release_single.set()
        assert await foreground == [{"id": 1}]
        assert await warmer == {"one": None, "two": None}

    asyncio.run(run())
    assert http.batches == [["'two'"]]
    assert http.calls == {"metadata": 2, "batch": 1, "single": 1}


def test_exhausted_batch_quota_keeps_cache_without_fanning_out(monkeypatch):
    import bot.repositories.base as base_mod

    data = {f"sheet_{i}": [["id"], [str(i)]] for i in range(25)}
    client, http = _client(monkeypatch, data)
    repos = [BaseRepository(client, name) for name in data]
    old_cache = {name: ([{"id": "previous"}], 1.0) for name in data}
    BaseRepository._cache.update(old_cache)
    waits = []
    monkeypatch.setattr(base_mod.time, "sleep", waits.append)

    def quota_get(*args, **kwargs):
        http.calls["batch"] += 1
        response = SimpleNamespace(status_code=429, json=lambda: {
            "error": {"code": 429, "message": "Read quota exceeded", "status": "RESOURCE_EXHAUSTED"},
        })
        raise gspread.exceptions.APIError(response)

    monkeypatch.setattr(http, "values_batch_get", quota_get)
    results = asyncio.run(BaseRepository.refresh_many(repos))
    assert len(results) == 25 and all(isinstance(exc, gspread.exceptions.APIError) for exc in results.values())
    assert BaseRepository._cache == old_cache
    assert http.calls == {"metadata": 2, "batch": 3, "single": 0}
    assert waits == [10, 20]


def test_warmer_reports_partial_failure_without_healthy_state(monkeypatch, caplog):
    import bot.__main__ as main_mod

    client, _http = _client(monkeypatch, {"good": [["id"], ["1"]], "bad": [["id", "id"], ["1", "2"]]})
    dp = SimpleNamespace(workflow_data={
        "lesson_repo": BaseRepository(client, "good"),
        "payment_repo": BaseRepository(client, "bad"),
        "student_repo": BaseRepository(client, "missing"),
    })
    caplog.set_level(logging.INFO)

    async def run():
        warmer = asyncio.create_task(main_mod._cache_warmer(dp, interval_sec=3600))
        try:
            async with asyncio.timeout(3):
                while "cache_warmer" not in bg_health.snapshot():
                    await asyncio.sleep(0.01)
            state = bg_health.snapshot()["cache_warmer"]
            assert state["consecutiveErrors"] == 1 and "lastOkAt" not in state
            assert "Прогрев кеша: 1/3 листов" in caplog.text
            assert "bad" not in BaseRepository._cache
        finally:
            warmer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await warmer

    asyncio.run(run())
