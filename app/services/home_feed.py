"""Главная страница: TMDB-кандидаты + отбор «есть ли тайтл на Кинопоиске».

Перенос _rebuild_home_cache старой версии (main.py) один-в-один:

  1. РЯДЫ БЕРЁМ У TMDB — у него есть всё для главной: тренды недели
     (/trending/all/week), популярные и топовые фильмы и сериалы,
     новинки последнего месяца (/discover/movie). Берём с запасом
     (home_fetch_limit): после отбора останется ~12.
  2. ФИЛЬТР ПО КИНОПОИСКУ — на главной остаются только тайтлы, у которых
     есть ID Кинопоиска (по нему работают плееры Kinobox/Kodik и запись
     в наш каталог). Порядок экономии квоты КП (500/сут на ключ):
       (а) наш каталог по tmdb_id — БЕСПЛАТНО, ловит тайтлы, которые уже
           открывали/искали/создали поиском;
       (б) kinopoisk_id из /external_ids TMDB — БЕСПЛАТНО (не квота КП);
       (в) наш каталог по imdb_id/kp-id — БЕСПЛАТНО;
       (г) поиск КП по imdb-id — только для остальных, в пределах бюджета
           home_kp_lookups на пересборку; «нет на КП» помним неделю
           (негативный кэш), повторно не спрашиваем.
  3. НАЙДЕННОЕ ПИШЕМ В КАТАЛОГ — у тайтла главной появляется наша страница
     (внутренний id карточки), внешние ID и плееры; TMDB-карточки без
     Кинопоиска на главную не попадают.

Пересборка редкая (home_cache_ttl_min, по умолчанию сутки, stale-while-
revalidate в spaces.space_home), поэтому даже «дорогой» шаг (г) стоит
максимум home_kp_lookups запросов КП в день.
"""
import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.models.catalog import ExternalId, Title
from app.services.cache import cache_get, cache_set

log = logging.getLogger("kuvion")

# ключ списка TMDB → ключ ряда главной (пространство home)
_ROW_KEYS = {
    "trending": "trend", "popular": "popular", "top": "top",
    "new": "new", "series": "series", "topSeries": "topSeries",
    # anime-ряд не берём у TMDB: аниме-каталог у нас из Shikimori/AniLiberty
}

_NEG_PREFIX = "home_kp_neg:"


def _key(item: dict) -> str:
    return f"{item.get('tmdb_id')}|{item.get('media_type')}"


def _type_compat(kind: str, media_type: str) -> bool:
    """Не склеить фильм с сериалом: у TMDB id кино и тв — разные пространства.

    Совместимость как coarse_type старой версии: tv → сериал/аниме,
    movie → фильм/мультфильм; аниме и мультфильмы считаем совместимыми.
    """
    if media_type == "tv":
        return kind in ("serial", "anime", "cartoon")
    return kind in ("film", "cartoon", "anime")


async def _find_by_source(db: AsyncSession, source: str, value: str) -> Title | None:
    row = await db.scalar(
        select(ExternalId).where(ExternalId.source == source, ExternalId.value == value)
    )
    if row is None:
        return None
    return await db.scalar(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.id == row.title_id)
    )


async def _link_ext(db: AsyncSession, title: Title, source: str, value: str | None) -> None:
    """Добавить внешний ID карточке, если его нет (найденные мостом
    соответствия пишем в каталог — завтра шаг (а) найдёт их бесплатно)."""
    value = str(value or "").strip()
    if not value:
        return
    row = await db.scalar(
        select(ExternalId).where(
            ExternalId.title_id == title.id,
            ExternalId.source == source,
            ExternalId.value == value,
        )
    )
    if row is None:
        db.add(ExternalId(title_id=title.id, source=source, value=value))


async def _kp_lookup_by_imdb(db: AsyncSession, kp_provider, imdb_id: str) -> str | None:
    """kinopoisk_id по imdb_id: наш каталог → поиск КП → негативный кэш.

    Как _kp_lookup_by_imdb старой версии: в выдаче search-by-keyword ищем
    карточку с тем же imdbId; «нет на КП» запоминаем на неделю."""
    cfg = get_settings()
    neg_key = _NEG_PREFIX + imdb_id
    if await cache_get(db, neg_key, cfg.home_kp_neg_ttl_days * 86400) is not None:
        return None
    t = await _find_by_source(db, "imdb", imdb_id)
    if t is not None:
        row = await db.scalar(select(ExternalId).where(
            ExternalId.title_id == t.id, ExternalId.source == "kinopoisk"))
        if row is not None and (row.value or "").strip():
            return row.value.strip()
    try:
        raw = await asyncio.wait_for(
            kp_provider.search_films(imdb_id), timeout=cfg.search_external_timeout
        )
    except Exception as ex:  # noqa: BLE001 — сеть/квота: тайтл просто не попал в ряд
        log.info("[home-tmdb] поиск КП по %s не удался: %s", imdb_id, ex)
        return None
    for it in raw or []:
        card = kp_provider.normalize_film(it) if hasattr(kp_provider, "normalize_film") else None
        if not isinstance(card, dict):
            continue
        kp = str(card.get("kinopoisk_id") or "").strip()
        if kp.isdigit() and str(card.get("imdb_id") or "").lower() == imdb_id.lower():
            return kp
    await cache_set(db, neg_key, {"imdb": imdb_id})
    return None


async def build_tmdb_rows(db: AsyncSession) -> dict[str, list[Title]] | None:
    """Ряды главной из TMDB с отбором по Кинопоиску (см. модуль).

    None — TMDB выключен/недоступен: вызывающий откатывается на ряды из
    каталога (spaces._home_rows). Аниме-ряд не строим — его всегда берёт
    из каталога _home_build (аниме-каталог из Shikimori, не из TMDB).
    """
    cfg = get_settings()
    if not cfg.home_tmdb_enabled or not cfg.tmdb_token:
        return None

    from app.providers.tmdb import TmdbProvider

    provider = TmdbProvider()
    try:
        try:
            lists = await provider.home_lists(limit=cfg.home_fetch_limit)
        except Exception as ex:  # noqa: BLE001 — TMDB лежит → ряды из каталога
            log.warning("[home-tmdb] списки TMDB не получены: %s", ex)
            return None
        if not any(lists.get(k) for k in _ROW_KEYS):
            return None

        # уникальные карточки с запомненными рядами (карточка бывает в нескольких)
        order: list[dict] = []
        by_key: dict[str, dict] = {}
        for row_key, items in lists.items():
            if row_key not in _ROW_KEYS:
                continue
            for it in items:
                k = _key(it)
                entry = by_key.get(k)
                if entry is None:
                    entry = {**it, "rows": [row_key]}
                    by_key[k] = entry
                    order.append(entry)
                elif row_key not in entry["rows"]:
                    entry["rows"].append(row_key)
        if not order:
            return None

        # ---- (а) каталог по tmdb_id: БЕСПЛАТНО, до любых запросов наружу ----
        tmdb_ids = [it["tmdb_id"] for it in order]
        rows = await db.execute(
            select(Title, ExternalId.value)
            .join(ExternalId, ExternalId.title_id == Title.id)
            .where(ExternalId.source == "tmdb", ExternalId.value.in_(tmdb_ids))
            .options(selectinload(Title.genres), selectinload(Title.countries))
        )
        by_tmdb: dict[str, list[Title]] = {}
        for title, value in rows:
            by_tmdb.setdefault(str(value), []).append(title)
        for entry in order:
            for t in by_tmdb.get(str(entry["tmdb_id"]), []):
                if _type_compat(t.kind, entry["media_type"]):
                    entry["_title"] = t
                    break

        # ---- (б) external_ids TMDB: kinopoisk_id/imdb_id (не квота КП) ----
        sem = asyncio.Semaphore(6)

        async def bridge(entry: dict) -> None:
            if entry.get("_title"):
                return
            try:
                async with sem:
                    entry["_ext"] = await provider.external_ids(
                        entry["tmdb_id"], entry["media_type"])
            except Exception:  # noqa: BLE001 — мост необязателен
                entry["_ext"] = {}

        await asyncio.gather(*(bridge(e) for e in order))

        # ---- (в)+(г) разрешение по Кинопоиску с бюджетом ----
        from app.services.kinopoisk_search import get_provider, schedule_enrich

        kp_provider = get_provider()
        budget = {"left": max(0, cfg.home_kp_lookups)}
        to_enrich: list[dict] = []

        from app.services.tmdb_seed import _GenreCache, upsert_title

        genres_cache = _GenreCache(db)
        stats = {"created": 0, "updated": 0, "ext_ids": 0, "genres": 0, "skipped": 0}

        for entry in order:
            if entry.get("_title"):
                continue
            ext = entry.get("_ext") or {}
            kp = str(ext.get("kinopoisk_id") or "").strip()
            imdb = str(ext.get("imdb_id") or "").strip()
            was_created = False

            # (в) каталог по imdb → карточка с kp-id
            if not kp and imdb:
                t = await _find_by_source(db, "imdb", imdb)
                if t is not None:
                    kp_row = await db.scalar(select(ExternalId).where(
                        ExternalId.title_id == t.id, ExternalId.source == "kinopoisk"))
                    if kp_row is not None and (kp_row.value or "").strip():
                        kp = kp_row.value.strip()

            # (г) поиск КП по imdb-id — только в пределах бюджета
            if not kp and imdb and kp_provider is not None and budget["left"] > 0:
                budget["left"] -= 1
                kp = await _kp_lookup_by_imdb(db, kp_provider, imdb) or ""

            if not kp.isdigit():
                continue  # нет на Кинопоиске → на главную не попадает

            # найденный kp-id: наша карточка…
            t = await _find_by_source(db, "kinopoisk", kp)
            if t is None:
                # …или новая запись каталога из карточки TMDB
                entry["_ext"] = {"kinopoisk_id": kp, "imdb_id": imdb}
                try:
                    t, was_created = await upsert_title(
                        db, entry, genres_cache, stats,
                        mark_new="new" in entry["rows"],
                    )
                except Exception as ex:  # noqa: BLE001 — одна карточка не рушит сборку
                    log.info("[home-tmdb] %s: не записан (%s)",
                             entry.get("name_ru"), ex)
                    stats["skipped"] += 1
                    t = None
            if t is not None:
                await _link_ext(db, t, "tmdb", entry["tmdb_id"])
                if imdb:
                    await _link_ext(db, t, "imdb", imdb)
                await _link_ext(db, t, "kinopoisk", kp)
                entry["_title"] = t
                if was_created and len(to_enrich) < 10:
                    to_enrich.append({"kinopoisk_id": int(kp)})

        await db.commit()

        # созданные upsert'ом карточки не имеют загруженных коллекций
        # genres/countries (ленивый IO в async-сессии невозможен) —
        # перечитываем ВСЕ резолвнутые тайтлы одним запросом
        resolved_ids = [e["_title"].id for e in order if isinstance(e.get("_title"), Title)]
        if resolved_ids:
            fresh = await db.execute(
                select(Title)
                .options(selectinload(Title.genres), selectinload(Title.countries))
                .where(Title.id.in_(resolved_ids))
            )
            by_id = {t.id: t for t in fresh.scalars()}
            for e in order:
                t = e.get("_title")
                if isinstance(t, Title) and t.id in by_id:
                    e["_title"] = by_id[t.id]

        # полные карточки Кинопоиска для новых записей — фоном:
        # RU-описания/рейтинги/обложки подтянутся к следующей пересборке
        if to_enrich:
            schedule_enrich(to_enrich)

        rows_out: dict[str, list[Title]] = {key: [] for key in _ROW_KEYS.values()}
        for entry in order:
            t = entry.get("_title")
            if not isinstance(t, Title):
                continue
            for row_key in entry["rows"]:
                target = _ROW_KEYS[row_key]
                if len(rows_out[target]) < cfg.home_row_limit:
                    rows_out[target].append(t)

        if any(rows_out.values()):
            log.info("[home-tmdb] ряды собраны: %s (создано карточек: %s, пропущено: %s)",
                     {k: len(v) for k, v in rows_out.items()},
                     stats["created"], stats["skipped"])
            return rows_out
        log.warning("[home-tmdb] отбор по Кинопоиску выкинул всё — ряды из каталога")
        return None
    finally:
        await provider.close()
