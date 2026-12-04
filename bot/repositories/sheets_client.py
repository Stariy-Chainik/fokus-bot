"""
Единая точка доступа к Google Spreadsheet.
Кешируем объекты листов, чтобы не делать лишних API-вызовов.
"""
import logging
import threading
import time
from typing import Any, Optional

import gspread
from google.oauth2.service_account import Credentials
from gspread.utils import fill_gaps, numericise_all, to_records

from config.settings import Settings

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


class SheetsClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._client: Optional[gspread.Client] = None
        self._spreadsheet: Optional[gspread.Spreadsheet] = None
        self._worksheets: dict[str, gspread.Worksheet] = {}
        self._catalog_loaded = False

    def _ensure_connected(self) -> None:
        if self._client is None:
            creds = Credentials.from_service_account_info(
                self._settings.google_credentials_dict,
                scopes=SCOPES,
            )
            self._client = gspread.authorize(creds)
            logger.info("Google Sheets client authorized")

        if self._spreadsheet is None:
            self._spreadsheet = self._client.open_by_key(self._settings.spreadsheet_id)
            logger.info("Spreadsheet opened: %s", self._settings.spreadsheet_id)

    def get_worksheet(self, sheet_name: str) -> gspread.Worksheet:
        ws = self._worksheets.get(sheet_name)
        if ws is not None:
            return ws
        with self._lock:
            ws = self._worksheets.get(sheet_name)
            if ws is None:
                self._load_worksheets()
                ws = self._worksheets.get(sheet_name)
                if ws is None:
                    raise gspread.exceptions.WorksheetNotFound(sheet_name)
            return ws

    def _load_worksheets(self) -> None:
        """Один запрос метаданных на все листы; вызывается под `_lock`."""
        self._ensure_connected()
        assert self._spreadsheet is not None
        worksheets = self._spreadsheet.worksheets()
        self._worksheets = {ws.title: ws for ws in worksheets}
        self._catalog_loaded = True

    def get_all_records_batch(self, sheet_names: list[str]) -> dict[str, list[dict[str, Any]] | Exception]:
        """Прогрев всех листов одним values:batchGet с обычными правилами get_all_records.

        Отсутствующий лист или некорректный заголовок не ломает остальные листы.
        Общая ошибка API пробрасывается: репозитории сохранят обычный путь чтения с retry.
        """
        started = time.monotonic()
        with self._lock:
            if not self._catalog_loaded or any(name not in self._worksheets for name in sheet_names):
                self._load_worksheets()
            assert self._spreadsheet is not None
            spreadsheet = self._spreadsheet
            present = [name for name in sheet_names if name in self._worksheets]
        result: dict[str, list[dict[str, Any]] | Exception] = {
            name: gspread.exceptions.WorksheetNotFound(name) for name in sheet_names if name not in present
        }
        if not present:
            return result
        ranges = ["'" + name.replace("'", "''") + "'" for name in present]
        response = spreadsheet.values_batch_get(ranges)
        value_ranges = response.get("valueRanges")
        if not isinstance(value_ranges, list) or len(value_ranges) != len(present):
            raise gspread.exceptions.GSpreadException("Incomplete Sheets batch response")
        for name, value_range in zip(present, value_ranges, strict=True):
            try:
                result[name] = self._records_from_values(value_range.get("values", []))
            except Exception as exc:
                result[name] = exc
        succeeded = sum(not isinstance(value, Exception) for value in result.values())
        logger.info("SHEETS batch read: %d/%d sheets in %.0f ms", succeeded, len(sheet_names),
                    (time.monotonic() - started) * 1000)
        return result

    @staticmethod
    def _records_from_values(values: list[list[Any]]) -> list[dict[str, Any]]:
        """Тот же разбор, что Worksheet.get_all_records(default_blank=None)."""
        padded = fill_gaps(values)
        if padded == [[]]:
            return []
        headers = padded[0]
        if len(headers) != len(set(headers)):
            raise gspread.exceptions.GSpreadException(
                "the header row in the worksheet is not unique, try passing 'expected_headers' to get_all_records"
            )
        rows = [numericise_all(row, default_blank=None) for row in padded[1:]]  # type: ignore[arg-type]
        return to_records(headers, rows)

    def invalidate_cache(self, sheet_name: Optional[str] = None) -> None:
        """Сбрасываем кеш листа (или всех листов) при необходимости переподключения."""
        with self._lock:
            if sheet_name:
                self._worksheets.pop(sheet_name, None)
            else:
                self._worksheets.clear()
            self._catalog_loaded = False
