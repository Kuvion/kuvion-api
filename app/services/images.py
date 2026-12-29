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
import re
TMDB_HOST = "image.tmdb.org"
KP_POSTER_URL = "https://kinopoiskapiunofficial.tech/images/posters/kp/{}.jpg"

# «широкая» картинка для hero (слот ~2.9:1): кадры/обои Кинопоиска
# 1.43–1.78 проходят, квадрат (1.0) и постер (0.67) — нет
WIDE_MIN_RATIO = 1.35

# хвост-размер ссылки CDN Кинопоиска: /orig, /1344x756, /300x
_SIZE_TAIL_RE = re.compile(r"/(orig|\d+x\d+|\d+x)(?:[/?#]|$)")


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


# ---------- CDN Кинопоиска: размеры прямо в ссылке ----------

def kp_tail_ratio(url) -> float | None:
    """Соотношение сторон из хвоста ссылки, если он с явными размерами.

    CDN Кинопоиска (avatars.mds.yandex.net и сервисные *.svc.cdn…) отдаёт
    картинку в том размере, что в хвосте: …/1344x756 — соотношение 1.78,
    …/300x — известна только ширина, …/orig — полная картинка без
    подсказки. Для «orig» и «300x» вернуть None — размер неизвестен,
    нужен замер по лёгкому превью (kp_cdn_variant + probe).
    """
    m = _SIZE_TAIL_RE.search(str(url or ""))
    if not m:
        return None
    tail = m.group(1)
    if tail == "orig" or tail.endswith("x"):
        return None
    try:
        w, h = (int(x) for x in tail.split("x"))
    except ValueError:
        return None
    return (w / h) if w and h else None


def kp_cdn_variant(url, size: str = "300x300") -> str | None:
    """Та же картинка другим размером (хвост ссылки заменяем).

    CDN понимает пресеты 200x200/300x300/800x800/1000x1000 и сохраняет
    пропорции: у кадра 16:9 «300x300» придёт как 300x169 — по превью
    дёшево замеряем соотношение сторон (см. hero_wide). None — ссылка
    не с CDN Кинопоиска / без хвоста-размера.
    """
    u = str(url or "").strip()
    m = _SIZE_TAIL_RE.search(u)
    if not m:
        return None
    return u[: m.start()] + "/" + size + u[m.end():]


def kp_image_key(url) -> str:
    """Ключ картинки без хоста и хвоста-размера.

    Одна и та же картинка отдаётся с разных хостов CDN (avatars.mds… и
    сервисные *.svc.cdn…) и в разных размерах — ключ убирает и то и
    другое (как still_image_key в kinopoisk_extras), чтобы кэш замеров
    (hero_wide) попадал в цель и для get-kinopoisk-image, и для get-ott.
    """
    u = str(url or "").strip().split("?")[0].rstrip("/")
    m = _SIZE_TAIL_RE.search(u)
    if m and m.end() == len(u):
        u = u[: m.start()]
    i = u.find("/get-")
    return u[i:] if i > 0 else u
