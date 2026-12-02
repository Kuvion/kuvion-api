"""Нормализация названий и типов — перенос логики старого catalog_store.py.

Старая база хранит типы вперемешку (ru/en, «Фильм»/«movie»/«tv»), а аниме у
Кинопоиска — это жанр, а не тип. Эти функции приводят всё к паре
(kind, format):
  kind   ∈ film | serial | anime | cartoon   — категория каталога
  format ∈ movie | tv | ova | ona | special | web | music — форма выпуска
"""
import re

# kind (категория каталога) и его отображение — как в демо-слое фронта
KIND_RU = {"film": "Фильм", "serial": "Сериал", "anime": "Аниме", "cartoon": "Мультфильм"}
KINDS = tuple(KIND_RU)

FORMATS = ("movie", "tv", "ova", "ona", "special", "web", "music")

# Форматы, которые в старой базе приходили самостоятельными «типами»
_FORMAT_TYPES = {
    "ova": ("anime", "ova"), "ова": ("anime", "ova"), "oad": ("anime", "ova"),
    "ona": ("anime", "ona"), "оna": ("anime", "ona"), "онa": ("anime", "ona"),
    "спешл": ("anime", "special"), "special": ("anime", "special"),
    "music": ("anime", "music"), "клип": ("anime", "music"),
}

_ANIME_TYPES = {"anime", "аниме", "anime-serial", "аниме-сериал"}
_SERIES_TYPES = {
    "tv", "тв", "serial", "сериал", "tv-series", "anime-serial",
    "animated-series", "foreign-serial", "russian-serial", "cartoon-serial",
    "мультсериал", "documentary-serial", "дорама", "dorama", "web", "web-series",
}
_CARTOON_MOVIE = {"мультфильм", "cartoon", "soviet-cartoon", "анимационный фильм"}
_MOVIE_TYPES = {
    "movie", "film", "фильм", "russian-movie", "foreign-movie",
    "multi-part-film", "short", "короткометражка",
}

_WORD_RE = re.compile(r"[^\wа-яА-ЯёЁ]+", re.UNICODE)


def normalize_title(name: str | None) -> str:
    """Нормализация названия для ключей/поиска — как в старом каталоге:
    нижний регистр, без пробелов/дефисов/пунктуации («Менталист» → «менталист»)."""
    if not name:
        return ""
    return _WORD_RE.sub("", name.lower())


def coarse_type(type_str: str | None, genres: list[str] | None = None) -> tuple[str | None, str | None]:
    """(kind, format) из старого поля type + списка жанров.

    Возвращает (None, None), если тип не распознан — импортёр помечает такие
    записи visibility='pending_review', а не гадает.
    """
    t = (type_str or "").strip().lower()
    genres = genres or []
    genres_lower = {str(g).strip().lower() for g in genres if g}

    if t in _FORMAT_TYPES:
        return _FORMAT_TYPES[t]

    is_anime_by_genre = "аниме" in genres_lower or "anime" in genres_lower
    if t in _ANIME_TYPES or is_anime_by_genre:
        # форма выпуска: сериальная запись → tv, фильм → movie
        if t in _SERIES_TYPES or t == "anime-serial":
            return "anime", "tv"
        if t in _MOVIE_TYPES or t in _CARTOON_MOVIE:
            return "anime", "movie"
        return "anime", "tv"

    if t in _SERIES_TYPES:
        kind = "cartoon" if t in {"cartoon-serial", "мультсериал", "animated-series"} else "serial"
        return kind, "tv"

    if t in _CARTOON_MOVIE:
        return "cartoon", "movie"

    if t in _MOVIE_TYPES:
        return "film", "movie"

    return None, None


def years_compatible(a: int | None, b: int | None, tol: int = 1) -> bool:
    """Разные источники по-разному ставят год премьеры — допуск ±1 год."""
    if a is None or b is None:
        return True  # года нет — не повод отказываться от склейки
    return abs(a - b) <= tol


def shikimori_kind(kind: str | None) -> tuple[str, str]:
    """kind Shikimori (tv, tv_13, movie, ova, ona, special, music) → (kind, format)."""
    k = (kind or "tv").strip().lower()
    if k.startswith("tv"):
        return "anime", "tv"
    if k == "movie":
        return "anime", "movie"
    if k in ("ova", "oad"):
        return "anime", "ova"
    if k == "ona":
        return "anime", "ona"
    if k == "special":
        return "anime", "special"
    if k == "music":
        return "anime", "music"
    return "anime", "tv"


def kodik_type(type_str: str | None, genres: list[str] | None = None) -> tuple[str | None, str | None]:
    """Типы Kodik (anime, anime-serial, foreign-movie, ...) → (kind, format)."""
    t = (type_str or "").strip().lower()
    if t == "anime":
        return "anime", "movie"      # у Kodik «anime» — аниме-фильм / одна серия
    if t == "anime-serial":
        return "anime", "tv"
    return coarse_type(t, genres)


def best_description(a: str | None, b: str | None) -> str | None:
    """Описание: остаётся более длинное (правило старого _merge_records)."""
    a = (a or "").strip()
    b = (b or "").strip()
    return a if len(a) >= len(b) else b


def union_lists(a: list | None, b: list | None) -> list:
    """Объединение списков (жанры, страны, альтернативные названия) без дублей,
    порядок: сначала существующие."""
    result = list(a or [])
    for item in b or []:
        if item not in result:
            result.append(item)
    return result
