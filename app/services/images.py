"""Картинки каталога — только с Кинопоиска (решение владельца).

Часть посетителей не может загрузить CDN image.tmdb.org (региональные
блокировки) — TMDB-постеры и фоны из каталога показывались им «мёртвыми»
в «Продолжить смотреть», hero «Сейчас в тренде» и рядах главной.
Политика: TMDB — ТОЛЬКО источник кандидатов для рядов главной (какие
тайтлы показывать), картинки оттуда в каталог не пишутся и не отдаются.

Постер по ID Кинопоиска строится напрямую, без расхода квоты API:

    https://kinopoiskapiunofficial.tech/images/posters/kp/{kp_id}.jpg

Это стабильный адрес-редирект самого kinopoiskapiunofficial.tech на
аватарки Кинопоиска — те же URL он отдаёт в posterUrl ответов; для
несуществующего ID отвечает заглушкой-картинкой, а не ошибкой.
"""
TMDB_HOST = "image.tmdb.org"
KP_POSTER_URL = "https://kinopoiskapiunofficial.tech/images/posters/kp/{}.jpg"


def is_tmdb_url(url) -> bool:
    """Картинка ли это с CDN TMDB (хост встречается в URL)."""
    return bool(url) and TMDB_HOST in str(url)


def kp_poster_url(kp_id) -> str | None:
    """Стабильный постер Кинопоиска по его ID (None — ID нет/невалиден)."""
    try:
        kp = int(str(kp_id).strip())
    except (TypeError, ValueError):
        return None
    return KP_POSTER_URL.format(kp) if kp > 0 else None


def drop_tmdb_urls(urls) -> list:
    """Широкие кадры без TMDB-ссылок (порядок сохраняем, дублей не плодим)."""
    out: list = []
    for u in (urls or []):
        if u and not is_tmdb_url(u) and u not in out:
            out.append(u)
    return out
