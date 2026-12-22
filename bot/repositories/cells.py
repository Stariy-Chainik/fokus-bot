"""Разбор ячеек Google Sheets: числа приходят как int, float («826576855.0») или строка."""
from __future__ import annotations


def cell_int_or_none(value) -> int | None:
    """Целое из ячейки; пусто или не число — None."""
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return None


def cell_int(value) -> int:
    """Целое из ячейки; пусто или не число — 0."""
    return cell_int_or_none(value) or 0
