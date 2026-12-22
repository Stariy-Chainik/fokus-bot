"""Нормализация имён и поисковых запросов."""
from __future__ import annotations


def norm_name(name: str) -> str:
    """Имя для сравнения: без регистра, лишних пробелов и различия «ё/е»."""
    return " ".join(name.casefold().replace("ё", "е").split())


def normalize_query(query: str | None) -> str:
    """Поисковый запрос из чата: одиночные пробелы, нижний регистр."""
    return " ".join((query or "").split()).lower()


def surname_matches(student_name: str, query: str) -> bool:
    """Имя карточки начинается с запроса (фамилия в карточке всегда первая)."""
    return student_name.lower().startswith(query.lower())
