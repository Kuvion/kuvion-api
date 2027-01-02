"""Модуль spaces: контракт фронтенда один-в-один.

Фронт (kuvion.github.io) читает данные через KuvionData.api.<страница>() —
каждый метод возвращает «пространство» демо-базы. Этот модуль отдаёт те же
пространства с реальными данными:

    GET /api/v1/spaces/home
    GET /api/v1/spaces/catalog?limit=60
    GET /api/v1/spaces/title?id=<title_id|slug>      — страница тайтла
    GET /api/v1/spaces/manga
    GET /api/v1/spaces/person?id=<person_id>&mode=seiyuu|people
    GET /api/v1/spaces/mylist                        — авторизация
    GET /api/v1/spaces/collections | colls | collnew
    GET /api/v1/spaces/schedule
    GET /api/v1/spaces/search?q=…
    GET /api/v1/spaces/notifs | profile | settings | plus

Структура ответов = структура пространств в assets/kuvion-data.js
(см. docs/API.md). Когда бэкенд готов, фронт просто меняет тела методов
api.* на fetch этих эндпоинтов — правки страниц не нужны.
"""
from datetime import datetime, timezone
import asyncio
import logging

from fastapi import APIRouter
from sqlalchemy import asc, desc, func, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import DbDep, OptionalUser
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.catalog import ExternalId, Franchise, Person, Role, ScheduleSlot, Season, Title
from app.models.manga import MANGA_KIND_RU, MANGA_STATUS_RU, MangaStatus, MangaTitle
from app.models.players import WatchProgress
from app.models.social import STATUS_RU, Collection, ListStatus
from app.modules.catalog import KIND_RU, _rating
from app.services.cache import cache_get, cache_set
from app.services.identity import resolve_title
from app.services.images import drop_tmdb_urls, is_tmdb_url
from app.services.schedule import anilibria_week_cached, schedule_task_from_item

log = logging.getLogger("kuvion")

router = APIRouter(prefix="/spaces", tags=["spaces"])

STATUS = STATUS_RU  # {"watching": "Смотрю", ...} — как в демо-слое
STATUS_FULL = dict(STATUS_RU, dropped="Бросил читать")
MANGA_STATUS = MANGA_STATUS_RU

# ключи дней недели в ответе сервиса расписания (mon..sun = Пн..Вс)
_WEEK_KEYS_FOR_PAGE = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

SPACES = (
    "home", "catalog", "title", "manga", "person", "colls", "mylist",
    "collections", "collnew", "schedule", "search", "notifs", "profile",
    "settings", "plus",
)


# ---------- карточки в форме демо-слоя ----------

def space_card(t: Title, status: str | None = None) -> dict:
    """Карточка тайтла: надмножество полей демо-карточки (лишнее фронт игнорирует).

    Картинки — только с Кинопоиска (решение владельца): image.tmdb.org
    недоступен части посетителей, TMDB-ссылки из каталога не отдаются —
    постер с CDN TMDB заменяется пустым значением (карточка покажет
    тёмную плашку), широкие кадры TMDB убираются из списка (см.
    services/images и миграцию ensure_kinopoisk_images)."""
    wide = drop_tmdb_urls(t.wide_urls)
    card = {
        "id": str(t.id),
        "title": t.name_ru,
        "alt": t.name_orig,
        "year": t.year,
        "type": KIND_RU.get(t.kind, t.kind),
        "kind": t.kind,
        "genres": [g.name_ru for g in t.genres],
        "rating": _rating(t) or 0,
        "poster": t.poster_url if not is_tmdb_url(t.poster_url) else None,
        "wide": wide[0] if wide else None,
        "wideList": wide,
        # первые кадры ленты «Кадры» — их показывает всплывающее
        # превью карточки (как на странице тайтла), без запросов к API
        "shots": (t.stills or [])[:4],
        "isNew": t.is_new,
        "ongoing": t.release_status == "ongoing",
        "pop": t.popularity,
        "added": t.created_at.date().isoformat() if t.created_at else None,
        "desc": t.description,
    }
    # страна — всегда список (может быть пустым): фронт делает
    # t.country.some(...) / t.country.includes(...) и падает с
    # TypeError, если ключа нет у тайтла без стран
    card["country"] = [c.name_ru for c in t.countries]
    if status:
        card["status"] = status
    return card


def _ext(t: Title, source: str) -> str | None:
    """Внешний ID тайтла по источнику (kinopoisk/imdb) или None."""
    for e in (t.external or []):
        if e.source == source and (e.value or "").strip():
            return e.value.strip()
    return None


def _cards_dict(titles, statuses: dict[int, str] | None = None) -> dict:
    statuses = statuses or {}
    return {str(t.id): space_card(t, statuses.get(t.id)) for t in titles}


async def _user_statuses(db, user, title_ids: list[int]) -> dict[int, str]:
    if not user or not title_ids:
        return {}
    result = await db.execute(
        select(ListStatus).where(ListStatus.user_id == user.id, ListStatus.title_id.in_(title_ids))
    )
    return {row.title_id: row.status for row in result.scalars()}


async def _load_titles(db, ids: list[int]) -> dict[int, Title]:
    if not ids:
        return {}
    rows = await db.scalars(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.id.in_(ids))
    )
    return {t.id: t for t in rows}


# ---------- пространства ----------

# порядок и заголовки рядов главной — как HOME_SECTIONS старой версии
# (В тренде / Популярное сейчас / Лучшие по рейтингу / Новинки /
# Популярные сериалы / Лучшие сериалы / Аниме). Списки строим из каталога
# по тем же правилам, по которым старый сайт брал их у TMDB: популярность
# = голоса, «лучшие» = рейтинг, «новинки» = свежие годы с голосами.
HOME_ROW_LIMIT = 12   # старая версия брала 24 и после фильтра оставалось ~12


async def _home_rows(db, base, voted, rated) -> dict[str, list[Title]]:
    """Ряды главной по каталогу (механизм _rebuild_home_cache старой версии).

    Старый сайт тянул списки у TMDB и мостил их в локальный каталог;
    здесь каталог уже содержит те же данные (голоса/рейтинги из TMDB),
    поэтому ряды собираются запросами: популярность — голоса, топы —
    рейтинг. NULL-значения COALESCE-сятся в 0 — карточки без голосов
    (kodik-минималки, индийские сериалы) в ряды главной не попадают.
    """
    from datetime import date

    async def top(order: list, *conds, limit: int = HOME_ROW_LIMIT) -> list[Title]:
        stmt = base
        if conds:
            stmt = stmt.where(*conds)
        return list(await db.scalars(stmt.order_by(*order).limit(limit)))

    pop_order = [voted.desc(), rated.desc(), Title.id]
    rate_order = [rated.desc(), voted.desc(), Title.id]

    cur_year = date.today().year
    return {
        # «В тренде» — самое популярное без разбора типа (как trending)
        "trend": await top(pop_order, voted > 0),
        # «Популярное сейчас» / «Лучшие по рейтингу» — фильмы
        "popular": await top(pop_order, Title.kind == "film", voted > 0),
        "top": await top(rate_order, Title.kind == "film", Title.rating.is_not(None)),
        # «Новинки» — свежие по году и с голосами (как vote_count.gte у TMDB)
        "new": await top(
            [Title.year.desc(), voted.desc(), Title.id],
            Title.kind == "film", Title.year >= cur_year - 1, voted >= 20,
        ),
        # «Популярные сериалы» / «Лучшие сериалы»
        "series": await top(pop_order, Title.kind == "serial", voted > 0),
        "topSeries": await top(rate_order, Title.kind == "serial", Title.rating.is_not(None)),
        # «Аниме» — по популярности, как _catalog_anime_sync('pop')
        "anime": await top(pop_order, Title.kind == "anime"),
    }


async def _home_build(db) -> dict:
    """Нейтральная сборка главной (без пользовательских данных) — то, что
    кладём в кэш: ряды, hero, карточки без статусов.

    Механизм — перенос _rebuild_home_cache старой версии: ряды собираем
    из кандидатов TMDB и оставляем только тайтлы с ID Кинопоиска
    (services/home_feed: БД-first мост, бюджет поиска КП, негативный кэш);
    найденное записывается в каталог. Аниме-ряд и запасной вариант (TMDB
    недоступен/отбор выкинул всё) — из нашего каталога (см. _home_rows)."""
    base = select(Title).options(selectinload(Title.genres), selectinload(Title.countries))
    voted = func.coalesce(Title.vote_count, 0)
    rated = func.coalesce(Title.rating, 0)

    rows_data: dict[str, list[Title]] | None = None
    try:
        from app.services.home_feed import build_tmdb_rows

        rows_data = await build_tmdb_rows(db)
    except Exception as ex:  # noqa: BLE001 — главная всегда должна собраться
        log.warning("[home] TMDB-ряды не собрались: %s", ex)
    if not rows_data or not any(rows_data.values()):
        rows_data = await _home_rows(db, base, voted, rated)
    else:
        # аниме-ряд всегда из каталога: наш аниме — из Shikimori/AniLiberty,
        # с сезонами и хронологией франшиз (TMDB его не заменит)
        rows_data["anime"] = list(await db.scalars(
            base.where(Title.kind == "anime")
            .order_by(voted.desc(), rated.desc(), Title.id)
            .limit(HOME_ROW_LIMIT)
        ))

    # hero — первые карточки самого популярного ряда (как trending[0] у старой).
    # СНАЧАЛА добираем широкий кадр каждому кандидату (hero_wide: обои/кадры
    # Кинопоиска; квадратные обложки и растянутый постер в большом слайде
    # выглядели плохо), затем сортируем: с широким кадром — вперёд
    top = rows_data["trend"] or list(await db.scalars(
        base.order_by(rated.desc(), Title.id).limit(13)))
    if top:
        try:
            from app.services.hero_wide import resolve_hero_wide
            from app.services.kinopoisk_search import get_provider

            resolved = await resolve_hero_wide(db, top, get_provider())
        except Exception as ex:  # noqa: BLE001 — hero собирается и без добора
            log.warning("[home] широкие кадры hero не добраны: %s", ex)
            resolved = {}
        # стабильная сортировка: внутри группы порядок популярности тот же
        top.sort(key=lambda t: t.id not in resolved)
    hero_cards = top[:5] if top else []

    row_titles: list[Title] = []
    for items in rows_data.values():
        row_titles.extend(items)
    return {
        "status": STATUS,
        "titles": _cards_dict(row_titles + hero_cards),
        "hero": [space_card(t) for t in hero_cards],
        "cont": [],
        "rows": {key: [space_card(t) for t in items] for key, items in rows_data.items()},
    }


# главная собирается редко (home_cache_ttl_min, по умолчанию сутки) и
# раздаётся из сохранённого пула — как home_v5 в старой версии; замок не
# даёт параллельных сборок (запрос пользователя + фоновое обновление)
HOME_CACHE_KEY = "spaces_home_v3"
_home_rebuild_lock = asyncio.Lock()


async def _home_rebuild_locked() -> dict:
    """Пересборка под замком + защита от падения фоновой задачи."""
    from app.core.db import get_sessionmaker

    async with _home_rebuild_lock:
        try:
            async with get_sessionmaker()() as db:
                payload = await _home_build(db)
                if payload["hero"] or any(payload["rows"].values()):
                    await cache_set(db, HOME_CACHE_KEY, payload)
                return payload
        except Exception as ex:  # noqa: BLE001 — пересборка не должна ронять воркер
            log.error("[home] пересборка упала: %s", ex)
            return {}


async def _spawn_home_rebuild() -> None:
    """Пересборка в фоне, если никто уже не собирает."""
    if not _home_rebuild_lock.locked():
        asyncio.create_task(_home_rebuild_locked())


async def warm_home_cache() -> None:
    """Прогрев при старте: свежая — ничего не делаем, иначе пересборка."""
    from app.core.db import get_sessionmaker

    try:
        async with get_sessionmaker()() as db:
            cfg = get_settings()
            fresh = await cache_get(db, HOME_CACHE_KEY, cfg.home_cache_ttl_min * 60)
        if not fresh:
            await _home_rebuild_locked()
    except Exception as ex:  # noqa: BLE001 — прогрев не должен ронять старт
        log.warning("[home] прогрев кэша не удался: %s", ex)


async def _home_continue_watching(db, user) -> list[dict]:
    """«Продолжить просмотр» — персональный ряд (в кэш не попадает).

    Столько карточек, сколько храним истории (watch_history_max, 30):
    бэкенд вытесняет старые при записи, здесь просто отдаём всё.

    Тайтлы со статусом «Просмотрено»/«Брошено» из ряда убираем:
    продолжать их нечего, а в истории просмотров они остаются.
    Статус живёт в list_status (мой список) — присоединяем слева и
    фильтруем; записи без строки в списке (NULL) остаются как раньше."""
    limit = get_settings().watch_history_max
    cont: list[dict] = []
    rows = await db.execute(
        select(Title, WatchProgress)
        .join(WatchProgress, WatchProgress.title_id == Title.id)
        .outerjoin(
            ListStatus,
            (ListStatus.title_id == Title.id) & (ListStatus.user_id == user.id),
        )
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(WatchProgress.user_id == user.id)
        .where(
            or_(
                ListStatus.status.is_(None),
                ListStatus.status.notin_(("watched", "dropped")),
            )
        )
        .order_by(desc(WatchProgress.updated_at)).limit(limit)
    )
    for t, prog in rows:
        sub_parts = []
        if prog.season:
            sub_parts.append(f"{prog.season} сезон")
        if prog.episode:
            sub_parts.append(f"Серия {prog.episode}")
        # без сезона/серии — тип тайтла и год (раньше любой записи без
        # серии подписывалась «Фильм», даже сериал из iframe-плеера)
        fallback = " · ".join(
            p for p in (KIND_RU.get(t.kind, t.kind), str(t.year) if t.year else "") if p
        )
        # «осталось ~N мин»: время и длительность сообщают сами плееры
        # (наш <video> и alloha через postMessage) — считаем честно
        left = "Продолжить"
        try:
            tm, dur = float(prog.time or 0), float(prog.duration or 0)
            if tm > 0 and dur > tm + 30:
                mins = int(round((dur - tm) / 60))
                left = f"Осталось ~{mins} мин" if mins > 0 else "Почти досмотрен"
        except (TypeError, ValueError):
            pass
        cont.append({
            "t": space_card(t),
            "sub": " · ".join(sub_parts) or fallback,
            "pct": round(prog.position_pct, 3),
            "left": left,
        })
    return cont


async def space_home(db, user) -> dict:
    """Главная из «сохранённого пула»: кэш в БД (таблица cache_entries),
    раз в сутки пересобирается; протухший кэш отдаём сразу (stale-while-
    revalidate), свежий тянем в фоне — как /api/home старой версии.

    Персональное («Продолжить просмотр», статусы в карточках) накладывается
    поверх кэша на каждый запрос — кэш общий на всех."""
    cfg = get_settings()
    ttl = cfg.home_cache_ttl_min * 60
    stale = cfg.home_cache_stale_days * 86400

    payload = await cache_get(db, HOME_CACHE_KEY, ttl)
    if payload is None:
        old = await cache_get(db, HOME_CACHE_KEY, stale)
        if old is not None:
            # протухла, но есть — отдаём старую, пересборка в фоне
            await _spawn_home_rebuild()
            payload = old
        else:
            # первый запуск — собираем сейчас и сохраняем
            payload = await _home_rebuild_locked()
    await _home_patch_shots(db, payload)
    return await _home_for_user(db, user, payload)


async def _home_patch_shots(db, payload: dict) -> None:
    """Свежие кадры поверх кэша главной — для hover-превью карточек.

    Кэш главной живёт сутки, а кадры (titles.stills) появляются лениво,
    когда страницу тайтла хоть раз открывали (сбор Кинопоиска) — в
    замороженном кэше карточки остаются без кадров, и всплывающее
    превью на главной показывает только постер. Здесь накладываем
    актуальные кадры из БД (одним запросом) на карточки выдачи: hero,
    ряды и словарь titles. Кэш после cache_get — свежая десериализация,
    мутировать безопасно."""
    cards = payload.get("titles") or {}
    if not cards:
        return
    ids = [int(k) for k in cards if str(k).isdigit()]
    if not ids:
        return
    rows = await db.execute(select(Title.id, Title.stills).where(Title.id.in_(ids)))
    fresh = {tid: (stills or [])[:4] for tid, stills in rows}
    if not fresh:
        return

    def _patch(card: dict) -> None:
        if not isinstance(card, dict) or not str(card.get("id", "")).isdigit():
            return
        shots = fresh.get(int(card["id"]))
        if shots:
            card["shots"] = shots

    for card in cards.values():
        _patch(card)
    for card in payload.get("hero") or []:
        _patch(card)
    for row in (payload.get("rows") or {}).values():
        for card in row:
            _patch(card)


async def _home_for_user(db, user, payload: dict) -> dict:
    """Нейтральный кэш + пользовательский слой: статусы карточек и
    «Продолжить просмотр». Кэш не мутируем — карточки копируем."""
    if payload is None:
        payload = {}
    if not user:
        return payload

    ids = [int(k) for k in (payload.get("titles") or {}).keys() if str(k).isdigit()]
    statuses = await _user_statuses(db, user, ids)

    def _ov(card: dict) -> dict:
        st = statuses.get(int(card["id"])) if str(card["id"]).isdigit() else None
        return {**card, "status": st} if st else card

    cont = await _home_continue_watching(db, user)
    return {
        "status": STATUS,
        "titles": {k: _ov(c) for k, c in (payload.get("titles") or {}).items()},
        "hero": [_ov(c) for c in payload.get("hero") or []],
        "cont": cont,
        "rows": {k: [_ov(c) for c in v] for k, v in (payload.get("rows") or {}).items()},
    }


async def space_catalog(db, user, limit: int = 60) -> dict:
    # порядок выдачи — как дефолтная сортировка старого каталога:
    # голоса → рейтинг → id (kodik-минималки в самом конце)
    rows = await db.scalars(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .order_by(func.coalesce(Title.vote_count, 0).desc(),
                  func.coalesce(Title.rating, 0).desc(), Title.id)
        .limit(max(1, min(limit, 200)))
    )
    titles = list(rows)
    statuses = await _user_statuses(db, user, [t.id for t in titles])
    return {"status": STATUS, "titles": _cards_dict(titles, statuses)}


async def space_title(db, user, key: str = "") -> dict:
    # без id — самый популярный тайтл (страница /title/ открыта напрямую)
    if not key:
        top = await db.scalar(
            select(Title).order_by(
                func.coalesce(Title.vote_count, 0).desc(),
                func.coalesce(Title.rating, 0).desc(), Title.id).limit(1)
        )
        if not top:
            raise ApiError("not_found", "В базе нет ни одного тайтла", 404)
        key = str(top.id)
    resolved = await resolve_title(db, key)
    if resolved is None:
        # Тайтла нет в БД, но ключ — kp-id («kp:301», ссылка из фильмографии
        # актёра): создаём из полной карточки Кинопоиска — страница тайтла
        # открывается по-настоящему, а не «в разработке». Квоту бережёт кэш
        # kp_film:{id}: один запрос на тайтл, дальше он уже в каталоге.
        try:
            from app.services.kinopoisk_search import ensure_title_by_kp

            resolved = await ensure_title_by_kp(db, key)
        except Exception as ex:  # noqa: BLE001 — внешняя ошибка не рушит 404
            log.info("[title] тайтл по ключу %s не создан: %s", key, ex)
    if not resolved:
        raise ApiError("not_found", "Тайтл не найден", 404)

    async def _load_title(fresh: bool = False) -> Title:
        stmt = (
            select(Title)
            .options(selectinload(Title.genres), selectinload(Title.countries),
                     selectinload(Title.seasons).selectinload(Season.episodes),
                     selectinload(Title.roles).selectinload(Role.person))
            .where(Title.id == resolved.id)
        )
        if fresh:
            # populate_existing: перезагрузить ту же строку в уже
            # загруженный объект (фоновая досборка записала stills/extra
            # мимо нашей сессии) — expire_all здесь нельзя: он «протухит»
            # и resolved, и обращение к resolved.id уронит async-сессию
            stmt = stmt.execution_options(populate_existing=True)
        return await db.scalar(stmt)

    t = await _load_title()

    # Кинопоиск: кадры, актёры, хронология — ленивый сбор с записью в БД
    # (как kp-details старой версии: первый заход собрал, дальше — из БД).
    # Данные пишутся в БД мимо загруженных коллекций объекта, поэтому роли
    # ниже читаем прямым запросом, а не через t.roles.
    #
    # Бюджет kp_extras_page_budget: холодный сбор (таймауты зеркал КП)
    # не должен держать открытие страницы. Ждём сбор бюджет секунд; не
    # успели — отдаём что есть (hero/факты уже готовы), досборка
    # продолжается фоном со своей сессией, а странице уходит
    # extrasPending=true — фронт перезапрашивает пространство и
    # дорисовывает секции на лету. 0 — прежнее поведение (ждать до конца).
    extras_pending = False
    try:
        from app.services.kinopoisk_extras import (
            ensure_title_extras, ensure_title_extras_bg, title_extras_pending,
        )

        if await title_extras_pending(db, t):
            budget = get_settings().kp_extras_page_budget
            if budget <= 0:
                await ensure_title_extras(db, t)
            else:
                task = ensure_title_extras_bg(t.id)
                done, _ = await asyncio.wait({task}, timeout=budget)
                if done:
                    # успели в бюджет — данные уже в БД: перечитываем тайтл
                    # (stills/extra/роли обновились мимо нашего объекта)
                    t = await _load_title(fresh=True)
                else:
                    # досборка ещё крутится в фоне: отдаём страницу сразу,
                    # кадры/хронологию/похожее/актёров фронт доберёт сам
                    extras_pending = True
    except Exception as ex:  # noqa: BLE001 — страница тайтла не должна падать
        log.info("[title] обогащение Кинопоиска не удалось: %s", ex)

    related: list[Title] = []
    chronology: list[dict] = []
    franchise = None
    if t.franchise_id:
        franchise = await db.get(Franchise, t.franchise_id)
        members = list(await db.scalars(
            select(Title)
            .options(selectinload(Title.genres), selectinload(Title.countries))
            .where(Title.franchise_id == t.franchise_id)
            .order_by(asc(Title.timeline_position), asc(Title.season_number))
        ))
        related.extend(members)
        chronology = [{
            "t": space_card(m),
            "kind": m.timeline_kind or (f"Сезон {m.season_number}" if m.season_number else None),
            "current": m.id == t.id,
        } for m in members]
    if not chronology:
        # хронология без франшизы: приквелы/сиквелы Кинопоиска (extra["kp_chronology"])
        try:
            from app.services.kinopoisk_extras import kp_chronology_items

            chronology, chain_titles = await kp_chronology_items(db, t)
            seen_rel = {t.id, *(x.id for x in related)}
            related.extend(x for x in chain_titles if x.id not in seen_rel)
        except Exception as ex:  # noqa: BLE001
            log.info("[title] хронология Кинопоиска не собрана: %s", ex)

    similar: list[Title] = []
    # похожее — ТОЛЬКО с Кинопоиска (extra["kp_similars"], собирает
    # kinopoisk_extras — как similars старой версии). Внутренний фолбэк
    # «топ тайтлов того же типа по рейтингу» убран по замечанию владельца:
    # без реальных похожих (Кинопоиск пуст/ещё собирается) секция на
    # странице скрывается целиком — затычка из нерелевантных тайтлов
    # выглядела как «похожие не те» на любом тайтле
    try:
        from app.services.kinopoisk_extras import kp_similar_items

        similar = await kp_similar_items(db, t)
    except Exception as ex:  # noqa: BLE001
        log.info("[title] похожее Кинопоиска не собрано: %s", ex)
    related_ids = {x.id for x in related}
    related.extend(x for x in similar if x.id not in related_ids)

    # «популярное» — по голосам (как сортировка каталога «популярные»);
    # тайтлы без рейтинга/голосов не вылезают первыми
    popular = list(await db.scalars(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.id != t.id)
        .order_by(func.coalesce(Title.vote_count, 0).desc(),
                  func.coalesce(Title.rating, 0).desc(), Title.id).limit(4)
    ))

    chars, cast = [], []
    role_rows = await db.scalars(
        select(Role)
        .options(selectinload(Role.person))
        .where(Role.title_id == t.id)
        .order_by(asc(Role.position))
    )
    for r in role_rows:
        person_name = r.person.name_ru if r.person else None
        if r.is_character:
            chars.append({"name": r.character_name, "role": r.character_role,
                          "va": person_name, "img": r.character_photo,
                          "vaId": r.person_id})
        else:
            cast.append({"name": person_name or r.character_name, "role": r.character_role,
                         "img": r.character_photo or (r.person.photo_url if r.person else None),
                         "id": r.person_id})

    seasons = [{
        "n": s.number, "year": s.year, "tag": s.tag, "count": s.episode_count,
        "titles": [e.name_ru or f"Серия {e.number}" for e in s.episodes],
    } for s in (t.seasons or [])]

    statuses = await _user_statuses(db, user, [x.id for x in related] + [t.id])
    status = statuses.get(t.id)
    # оценка и избранное — из строки «Моего списка» (их видит страница
    # тайтла: звёзды и кнопка-закладка в hero инициализируются ими)
    score = None
    fav = False
    if user:
        ls = await db.get(ListStatus, {"user_id": user.id, "title_id": t.id})
        if ls:
            score, fav = ls.score, ls.favorite
    prog = None
    if user:
        p = await db.get(WatchProgress, {"user_id": user.id, "title_id": t.id})
        if p:
            prog = {"src": p.source_id, "season": p.season, "ep": p.episode,
                    "voice": p.voice, "pct": round(p.position_pct, 3),
                    "time": p.time, "duration": p.duration}

    tp = space_card(t, status)
    # кадры: в БД могла остаться старая запись с полными картинками
    # (/orig) — нормализуем при отдаче: лента получает лёгкие превью
    # (~300px), лайтбокс — полные версии. Раньше не собранный вовремя
    # stills_full отдавал «оригиналы» прямо в ленту — страница
    # тормозила на декодировании мегапиксельных кадров
    try:
        from app.services.kinopoisk_extras import still_full_list, still_preview_list
        stills_light = still_preview_list(t.stills or [])
        stills_full = still_full_list((t.extra or {}).get("stills_full") or (t.stills or []))
    except Exception:  # noqa: BLE001 — нормализация не должна ронять страницу
        stills_light = list(t.stills or [])
        stills_full = list((t.extra or {}).get("stills_full") or [])
    tp.update({
        "stills": stills_light,
        # полные кадры (для лайтбокса): в stills лежат лёгкие превью,
        # а полные ссылки хранятся рядом в extra["stills_full"]
        "stillsFull": stills_full,
        "trailer": t.trailer_url,
        "age": t.age_rating,
        "duration": t.duration_min,
        "endYear": t.end_year,
        "seasonNumber": t.season_number,
        "franchiseId": t.franchise_id,
        "franchise": {"id": franchise.id, "title": franchise.name_ru,
                      "orig": franchise.name_orig} if franchise else None,
        "progress": prog,
        "score": score,
        "fav": bool(fav),
        # внешние ID плеерных агрегаторов: фронт по ID Кинопоиска ходит
        # к зеркалам Kinobox напрямую из браузера, когда серверу не
        # удалось собрать список плееров (как в старой версии сайта)
        "kp": _ext(t, "kinopoisk"),
        "imdb": _ext(t, "imdb"),
    })
    return {
        "status": STATUS,
        # сам тайтл — в реестре карточек: меню состояния (⋮) на странице
        # тайтла раньше не находило TITLES[TP.id] и молча не открывалось
        "titles": _cards_dict([t, *related], statuses),
        "tp": tp,
        "stills": stills_light,
        "stillsFull": stills_full,
        "chars": chars,
        "castPeople": cast,
        "chronology": chronology,
        "seasons": seasons,
        "similar": [space_card(x, statuses.get(x.id)) for x in similar],
        "popular": [space_card(x) for x in popular],
        # идёт ли фоновая досборка (Кинопоиск): страница тайтла по флагу
        # показывает скелетоны секций и дорисовывает их повторным
        # запросом — как «динамически подгружается» в старой версии
        "extrasPending": extras_pending,
    }


async def space_manga(db, user) -> dict:
    rows = await db.scalars(select(MangaTitle).order_by(desc(MangaTitle.popularity)).limit(60))
    manga_statuses: dict[int, str] = {}
    if user:
        st = await db.execute(select(MangaStatus).where(MangaStatus.user_id == user.id))
        manga_statuses = {row.manga_id: row.status for row in st.scalars()}
    titles = {}
    for m in rows:
        card = {
            "id": str(m.id), "title": m.name_ru, "orig": m.name_orig,
            "type": MANGA_KIND_RU.get(m.kind, m.kind), "kind": m.kind,
            "country": (m.extra or {}).get("country"),
            "year": m.year, "end": m.end_year,
            "pub": m.pub_status, "chapters": m.chapters, "volumes": m.volumes,
            "cadence": m.cadence,
            "start": m.start_date.isoformat() if m.start_date else None,
            "lastDate": m.last_date.isoformat() if m.last_date else None,
            "author": m.author, "artist": (m.extra or {}).get("artist"),
            "publisher": m.publisher, "magazine": m.magazine,
            "genres": (m.extra or {}).get("genres") or [],
            "rating": m.rating, "age": m.age,
            "poster": m.poster_url, "wide": (m.wide_urls or [""])[0] or None,
            "pop": m.popularity,
            "added": m.created_at.date().isoformat() if m.created_at else None,
            "isNew": (m.extra or {}).get("isNew", False),
            "desc": m.description,
        }
        if m.id in manga_statuses:
            card["status"] = manga_statuses[m.id]
        titles[str(m.id)] = card
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {"now": now, "status": MANGA_STATUS, "statusFull": STATUS_FULL, "titles": titles}


async def space_person(db, user, person_id: int, mode: str = "people") -> dict:
    p = await db.get(Person, person_id)
    if not p:
        raise ApiError("not_found", "Персона не найдена", 404)

    # карточка актёра из Кинопоиска: факты, рост, дата и место рождения
    # + полная фильмография (v1 /staff/{id}) — лениво, один раз, дальше
    # из БД. Как и у тайтлов — с бюджетом: долгий холодный сбор не держит
    # страницу, досборка фоном (filmPending — фронт перезапросит и
    # дорисует ленту сам)
    film_pending = False
    try:
        from app.services.kinopoisk_extras import (
            ensure_person_details, ensure_person_details_bg, person_details_pending,
        )

        # person_details_pending — корутина с БД: без await она всегда
        # «истинна» (объект-корутина), и досборка запускалась на КАЖДЫЙ
        # заход — теперь проверка честная
        if await person_details_pending(db, p):
            budget = get_settings().kp_extras_page_budget
            if budget <= 0:
                await ensure_person_details(db, p)
            else:
                task = ensure_person_details_bg(p.id)
                done, _ = await asyncio.wait({task}, timeout=budget)
                if done:
                    # успели — факты уже в БД; populate_existing перечитывает
                    # строку в наш объект (expire_all нельзя: он протухит
                    # соседние объекты и уронит async-сессию)
                    p = await db.scalar(
                        select(Person)
                        .where(Person.id == person_id)
                        .execution_options(populate_existing=True)
                    )
            # не дождались или пусто в БД — досборка ещё в полёте: страница
            # рисует что есть и перезапрашивает фильмографию сама
            film_pending = await person_details_pending(db, p)
    except Exception as ex:  # noqa: BLE001 — страница персоны не должна падать
        log.info("[person] карточка Кинопоиска не получена: %s", ex)

    result = await db.execute(
        select(Role).where(Role.person_id == p.id).order_by(asc(Role.position))
    )
    role_rows = list(result.scalars())
    titles_by_id = await _load_titles(db, [r.title_id for r in role_rows])

    is_seiyuu = mode == "seiyuu" or p.kind == "seiyuu"
    meta = ["Сэйю" if is_seiyuu else (p.extra or {}).get("profession", "Актёр")]
    for extra_key in ("birth_date", "birth_place"):
        v = (p.extra or {}).get(extra_key)
        if v:
            meta.append(v)

    # ---------- фильмография: полный список с Кинопоиска ----------
    # extra["kp_films"] — все работы с постерами и рейтингами (как на
    # старой версии сайта: список тайтлов актёра спрашивали у Кинопоиска).
    # Совпадения с каталогом получают настоящую карточку (со статусом
    # «моего списка»); тайтлов, которых в каталоге нет, становятся
    # карточками-заглушками kp:<id> с постером КП — клик открывает
    # страницу тайтла, бэкенд создаёт её по требованию.
    kp_films = (p.extra or {}).get("kp_films") or []

    # внутренние тайтлы по kp-id из фильмографии (жанры/страны/постеры)
    by_kp: dict[str, Title] = {}
    if kp_films:
        kp_ids = [str(f.get("kp")) for f in kp_films if isinstance(f, dict) and f.get("kp")]
        if kp_ids:
            rows = await db.execute(
                select(Title, ExternalId.value)
                .join(ExternalId, ExternalId.title_id == Title.id)
                .where(ExternalId.source == "kinopoisk", ExternalId.value.in_(kp_ids))
                .options(selectinload(Title.genres), selectinload(Title.countries))
            )
            by_kp = {value: t for t, value in rows}
            # фолбэк по slug kp:<id> — как в upsert_search_titles: у части
            # перенесённых записей внешнего ID нет, но slug канонический
            missing = [k for k in kp_ids if k not in by_kp]
            if missing:
                slug_rows = await db.scalars(
                    select(Title)
                    .where(Title.slug.in_([f"kp:{k}" for k in missing]))
                    .options(selectinload(Title.genres), selectinload(Title.countries))
                )
                for t in slug_rows:
                    by_kp[t.slug.split(":", 1)[-1]] = t

    # роли из БД (имена персонажей) по внутренним тайтлам
    role_name: dict[int, str] = {}
    chars: list[dict] = []
    for r in role_rows:
        t = titles_by_id.get(r.title_id)
        if t is None:
            continue
        if r.is_character:
            chars.append({"name": r.character_name, "from": t.name_ru,
                          "img": r.character_photo})
        else:
            role_name.setdefault(t.id, r.character_role or r.character_name or "")

    status_ids = list(titles_by_id.keys())
    for t in by_kp.values():
        if t.id not in status_ids:
            status_ids.append(t.id)
    statuses = await _user_statuses(db, user, status_ids)

    titles_reg: dict[str, dict] = {}
    # {group_label: [{id, role, href, _r, _y, _n}]} — разделы «Актёр»,
    # «В роли себя», «Продюсер»…; внутри — сортировка по рейтингу
    groups: dict[str, list[dict]] = {}
    # плоская лента без повторов тайтлов (совместимость/фолбэк)
    film_items: list[dict] = []
    seen_titles: set[int] = set()

    def _add_card(t: Title) -> dict:
        card = space_card(t, statuses.get(t.id))
        titles_reg[str(t.id)] = card
        return card

    def _add_film(card_id: str, role: str, rating: float, year: int, name: str,
                  group: str) -> None:
        item = {
            "id": card_id, "role": role, "href": "/title/?id=" + card_id,
            "_r": rating, "_y": year, "_n": name,
        }
        groups.setdefault(group, []).append(item)
        # один и тот же тайтл может быть и в «Актёр», и в «Продюсер» —
        # это нормально (как на Кинопоиске); плоскую ленту не раздуваем
        if card_id not in {e["id"] for e in film_items}:
            film_items.append(item)

    # группа работы: имя персонажа (desc с Кинопоиска) — значит играл
    # роль → «Актёр» (камео HIMSELF/HERSELF тоже идут в «Актёр», как на
    # Кинопоиске); иначе — русская подпись профессии
    def _film_group(f: dict) -> str:
        prof = str(f.get("prof") or "").upper()
        if prof in ("ACTOR", "HIMSELF", "HERSELF") or (f.get("desc") or "").strip():
            return "Актёр"
        from app.services.kinopoisk_extras import PROFESSION_RU
        return PROFESSION_RU.get(prof, "Актёр")

    if kp_films:
        from app.services.kinopoisk_extras import PROFESSION_RU
        from app.services.images import kp_poster_url

        for f in kp_films:
            if not isinstance(f, dict):
                continue
            kp = str(f.get("kp") or "")
            t = by_kp.get(kp)
            # подпись: имя персонажа → профессия; имя приоритетнее:
            # «Роль: Peter Parker / Spider-Man» информативнее «Актёр»
            desc = str(f.get("desc") or "").strip()
            prof_label = PROFESSION_RU.get(f.get("prof") or "", "Актёр")
            if t is not None:
                if t.id in seen_titles:
                    continue
                seen_titles.add(t.id)
                card = _add_card(t)
                role = desc or role_name.get(t.id) or prof_label
                _add_film(str(t.id), role,
                          float(card.get("rating") or 0), t.year or 0, t.name_ru or "",
                          _film_group(f))
            else:
                card_id = "kp:" + kp
                rating = float(f.get("rating") or 0)
                titles_reg[card_id] = {
                    "id": card_id,
                    "title": f.get("name") or "Без названия",
                    "alt": f.get("orig"),
                    "year": "", "type": "", "kind": "film",
                    "genres": [], "country": [],
                    "rating": rating,
                    "poster": f.get("poster") or kp_poster_url(kp),
                    "wide": None, "wideList": [], "shots": [],
                    "isNew": False, "ongoing": False, "pop": 0,
                    "added": None, "desc": None,
                    "kpOnly": True,
                }
                _add_film(card_id, desc or prof_label,
                          rating, 0, f.get("name") or "",
                          _film_group(f))

    # роли из БД, не покрытые фильмографией Кинопоиска (аниме-сезоны без
    # kp-моста и т.п.) — как раньше, лентой ролей; это сыгранные/озвученные
    # роли из составов тайтлов: сэйю → «Озвучка», актёры → «Актёр»
    for r in role_rows:
        t = titles_by_id.get(r.title_id)
        if t is None or t.id in seen_titles:
            continue
        seen_titles.add(t.id)
        card = _add_card(t)
        role = r.character_role if not r.is_character else r.character_name
        _add_film(str(t.id), role,
                  float(card.get("rating") or 0), t.year or 0, t.name_ru or "",
                  "Озвучка" if is_seiyuu else "Актёр")

    # сильные работы сверху: рейтинг → год → название (без рейтинга — в конец)
    film_items.sort(key=lambda e: (-(e["_r"] or 0), -(e["_y"] or 0), e["_n"]))
    film = [{"id": e["id"], "role": e["role"], "href": e["href"]} for e in film_items]

    # разделы фильмографии: у сэйю первым «Озвучка», у актёров «Актёр»;
    # остальное — в порядке профессий, затем по количеству работ
    from app.services.kinopoisk_extras import PROFESSION_ORDER
    order_head = "Озвучка" if is_seiyuu else "Актёр"
    prio = [order_head] + [x for x in PROFESSION_ORDER if x != order_head]
    film_groups = []
    for label in prio + sorted(
            (g for g in groups if g not in prio),
            key=lambda g: -len(groups[g])):
        items = groups.get(label) or []
        if not items:
            continue
        items.sort(key=lambda e: (-(e["_r"] or 0), -(e["_y"] or 0), e["_n"]))
        film_groups.append({
            "label": label,
            "film": [{"id": e["id"], "role": e["role"], "href": e["href"]} for e in items],
        })

    person_data = {
        "name": p.name_ru, "orig": p.name_orig, "photo": p.photo_url,
        "backdrop": (p.extra or {}).get("backdrop"),
        "meta": [m for m in meta if m],
        "desc": p.description,
        "facts": (p.extra or {}).get("facts") or [],
        "filmTitle": "Озвучивал" if is_seiyuu else "Где снимался",
        "film": film,
        "filmGroups": film_groups,
        "chars": chars,
        "photos": (p.extra or {}).get("photos") or [],
    }
    return {
        "status": STATUS,
        "titles": titles_reg,
        "persons": {"seiyuu" if is_seiyuu else "people": person_data},
        # досборка фильмографии ещё идёт (Кинопоиск): фронт перезапросит
        "filmPending": film_pending,
    }


async def _collection_card(db, c: Collection, posters: dict, user_flag: bool = False) -> dict:
    titles_ids = [it.title_id for it in (c.items or [])]
    cards: list[Title] = []
    if titles_ids:
        cards = list(await db.scalars(
            select(Title)
            .options(selectinload(Title.genres), selectinload(Title.countries))
            .where(Title.id.in_(titles_ids))
        ))
    card = {
        "id": str(c.id), "name": c.title, "desc": c.description,
        "author": str(c.user_id), "likes": 0, "views": 0,
        "made": c.created_at.date().isoformat() if c.created_at else None,
        "vis": "public" if c.is_public else "private",
        "titles": [str(i) for i in titles_ids],
    }
    if user_flag:
        card["user"] = True
    for t in cards:
        posters[str(t.id)] = t.poster_url if not is_tmdb_url(t.poster_url) else None
    if c.cover_url and cards:
        posters[str(cards[0].id)] = c.cover_url
    return card


async def space_colls(db, user) -> dict:
    public_rows = await db.scalars(
        select(Collection)
        .options(selectinload(Collection.items))
        .where(Collection.is_public.is_(True))
        .order_by(desc(Collection.id)).limit(20)
    )
    # posters инициализируется ДО цикла: раньше тут был walrus внутри
    # list comprehension, и при пустой выдаче (в базе нет публичных
    # подборок) тело цикла не выполнялось ни разу — переменная не
    # связывалась и return падал с UnboundLocalError
    posters: dict[str, str] = {}
    demo = [await _collection_card(db, c, posters) for c in public_rows]
    seed = []
    if user:
        seed_rows = await db.scalars(
            select(Collection)
            .options(selectinload(Collection.items))
            .where(Collection.user_id == user.id)
            .order_by(desc(Collection.updated_at))
        )
        seed = [await _collection_card(db, c, posters, user_flag=True) for c in seed_rows]
    return {"key": "kuvion_colls_v1", "posters": posters, "demo": demo, "seed": seed}


async def space_mylist(db, user) -> dict:
    if not user:
        raise ApiError("unauthorized", "Требуется вход", 401)
    rows = await db.execute(
        select(ListStatus, Title)
        .join(Title, Title.id == ListStatus.title_id)
        .options(selectinload(Title.genres), selectinload(Title.countries),
                  selectinload(Title.seasons))
        .where(ListStatus.user_id == user.id)
        .order_by(desc(ListStatus.updated_at)).limit(200)
    )
    cards = {}
    for st, t in rows:
        # строка живёт, пока есть хоть что-то: статус, избранное или оценка
        if not (st.status or st.favorite or st.score):
            continue
        total = sum(s.episode_count for s in t.seasons) if t.seasons else None
        card = space_card(t, st.status)
        card.update({
            "st": st.status,
            "score": st.score,
            "fav": st.favorite,
            "ep": st.episodes_watched,
            "of": total or None,   # фильмы без прогресса: фейкового «из 1» нет
            "added": st.added_at.isoformat() if st.added_at else None,
            # хронометраж для «часов просмотра» в статистике профиля
            "min": t.duration_min or None,
        })
        cards[str(t.id)] = card
    return {"status": STATUS, "titles": cards}


async def space_schedule(db) -> dict:
    """Сетка недели: слоты каталога + расписание AniLiberty (как в старой
    версии сайта). AniLiberty всегда читаем из сохранённого в БД кэша
    (его обновляет фоновая задача schedule_sync_loop раз в сутки) —
    внешних запросов и ожиданий на странице нет.

    wd в grid — 0=Пн..6=Вс: так индексирует страница расписания фронта
    (WD_SHORT[i]); склейка с каталогом — по shikimori/anilibria ID, у
    найденных строка открывает страницу тайтла (наша карточка), у остальных —
    синтетическая карточка «anilibria:<id>».
    """
    cards: dict[str, dict] = {}
    grid: dict[int, list[dict]] = {wd: [] for wd in range(7)}
    day_names = {0: "Пн", 1: "Вт", 2: "Ср", 3: "Чт", 4: "Пт", 5: "Сб", 6: "Вс"}

    # 1) локальные слоты (schedule_slots: weekday 1=Пн..7=Вс → 0..6)
    slots = await db.execute(
        select(ScheduleSlot, Title)
        .join(Title, Title.id == ScheduleSlot.title_id)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .order_by(asc(ScheduleSlot.weekday), asc(ScheduleSlot.time))
    )
    for slot, t in slots:
        card = space_card(t)
        cards[str(t.id)] = card
        grid[(slot.weekday - 1) % 7].append({
            "t": card, "time": slot.time, "ep": slot.episode,
            "fin": slot.is_final, "src": "local",
        })

    # 2) неделя AniLiberty (кэш в БД; API лёг — отдаём только локальные слоты)
    week = None
    try:
        week = await anilibria_week_cached(db)
    except Exception as ex:  # noqa: BLE001 — расписание не должно 500-ить
        log.warning("[schedule] AniLiberty недоступен: %s", ex)
    if week:
        for day in week.get("days") or []:
            key = day.get("key")
            if key not in _WEEK_KEYS_FOR_PAGE:
                continue
            wd = _WEEK_KEYS_FOR_PAGE.index(key)
            for item in day.get("items") or []:
                task = schedule_task_from_item(item)
                if not task:
                    continue
                cid = str(task["t"]["id"])
                if cid in cards:  # тайтл уже в сетке (слот каталога) — не дублируем
                    continue
                cards[cid] = task["t"]
                grid[wd].append(task)

    # по времени внутри дня, без времени — в конец (как schedOf на фронте)
    for wd in grid:
        grid[wd].sort(key=lambda it: (it.get("time") or "99:99", it.get("ep") or 0))

    return {
        "status": STATUS,
        "titles": cards,
        "grid": [{"wd": wd, "day": day_names[wd], "items": grid[wd]} for wd in range(7)],
    }


async def space_search(db, user, q: str) -> dict:
    q = (q or "").strip()
    if not q:
        return {"status": STATUS, "titles": {}, "persons": {}}
    like = f"%{q.lower()}%"
    rows = await db.scalars(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(or_(
            Title.name_ru.ilike(like),
            Title.name_orig.ilike(like),
        )).order_by(desc(Title.popularity)).limit(30)
    )
    persons = await db.scalars(
        select(Person).where(or_(Person.name_ru.ilike(like), Person.name_orig.ilike(like)))
        .order_by(desc(Person.id)).limit(10)
    )
    return {
        "status": STATUS,
        "titles": _cards_dict(list(rows)),
        "persons": {str(p.id): {"id": str(p.id), "title": p.name_ru, "alt": p.name_orig,
                                "kind": p.kind, "img": p.photo_url} for p in persons},
        "query": q,
    }


async def space_notifs(db, user) -> dict:
    if not user:
        raise ApiError("unauthorized", "Требуется вход", 401)
    from app.models.users import Notification
    rows = await db.scalars(
        select(Notification).where(Notification.user_id == user.id)
        .order_by(desc(Notification.created_at)).limit(50)
    )
    return {"status": STATUS, "items": [{
        "id": n.id, "kind": n.kind, "title": n.title, "body": n.body,
        "url": n.url, "isRead": n.is_read,
        "createdAt": n.created_at.isoformat() if n.created_at else None,
    } for n in rows]}


async def space_profile(db, user) -> dict:
    if not user:
        raise ApiError("unauthorized", "Требуется вход", 401)
    from app.modules.auth import user_public
    from app.models.users import UserSettings
    result = await db.execute(
        select(ListStatus.title_id).where(ListStatus.user_id == user.id)
    )
    lib_count = len(result.scalars().all())
    # сколько тайтлов помечено «Просмотрено» — карточка профиля показывает
    # «в библиотеке» и «досмотрено» раздельно
    watched = await db.scalar(
        select(func.count()).select_from(ListStatus).where(
            ListStatus.user_id == user.id, ListStatus.status == "watched")
    )
    s = await db.get(UserSettings, user.id)
    appearance = (s.appearance if s else {}) or {}
    user_card = {
        **user_public(user),
        "bio": appearance.get("bio") or "",
        "banner": appearance.get("banner") or None,
    }
    return {"status": STATUS, "user": user_card,
            "stats": {"titles": lib_count, "watched": watched or 0}}


async def space_settings(db, user) -> dict:
    if not user:
        raise ApiError("unauthorized", "Требуется вход", 401)
    from app.models.users import UserSettings
    s = await db.get(UserSettings, user.id)
    settings = {
        "appearance": (s.appearance if s else {}) or {},
        "cardSize": s.card_size if s else "m",
        "anim": (s.anim if s else {}) or {},
        "notify": (s.notify if s else {}) or {},
    }
    from app.modules.auth import user_public

    return {"status": STATUS, "settings": settings, "user": user_public(user)}


async def space_plus(db, user) -> dict:
    plans = [
        {"id": "month", "title": "Месяц", "price": "199 ₽", "period": "в месяц"},
        {"id": "year", "title": "Год", "price": "1 690 ₽", "period": "в год", "best": True},
    ]
    plus = bool(user and user.plus_until and user.plus_until > datetime.now(timezone.utc))
    return {"status": STATUS, "plans": plans, "plus": plus}


async def space_collections(db, user, mine: bool = False) -> dict:
    stmt = select(Collection).options(selectinload(Collection.items))
    if mine:
        if not user:
            raise ApiError("unauthorized", "Требуется вход", 401)
        stmt = stmt.where(Collection.user_id == user.id)
    else:
        stmt = stmt.where(Collection.is_public.is_(True))
    rows = await db.scalars(stmt.order_by(desc(Collection.updated_at)).limit(50))
    posters: dict[str, str] = {}
    items = [await _collection_card(db, c, posters) for c in rows]
    # карточки тайтлов, входящих в подборки: страница рисует из KUV.titles
    # (демо-слой подавал сюда алиас каталога — держим совместимость)
    member_ids = [it.title_id for c in rows for it in (c.items or [])]
    members = await _load_titles(db, member_ids)
    return {
        "status": STATUS,
        "items": items,
        "posters": posters,
        "titles": _cards_dict(list(members.values())),
    }


# ---------- роутер ----------

@router.get("/{space}")
async def get_space(space: str, db: DbDep, user: OptionalUser,
                    id: str = "", q: str = "", mode: str = "people", limit: int = 60):
    if space not in SPACES:
        raise ApiError("not_found", f"Пространство «{space}» не существует", 404)
    if space == "home":
        return await space_home(db, user)
    if space == "catalog":
        return await space_catalog(db, user, limit)
    if space == "title":
        # id не обязателен: без него — самый популярный тайтл
        return await space_title(db, user, id)
    if space == "manga":
        return await space_manga(db, user)
    if space == "person":
        if not id or not id.isdigit():
            raise ApiError("bad_query", "Нужен параметр id (person_id)", 422)
        return await space_person(db, user, int(id), mode)
    if space == "colls":
        return await space_colls(db, user)
    if space == "mylist":
        return await space_mylist(db, user)
    if space == "collections":
        return await space_collections(db, user)
    if space == "collnew":
        return await space_collections(db, user, mine=True)
    if space == "schedule":
        return await space_schedule(db)
    if space == "search":
        return await space_search(db, user, q)
    if space == "notifs":
        return await space_notifs(db, user)
    if space == "profile":
        return await space_profile(db, user)
    if space == "settings":
        return await space_settings(db, user)
    return await space_plus(db, user)
