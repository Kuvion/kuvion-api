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


# ---------- поиск: блоб и релевантность (порт catalog_store.py старой версии) ----------

def build_search_blob(*names: str | None, alt: list | None = None) -> str:
    """Поисковый блоб: все нормализованные названия через пробел.

    Считается в Python и хранится в колонке search_blob — поиск не зависит
    от локали БД (portable PostgreSQL с --locale=C не умеет lower() для
    кириллицы, поэтому SQL lower()/LIKE по name_ru ломал русский поиск).
    """
    parts = [normalize_title(n) for n in names if n]
    parts += [normalize_title(str(a)) for a in (alt or []) if a]
    return " ".join(p for p in parts if p)


def _partial_ratio(q: str, n: str) -> float:
    """Похожесть запроса на наилучший фрагмент строки n той же длины
    (как partial_ratio из rapidfuzz): нужно, когда запрос с опечаткой —
    начало длинного названия. Порт из старого catalog_store.py."""
    from difflib import SequenceMatcher

    short, long_ = (q, n) if len(q) <= len(n) else (n, q)
    if not short:
        return 0.0
    best = 0.0
    matcher = SequenceMatcher(None, short, long_)
    for block in matcher.get_matching_blocks():
        if block.size == 0:
            continue
        start = max(0, block.b - block.a)
        window = long_[start:start + len(short)]
        if not window:
            continue
        best = max(best, SequenceMatcher(None, short, window).ratio())
        if best >= 0.999:
            break
    return best


def score_name(q: str, n: str) -> int:
    """Релевантность одного нормализованного названия относительно
    нормализованного запроса: 100/94/88/78 — точное/префикс/подстрока/
    обратная подстрока, иначе допуск на опечатки через коэффициент
    схожести с адаптивным порогом (чем короче запрос, тем строже).
    Порт _name_score из старого catalog_store.py."""
    if not n or not q:
        return 0
    if n == q:
        return 100
    if n.startswith(q):
        return 94
    if q in n:
        return 88
    if n in q and len(n) >= max(3, len(q) * 0.6):
        return 78
    qlen = len(q)
    threshold = 0.82 if qlen <= 4 else 0.72 if qlen <= 8 else 0.62
    from difflib import SequenceMatcher

    ratio = SequenceMatcher(None, q, n).ratio()
    if ratio < threshold and len(n) > qlen * 1.3:
        ratio = max(ratio, _partial_ratio(q, n) - 0.06)
    if ratio >= threshold:
        return int(ratio * 80)
    return 0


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
