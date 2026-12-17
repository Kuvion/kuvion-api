"""Полноценный поиск по Kinopoisk Unofficial API + запись тайтлов в БД.

Перенос схемы старой версии (main.py: search_kp_cached + catalog_upsert,
kinopoisk_provider.py: search/_normalize_api1):

  • поиск по ключевому слову /api/v2.1/films/search-by-keyword — с кэшем
    (cache_entries): выдача 12 ч, «пусто» 20 мин, чтобы не жечь квоту
    (500 запросов/сут на ключ) на каждый ввод в строке поиска;
  • новые тайтлы ЗАПИСЫВАЮТСЯ в БД (upsert по kinopoisk id) — появляются
    страница тайтла, плееры (Kinobox/Kodik резолвятся по kp-id), mylist;
  • существующие записи дозаполняются консервативно (merge_fields): пустые
    поля — заполняются, описания — длиннейшим, рейтинги — свежие,
    жанры/страны/внешние ID — объединяются;
  • полные карточки (/api/v2.2/films/{id}) добираются В ФОНЕ: первый поиск
    остаётся быстрым, страница тайтла богатеет со второго захода
    (обложка-«wide», endYear для ongoing, точная длительность).

Ключи — site_keys из api_keys.json (старый формат) / keys.json /
KINOPOISK_TOKEN; при их исчерпании — аварийный фолбэк на builder_keys.
Без ключей и при любой ошибке внешнего API поиск молча работает по БД —
как раньше, «падение надстройки не роняет сайт».
"""
import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.models.catalog import Country, ExternalId, Genre, Title, TitleCountry, TitleGenre
from app.services.cache import cache_get, cache_set
from app.services.images import drop_tmdb_urls, is_tmdb_url
from app.services.normalize import best_description, normalize_title

log = logging.getLogger("kuvion")

SEARCH_KEY_PREFIX = "kp_search:"      # кэш сырой выдачи поиска по слову
EMPTY_KEY_PREFIX = "kp_search_empty:" # кэш «ничего не найдено»
FILM_KEY_PREFIX = "kp_film:"          # кэш полной карточки по kp id

MAX_SEARCH_ITEMS = 20      # сколько карточек берём из выдачи Кинопоиска
ENRICH_PER_SEARCH = 10     # макс. фоновых дозаправок карточек за один поиск

_provider = None             # KinopoiskProvider-синглтон (None — не создан)
_provider_failed = False    # ключей нет/сломаны — не пробуем каждый запрос
_enriching: set[int] = set()  # kp-id, уже в фоновой дозаправке — не плодим задачи
_tasks: set[asyncio.Task] = set()


def get_provider():
    """Провайдер-синглтон; None, если ключей нет (поиск остаётся по БД)."""
    global _provider, _provider_failed
    if _provider is None and not _provider_failed:
        from app.providers.kinopoisk import KinopoiskProvider
        try:
            _provider = KinopoiskProvider()
        except Exception as ex:  # noqa: BLE001 — ApiError no_token и прочее
            log.info("[kp-search] внешний поиск недоступен: %s", ex)
            _provider_failed = True
    return _provider


async def close_provider() -> None:
    """Закрыть HTTP-клиент провайдера (вызывается при остановке приложения)."""
    global _provider, _provider_failed
    if _provider is not None:
        try:
            await _provider.close()
        except Exception:  # noqa: BLE001
            pass
    _provider = None
    _provider_failed = False


def kp_id_from_query(q: str) -> str | None:
    """Голый kp-id или ссылка Кинопоиска («301», «kinopoisk.ru/film/301/»)."""
    q = (q or "").strip()
    if not q:
        return None
    digits = "".join(ch for ch in q if ch.isdigit())
    if q.isdigit():
        return digits or None
    lower = q.lower()
    if "kinopoisk" in lower or "/film/" in lower or "/series/" in lower:
        return digits or None
    return None


async def _film_by_id_cached(db: AsyncSession, provider, kp_id: str) -> dict | None:
    """Полная карточка по kp id (v2.2), с кэшем — как resolve старой версии."""
    cfg = get_settings()
    key = FILM_KEY_PREFIX + str(kp_id)
    cached = await cache_get(db, key, cfg.kp_search_cache_ttl_min * 60)
    if cached is not None:
        film = cached.get("film")
        return film if isinstance(film, dict) else None
    try:
        raw = await asyncio.wait_for(provider.film(kp_id), timeout=cfg.search_external_timeout)
    except Exception as ex:  # noqa: BLE001
        log.warning("[kp-search] карточка kp:%s не получена: %s", kp_id, ex)
        return None
    card = provider.normalize_film(raw or {})
    if card.get("kinopoisk_id") and (card.get("name_ru") or card.get("name_orig")):
        await cache_set(db, key, {"film": card})
        return card
    await cache_set(db, key, {"film": None})
    return None


async def kinopoisk_search_items(q: str, db: AsyncSession) -> list[dict]:
    """Нормализованные карточки Кинопоиска по запросу пользователя.

    Ссылка/gолый ID → карточка по ID (поиск по ключевому слову числом ничего
    не находит). Пусто при: нет ключей, таймауте, ошибке API, коротком
    запросе — внешний поиск никогда не роняет локальный.
    """
    cfg = get_settings()
    q = (q or "").strip()
    if not cfg.search_external or len(q) < max(1, cfg.search_external_min_len):
        return []
    provider = get_provider()
    if provider is None:
        return []

    kp_id = kp_id_from_query(q)
    if kp_id:
        card = await _film_by_id_cached(db, provider, kp_id)
        return [card] if card else []

    nq = normalize_title(q)
    if not nq:
        return []

    key = SEARCH_KEY_PREFIX + nq
    cached = await cache_get(db, key, cfg.kp_search_cache_ttl_min * 60)
    if cached is not None:
        return list(cached.get("items") or [])

    # пустые ответы тоже кэшируем — но короче (мусорные запросы не долбят API)
    empty_key = EMPTY_KEY_PREFIX + nq
    if await cache_get(db, empty_key, cfg.kp_search_empty_ttl_min * 60) is not None:
        return []

    try:
        raw = await asyncio.wait_for(
            provider.search_films(q), timeout=cfg.search_external_timeout
        )
    except Exception as ex:  # noqa: BLE001 — сеть/лимиты/нет ключей
        log.warning("[kp-search] поиск %r не удался: %s", q, ex)
        return []

    items: list[dict] = []
    for it in raw or []:
        card = provider.normalize_film(it)
        if card.get("kinopoisk_id") and (card.get("name_ru") or card.get("name_orig")):
            items.append(card)
    items = items[:MAX_SEARCH_ITEMS]
    if items:
        await cache_set(db, key, {"items": items})
    else:
        await cache_set(db, empty_key, {"q": nq})
    return items


# ---------- upsert в БД ----------

def _fill_existing(title: Title, card: dict) -> None:
    """Дозаполнить существующий тайтл (консервативное слияние, как
    merge_fields): названия/год — только если пусто, описания —
    длиннейшее, рейтинги — свежие.

    Картинки — Кинопоиск первичен (решение владельца): постер КП
    перезаписывает TMDB-заглушку (image.tmdb.org части посетителей не
    грузится), а широкий кадр КП идёт первым, TMDB-фоны убираются."""
    if not title.name_orig and card.get("name_orig"):
        title.name_orig = card["name_orig"]
    if not title.year and card.get("year"):
        title.year = card["year"]
    if not title.end_year and card.get("end_year"):
        title.end_year = card["end_year"]
    if card.get("poster") and (
        not title.poster_url or is_tmdb_url(title.poster_url)
    ):
        title.poster_url = card["poster"]
    if not title.age_rating and card.get("age_rating"):
        title.age_rating = card["age_rating"]
    if not title.duration_min and card.get("duration_min"):
        title.duration_min = card["duration_min"]
    title.description = best_description(title.description, card.get("description"))

    # широкий кадр: обложка КП первой, TMDB-фоны не остаются
    wide = drop_tmdb_urls(title.wide_urls)
    if card.get("cover") and card["cover"] not in wide:
        wide = [card["cover"], *wide][:6]
    if wide != (title.wide_urls or []):
        title.wide_urls = wide

    # рейтинги: свежий источник перезаписывает (kp — первичный, как в старом)
    extra = dict(title.extra or {})
    ratings = dict(extra.get("ratings") or {})
    if card.get("rating_kp") is not None:
        ratings["kp"] = card["rating_kp"]
        ratings["kp_votes"] = card.get("rating_kp_votes") or ratings.get("kp_votes") or 0
    if card.get("rating_imdb") is not None:
        ratings["imdb"] = card["rating_imdb"]
        ratings["imdb_votes"] = card.get("rating_imdb_votes") or ratings.get("imdb_votes") or 0
    if ratings:
        extra["ratings"] = ratings
    extra.setdefault("kp_search", True)
    title.extra = extra

    if card.get("rating_kp"):
        title.rating = card["rating_kp"]
    elif title.rating is None and card.get("rating_imdb"):
        title.rating = card["rating_imdb"]


def _add_ext_id(db: AsyncSession, title_id: int, known: set, source: str, value) -> None:
    """Добавить внешний ID, если его ещё нет. known — множество
    (source, value) тайтла: для загруженных запросом берём из title.external
    (selectin), для только что созданных — и так пусто (не трогаем коллекцию:
    ленивая загрузка в async-сессии невозможна)."""
    value = str(value or "").strip()
    if not value:
        return
    if (source, value) in known:
        return
    db.add(ExternalId(title_id=title_id, source=source, value=value))
    known.add((source, value))


async def upsert_search_titles(
    db: AsyncSession, items: list[dict]
) -> tuple[list[Title], int, list[dict]]:
    """Записать нормализованные карточки Кинопоиска в БД.

    Новые → создаются (slug kp:<id>, внешний kinopoisk ID, жанры, страны,
    рейтинги); существующие → дозаполняются. Возвращает (тайтлы в порядке
    выдачи Кинопоиска, сколько создано, карточки новых — для фоновой
    дозаправки полными данными).
    """

    cards: list[dict] = []
    seen_kp: set[str] = set()
    for it in items or []:
        kp = str(it.get("kinopoisk_id") or "")
        if not kp or kp in seen_kp:
            continue
        if not (it.get("name_ru") or it.get("name_orig")):
            continue
        seen_kp.add(kp)
        cards.append(it)
    if not cards:
        return [], 0, []

    kp_strs = [str(c["kinopoisk_id"]) for c in cards]

    # существующие тайтлы: по внешнему kinopoisk ID…
    rows = (await db.execute(
        select(Title, ExternalId.value)
        .join(ExternalId, ExternalId.title_id == Title.id)
        .where(ExternalId.source == "kinopoisk", ExternalId.value.in_(kp_strs))
        .options(selectinload(Title.external), selectinload(Title.genres),
                 selectinload(Title.countries))
    )).all()
    existing: dict[str, Title] = {value: title for title, value in rows}

    # …и по slug kp:<id> (перенесённые записи могли остаться без external)
    missing = [k for k in kp_strs if k not in existing]
    if missing:
        slug_rows = (await db.execute(
            select(Title, Title.slug)
            .where(Title.slug.in_([f"kp:{k}" for k in missing]))
            .options(selectinload(Title.external), selectinload(Title.genres),
                     selectinload(Title.countries))
        )).all()
        for title, slug in slug_rows:
            existing[str(slug).split(":", 1)[-1]] = title

    # кэши жанров/стран на вызов — как GenreCache/CountryCache импортёра
    genre_cache: dict[str, Genre] = {}
    country_cache: dict[str, Country] = {}

    async def _genre(name: str) -> Genre | None:
        name = (name or "").strip()
        if not name:
            return None
        key = normalize_title(name)[:60] or name.lower()
        if key not in genre_cache:
            g = await db.scalar(select(Genre).where(Genre.slug == key))
            if g is None:
                g = Genre(slug=key, name_ru=name, kind="title")
                db.add(g)
                await db.flush()
            genre_cache[key] = g
        return genre_cache[key]

    async def _country(name: str) -> Country | None:
        name = (name or "").strip()
        if not name:
            return None
        key = name.lower()
        if key not in country_cache:
            # lower() в SQLite/C-локали не опускает кириллицу — поэтому
            # точное совпадение тоже проверяем (см. catalog_store старой версии)
            c = await db.scalar(select(Country).where(or_(
                Country.name_ru == name,
                func.lower(Country.name_ru) == key,
            )))
            if c is None:
                c = Country(name_ru=name)
                db.add(c)
                await db.flush()
            country_cache[key] = c
        return country_cache[key]

    titles: list[Title] = []
    new_cards: list[dict] = []
    new_ids: list[int] = []
    created = 0

    now = datetime.now(timezone.utc)
    for card in cards:
        kp_str = str(card["kinopoisk_id"])
        title = existing.get(kp_str)

        if title is None:
            name_ru = card.get("name_ru") or card.get("name_orig") or "Без названия"
            alt = [n for n in (card.get("name_en"), card.get("name_orig"))
                   if n and n != name_ru][:10]
            rating_kp = card.get("rating_kp")
            rating_imdb = card.get("rating_imdb")
            title = Title(
                slug=f"kp:{kp_str}",
                kind=card.get("kind") or "film",
                name_ru=name_ru,
                name_orig=card.get("name_orig"),
                alt_names=alt,
                description=card.get("description"),
                year=card.get("year"),
                end_year=card.get("end_year"),
                release_status="done",  # уточняет фоновой добор (endYear)
                age_rating=card.get("age_rating"),
                duration_min=card.get("duration_min"),
                rating=rating_kp or rating_imdb,
                poster_url=card.get("poster"),
                wide_urls=([card["cover"]] if card.get("cover") else []),
                popularity=0,
                vote_count=int(card.get("rating_kp_votes") or 0),
                created_at=now,
                extra={
                    "kp_search": True,
                    "format": "tv" if card.get("is_serial") else "movie",
                    "ratings": {
                        "kp": rating_kp, "kp_votes": card.get("rating_kp_votes") or 0,
                        "imdb": rating_imdb, "imdb_votes": card.get("rating_imdb_votes") or 0,
                    },
                },
            )
            db.add(title)
            await db.flush()
            db.add(ExternalId(title_id=title.id, source="kinopoisk", value=kp_str))
            existing[kp_str] = title
            created += 1
            new_cards.append(card)
            new_ids.append(title.id)
            # у только что созданного внешних ID ещё нет — коллекцию не читаем
            known_ext = {("kinopoisk", kp_str)}
            # связи пишем прямыми строками: коллекции нового объекта ещё не
            # загружены, а ленивый IO в async-сессии невозможен
            have_g: set[int] = set()
            have_c: set[int] = set()
            link_direct = True
        else:
            _fill_existing(title, card)
            # созданные поиском, но не дозаправленные — ретрай фонового добора
            if (title.extra or {}).get("kp_search") and not (title.extra or {}).get("kp_enriched"):
                new_cards.append(card)
            known_ext = {(e.source, e.value) for e in title.external}  # selectin-загружена
            _add_ext_id(db, title.id, known_ext, "kinopoisk", kp_str)
            have_g = {g.id for g in title.genres}   # коллекция загружена запросом
            have_c = {c.id for c in title.countries}
            link_direct = False

        if card.get("imdb_id"):
            _add_ext_id(db, title.id, known_ext, "imdb", card["imdb_id"])

        # жанры/страны: новым — прямые строки связей, существующим —
        # через relationship (коллекция уже загружена, без IO)
        for name in (card.get("genres") or [])[:8]:
            g = await _genre(name)
            if g is not None and g.id not in have_g:
                if link_direct:
                    db.add(TitleGenre(title_id=title.id, genre_id=g.id))
                else:
                    title.genres.append(g)
                have_g.add(g.id)
        for name in (card.get("countries") or [])[:5]:
            c = await _country(name)
            if c is not None and c.id not in have_c:
                if link_direct:
                    db.add(TitleCountry(title_id=title.id, country_id=c.id))
                else:
                    title.countries.append(c)
                have_c.add(c.id)

        titles.append(title)

    await db.commit()

    # карточки новых тайтлов перечитываем с загруженными коллекциями:
    # title_card читает genres/countries, а у только что созданных объектов
    # ленивый IO в async-сессии невозможен
    if new_ids:
        fresh = (await db.execute(
            select(Title).where(Title.id.in_(new_ids)).options(
                selectinload(Title.external), selectinload(Title.genres),
                selectinload(Title.countries),
            )
        )).scalars().all()
        by_id = {t.id: t for t in fresh}
        titles = [by_id.get(t.id, t) for t in titles]

    return titles, created, new_cards


# ---------- тайтл по kp-id по требованию (фильмография актёров) ----------

async def ensure_title_by_kp(db: AsyncSession, key: str) -> Title | None:
    """Тайтл по kp-ключу («kp:301» или голый ID), при отсутствии в БД —
    создаётся из полной карточки Кинопоиска.

    Открывает страницу тайтла с любой ссылки из фильмографии актёра:
    /title/?id=kp:301 → space_title → resolve_title (нет в БД) → сюда.
    Карточка v2.2 films/{id} кэшируется (kp_film:301), тайтл пишется в
    каталог (upsert, как результаты поиска) — страница получает постер,
    описание, плееры по kp-id. Второй заход — уже обычный тайтл каталога.
    """
    from app.services.identity import parse_slug

    k = (key or "").strip()
    parsed = parse_slug(k)
    kp = ""
    if parsed["source"] == "kinopoisk":
        kp = str(parsed["value"] or "").strip()
    elif k.isdigit():
        kp = k
    if not kp.isdigit():
        return None

    provider = get_provider()
    if provider is None:
        return None
    card = await _film_by_id_cached(db, provider, kp)
    if not card:
        return None
    try:
        titles, _created, _new = await upsert_search_titles(db, [card])
    except Exception as ex:  # noqa: BLE001 — запись не удалась: страница честно 404
        log.warning("[kp-search] тайтл kp:%s не записан в БД: %s", kp, ex)
        return None
    if not titles:
        return None
    title = titles[0]
    # полная карточка уже в руках: сериал без end_year — выходит
    # (upsert создаёт с release_status="done" под фоновый добор, которого
    # здесь не будет — статус уточняем сразу)
    if card.get("is_serial") and not card.get("end_year") and title.release_status == "done":
        try:
            title.release_status = "ongoing"
            await db.commit()
        except Exception:  # noqa: BLE001
            await db.rollback()
    log.info("[kp-search] тайтл kp:%s «%s» открыт по требованию (из ссылки)",
             kp, title.name_ru)
    return title


# ---------- фоновая дозаправка полными карточками ----------

def schedule_enrich(cards: list[dict]) -> None:
    """Спустить в фон добор полных карточек (/v2.2/films/{id}) для новых
    тайтлов: обложка-«wide», точный endYear (ongoing), полные описания.
    Дедуп по kp-id: карточка в дозаправке не ставится дважды."""
    cfg = get_settings()
    if not cfg.kp_enrich_titles or not cards:
        return
    provider = get_provider()
    if provider is None:
        return
    todo: list[dict] = []
    for card in cards:
        kp = card.get("kinopoisk_id")
        if kp is None or kp in _enriching:
            continue
        _enriching.add(int(kp))
        todo.append(card)
        if len(todo) >= ENRICH_PER_SEARCH:
            break
    if not todo:
        return
    task = asyncio.create_task(_enrich_task(todo))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _enrich_task(cards: list[dict]) -> None:
    try:
        provider = get_provider()
        if provider is None:
            return
        from app.core.db import get_sessionmaker

        sm = get_sessionmaker()
        async with sm() as db:
            for card in cards:
                try:
                    await _enrich_one(db, provider, card)
                except Exception as ex:  # noqa: BLE001 — одна карточка не рушит остальные
                    log.info("[kp-search] дозаправка kp:%s не удалась: %s",
                             card.get("kinopoisk_id"), ex)
    finally:
        for card in cards:
            try:
                _enriching.discard(int(card.get("kinopoisk_id") or 0))
            except (TypeError, ValueError):
                pass


async def _enrich_one(db: AsyncSession, provider, card: dict) -> None:
    """Полная карточка Кинопоиска → дозаполнить тайтл в БД (своя сессия)."""
    cfg = get_settings()
    kp = card.get("kinopoisk_id")
    full = await _film_by_id_cached(db, provider, str(kp))
    if not full:
        return

    title = (await db.execute(
        select(Title).where(Title.id.in_(
            select(ExternalId.title_id)
            .where(ExternalId.source == "kinopoisk", ExternalId.value == str(kp))
        )).options(
            selectinload(Title.external), selectinload(Title.genres),
            selectinload(Title.countries),
        )
    )).scalar_one_or_none()
    if title is None:
        return

    _fill_existing(title, full)

    # сериал без end_year → выходит (как в старом каталоге по endYear)
    if full.get("is_serial") and not full.get("end_year"):
        title.release_status = "ongoing"
    elif full.get("is_serial") and full.get("end_year"):
        title.release_status = "done"
        title.end_year = title.end_year or full["end_year"]

    if full.get("slogan") or full.get("short_description"):
        extra = dict(title.extra or {})
        if not extra.get("slogan") and full.get("slogan"):
            extra["slogan"] = full["slogan"]
        if not extra.get("short_description") and full.get("short_description"):
            extra["short_description"] = full["short_description"]
        title.extra = extra

    extra = dict(title.extra or {})
    extra["kp_enriched"] = True
    title.extra = extra

    # жанры/страны полной карточки добираем так же, как в upsert
    have_g = {g.id for g in title.genres}
    for name in (full.get("genres") or [])[:8]:
        g = await _get_or_create_genre(db, name)
        if g is not None and g.id not in have_g:
            title.genres.append(g)
            have_g.add(g.id)
    have_c = {c.id for c in title.countries}
    for name in (full.get("countries") or [])[:5]:
        c = await _get_or_create_country(db, name)
        if c is not None and c.id not in have_c:
            title.countries.append(c)
            have_c.add(c.id)

    if full.get("imdb_id"):
        known_ext = {(e.source, e.value) for e in title.external}  # selectin-загружена
        _add_ext_id(db, title.id, known_ext, "imdb", full["imdb_id"])

    await db.commit()
    log.info("[kp-search] тайтл kp:%s дозаправлен полной карточкой", kp)


async def _get_or_create_genre(db: AsyncSession, name: str) -> Genre | None:
    name = (name or "").strip()
    if not name:
        return None
    key = normalize_title(name)[:60] or name.lower()
    g = await db.scalar(select(Genre).where(Genre.slug == key))
    if g is None:
        g = Genre(slug=key, name_ru=name, kind="title")
        db.add(g)
        await db.flush()
    return g


async def _get_or_create_country(db: AsyncSession, name: str) -> Country | None:
    name = (name or "").strip()
    if not name:
        return None
    key = name.lower()
    c = await db.scalar(select(Country).where(or_(
        Country.name_ru == name,
        func.lower(Country.name_ru) == key,
    )))
    if c is None:
        c = Country(name_ru=name)
        db.add(c)
        await db.flush()
    return c
