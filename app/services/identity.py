"""Ключи тайтлов: построение, разбор, резолв (перенос логики старого сайта).

Публичный ключ тайтла (titles.slug) — наследие старого canonical_id:
    kp:77044  >  imdb:tt0816692  >  tmdb:5920  >  kodik:4368256  >
    anilibria:8452  >  title:<normalize_title(название)>:<год>
Приоритет — как в старом catalog_store: Кинопоиск главный. Старые ссылки
(/t/kp:258621), избранное и история продолжают работать без переездов.

Внутренний числовой titles.id — основной идентификатор API; slug — стабильный
алиас для внешних ссылок и редиректов.
"""
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog import ExternalId, Title
from app.services.normalize import normalize_title

# Порядок построения канонического ключа (старый приоритет источников)
SOURCE_PRIORITY = ("kp", "imdb", "tmdb", "kodik", "anilibria", "title")

# Синонимы источников → канонические имена ExternalId.source
SOURCE_ALIASES = {
    "kp": "kinopoisk", "kinopoisk": "kinopoisk", "kinopoiskid": "kinopoisk",
    "imdb": "imdb",
    "tmdb": "tmdb", "tmdbmovie": "tmdb", "tmdbtv": "tmdb",
    "shikimori": "shikimori", "shiki": "shikimori", "mal": "mal",
    "anilibria": "anilibria",
    "kodik": "kodik",
    "worldart": "worldart", "anidb": "anidb", "mdl": "mdl",
    "alloha": "alloha", "collaps": "collaps", "videoseed": "videoseed",
}

_EXT_SOURCE_ORDER = ("kinopoisk", "imdb", "tmdb", "kodik", "anilibria")


def canonical_source(name: str) -> str | None:
    return SOURCE_ALIASES.get((name or "").strip().lower())


def build_slug(*, kinopoisk: str | None = None, imdb: str | None = None,
               tmdb: str | None = None, kodik: str | None = None,
               anilibria: str | None = None, title: str | None = None,
               year: int | str | None = None) -> str:
    """Канонический ключ по старому приоритету. Если внешних ID нет —
    `title:<нормализованное название>:<год>` (год может быть 'null')."""
    if kinopoisk:
        return f"kp:{kinopoisk}"
    if imdb:
        return f"imdb:{imdb}"
    if tmdb:
        return f"tmdb:{tmdb}"
    if kodik:
        return f"kodik:{kodik}"
    if anilibria:
        return f"anilibria:{anilibria}"
    y = "" if year is None else str(year)
    return f"title:{normalize_title(title)}:{y or 'null'}"


_KEY_RE = re.compile(r"^(kp|imdb|tmdb|kodik|anilibria|title):(.*)$", re.IGNORECASE)


def parse_slug(slug: str) -> dict:
    """Разбор ключа: {'source', 'value', 'year'} — source уже канонический."""
    s = (slug or "").strip()
    m = _KEY_RE.match(s)
    if not m:
        return {"source": None, "value": s, "year": None}
    prefix, tail = m.group(1).lower(), m.group(2)
    if prefix == "title":
        parts = tail.rsplit(":", 1)
        year = None
        if len(parts) == 2 and parts[1].isdigit():
            year = int(parts[1])
            tail = parts[0]
        elif len(parts) == 2 and parts[1] == "null":
            tail = parts[0]
        return {"source": "title", "value": tail, "year": year}
    return {"source": canonical_source(prefix) or prefix, "value": tail, "year": None}


async def resolve_title(db: AsyncSession, key: str) -> Title | None:
    """Резолвит тайтл по любому ключу:
    • числовой внутренний id («258621»);
    • старый canonical_id / slug («kp:258621», «title:западня:1950»);
    • внешний ID любого источника («kinopoisk», «shikimori», …);
    • название (частичный match по normalize_title — как поиск).
    """
    key = (key or "").strip()
    if not key:
        return None

    # 1) числовой id
    if key.isdigit():
        t = await db.get(Title, int(key))
        if t:
            return t

    # 2) точный slug (старый canonical_id)
    t = await db.scalar(select(Title).where(Title.slug == key))
    if t:
        return t

    parsed = parse_slug(key)

    # 3) внешний ID
    if parsed["source"] and parsed["source"] != "title":
        row = await db.scalar(
            select(ExternalId).where(
                ExternalId.source == parsed["source"], ExternalId.value == parsed["value"]
            )
        )
        if row:
            return await db.get(Title, row.title_id)
        # голое число без префикса могло быть kp-id старой ссылки /film/258621
        if key.isdigit():
            row = await db.scalar(
                select(ExternalId).where(ExternalId.source == "kinopoisk", ExternalId.value == key)
            )
            if row:
                return await db.get(Title, row.title_id)
        return None

    # 4) title:<название>:<год> — ищем по нормализованному названию
    from app.services.normalize import normalize_title as norm
    value = norm(parsed["value"]) or norm(key)
    if not value:
        return None
    # точный ключ title:… без года
    t = await db.scalar(select(Title).where(Title.slug.like(f"title:{value}:%")))
    if t:
        return t
    # последняя попытка: нормализованное название где-то в slug
    return await db.scalar(
        select(Title).where(Title.slug.contains(value)).order_by(Title.id).limit(1)
    )
