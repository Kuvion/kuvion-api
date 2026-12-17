"""Расписание AniLiberty (Anilibria): неделя Пн–Вс с кэшем в БД.

Порт механизма старой версии (main.py: _aniliberty_schedule и хелперы
_ani_day_index / _ani_time_of / _ani_row_to_item / _ani_group_week):
  • GET {base}/anime/schedule/week   — основная неделя Пн–Вс;
  • GET {base}/anime/schedule/now    — запасной формат (вчера/сегодня/завтра).
API отдаёт день недели в разных видах и выносит релиз в поле release —
парсеры старой версии пережили смену формата, переносим их как есть.

Склейка с нашим каталогом: shikimori_id релиза → ExternalId(source=shikimori),
запас — anilibria id/alias → ExternalId(source=anilibria), затем точное
совпадение нормализованного названия. Найденное → наша карточка (клик с
расписания открывает страницу тайтла, работают плееры), не найденное —
синтетическая карточка с id «anilibria:<id>».

Кэш — таблица cache_entries (см. services/cache.py). Обновляет неделю
фоновая задача schedule_sync_loop (раз в schedule_sync_hours, по
умолчанию сутки): пользовательские запросы всегда читают сохранённое
из БД мгновенно и никогда не ждут AniLiberty. Протухшую (фон не успел)
отдаём сразу + обновление фоном (stale-while-revalidate).
"""
import asyncio
import logging
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.catalog import ExternalId, Title
from app.services.cache import cache_age, cache_get, cache_set
from app.services.normalize import normalize_title, score_name

log = logging.getLogger("kuvion")

CACHE_KEY = "anilibria_schedule_v1"

_DAY_EN = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
           "friday": 4, "saturday": 5, "sunday": 6}
_DAY_RU = {"понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3,
           "пятница": 4, "суббота": 5, "воскресенье": 6}
_WEEK_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_WEEK_LABELS = ["Понедельник", "Вторник", "Среда", "Четверг",
                "Пятница", "Суббота", "Воскресенье"]


# ---------- парсеры (порт из старой версии) ----------

def _day_index(obj) -> int | None:
    """День недели (0=Пн..6=Вс) из любого представления AniLiberty:
    строка ('monday'/'понедельник'), объект {value|description|id}, число (ISO: 1=Пн)."""
    if isinstance(obj, dict):
        for k in ("value", "code", "key", "slug"):
            v = str(obj.get(k) or "").strip().lower()
            if v in _DAY_EN:
                return _DAY_EN[v]
        d = str(obj.get("description") or obj.get("name") or "").strip().lower()
        if d in _DAY_RU:
            return _DAY_RU[d]
        i = obj.get("id")
        if isinstance(i, int) and 1 <= i <= 7:
            return i - 1
    elif isinstance(obj, str):
        v = obj.strip().lower()
        if v in _DAY_EN:
            return _DAY_EN[v]
        if v in _DAY_RU:
            return _DAY_RU[v]
    elif isinstance(obj, int) and 1 <= obj <= 7:
        return obj - 1
    return None


def _time_of(*candidates) -> str:
    """'18:30' из любого вида: '18:30', '18:30:00', '2025-06-13T18:30:00Z'."""
    for c in candidates:
        if not c:
            continue
        s = str(c).strip()
        m = re.match(r"^(\d{1,2}:\d{2})", s)
        if m:
            return m.group(1)
        m = re.search(r"T(\d{2}:\d{2})", s)
        if m:
            return m.group(1)
    return ""


def _row_to_release(row) -> dict | None:
    """Строка расписания AniLiberty → плоский dict (порт _ani_row_to_item).

    Реальный формат /anime/schedule/week (проверен 2026-12-07): список строк
    {release: {...}, full_season_is_released, published_release_episode,
    next_release_episode_number}; день — release.publish_day
    {value: 1..7 (ISO), description: "Воскресенье"}; имя — release.name
    {main, english, alternative}; рейтинг — release.rating.average.
    """
    if not isinstance(row, dict):
        return None
    item = row.get("release") if isinstance(row.get("release"), dict) else row
    names = item.get("name") or item.get("names") or {}
    if isinstance(names, dict):
        main = names.get("main") or names.get("ru") or ""
        en = names.get("english") or names.get("en") or names.get("alternative") or ""
    else:
        main, en = str(names or ""), ""
    title = main or en
    if not title:
        return None
    poster_obj = item.get("poster")
    poster = ""
    if isinstance(poster_obj, dict):
        poster = poster_obj.get("preview") or poster_obj.get("src") or ""
    elif isinstance(poster_obj, str):
        poster = poster_obj
    if poster and not poster.startswith("http"):
        poster = "https://aniliberty.top" + poster
    pub_ep = row.get("published_release_episode") or {}
    mal = item.get("mal") or {}
    shikimori = item.get("shikimori") or {}
    own_rating = item.get("rating") if isinstance(item.get("rating"), dict) else {}
    return {
        "anilibria_id": str(item.get("id") or "") or None,
        "alias": item.get("alias") or item.get("code") or "",
        "shikimori_id": str(item.get("shikimori_id")
                            or shikimori.get("id") or "") or None,
        "title": main or en,
        "title_orig": en or "",
        "year": item.get("year"),
        "poster": poster,
        "description": (item.get("description") or "")[:200],
        "genres": [g.get("name") for g in (item.get("genres") or [])
                   if isinstance(g, dict) and g.get("name")],
        "episode": pub_ep.get("ordinal") if isinstance(pub_ep, dict) else None,
        "next_episode": row.get("next_release_episode_number"),
        "episodes_total": item.get("episodes_total") or item.get("episodes_ended"),
        "is_ongoing": bool(item.get("is_ongoing")),
        "season_done": bool(row.get("full_season_is_released")),
        "rating": own_rating.get("average") or mal.get("rating"),
        "rating_mal": mal.get("rating"),
        "publish_time": _time_of(row.get("publish_time"),
                                 pub_ep.get("publish_time") if isinstance(pub_ep, dict) else None,
                                 row.get("next_release_episode_at"),
                                 item.get("publish_time")),
    }


def _group_week(data) -> dict[int, list] | None:
    """Ответ /anime/schedule/week → {день(0=Пн..6=Вс): [строки]}. Понимает
    словарь по ключам дней, {days|items: [...]}, список обёрток дня или
    плоский список строк с publish_day внутри (порт _ani_group_week)."""
    if isinstance(data, dict):
        grouped = {}
        for key, val in data.items():
            idx = _day_index(key)
            if idx is None:
                continue
            if isinstance(val, list):
                grouped[idx] = val
            elif isinstance(val, dict):
                for rk in ("items", "releases", "schedule", "schedule_items", "rows"):
                    if isinstance(val.get(rk), list):
                        grouped[idx] = val[rk]
                        break
        if grouped:
            return grouped
        for list_key in ("days", "items", "data", "releases", "schedule", "week"):
            lst = data.get(list_key)
            if isinstance(lst, list):
                res = _group_week(lst)
                if res:
                    return res
        return None
    if isinstance(data, list):
        grouped = {}
        for entry in data:
            if not isinstance(entry, dict):
                continue
            day = _day_index(entry.get("day_of_week") or entry.get("day")
                             or entry.get("weekday"))
            rows = None
            for rk in ("items", "releases", "schedule", "schedule_items", "rows"):
                if isinstance(entry.get(rk), list):
                    rows = entry[rk]
                    break
            if day is not None and rows is not None:
                grouped.setdefault(day, []).extend(rows)
                continue
            rel = entry.get("release") if isinstance(entry.get("release"), dict) else entry
            day = _day_index(entry.get("day_of_week") or entry.get("day")
                             or rel.get("publish_day") or rel.get("day_of_week"))
            if day is not None:
                grouped.setdefault(day, []).append(entry)
        return grouped or None
    return None


# ---------- fetch ----------

async def _fetch_rows_with_days() -> list[tuple[int, dict]] | None:
    """[(день 0=Пн, сырая строка)] из API: /week, при неудаче — /now."""
    from app.providers.anilibria import AnilibriaProvider

    provider = AnilibriaProvider()
    try:
        try:
            data = await provider.get("/anime/schedule/week")
            grouped = _group_week(data)
        except Exception as ex:  # noqa: BLE001 — откат на /now
            log.warning("[schedule] /week не ответил (%s) — откат на /now", ex)
            grouped = None

        if grouped and any(grouped.values()):
            return [(idx, row) for idx in range(7)
                    for row in (grouped.get(idx) or [])]

        # запасной формат: вчера/сегодня/завтра на реальную дату
        try:
            now = await provider.get("/anime/schedule/now")
        except Exception as ex:  # noqa: BLE001
            log.warning("[schedule] AniLiberty недоступен: %s", ex)
            return None
        if not isinstance(now, dict):
            return None
        today = date.today()
        offsets = {"yesterday": -1, "today": 0, "tomorrow": 1}
        rows: list[tuple[int, dict]] = []
        for key, off in offsets.items():
            wd = (today.weekday() + off) % 7
            for row in (now.get(key) or []):
                rows.append((wd, row))
        return rows or None
    finally:
        await provider.close()


# ---------- сборка недели ----------

def _week_from_rows(rows: list[tuple[int, dict]]) -> dict | None:
    """[(wd, raw)] → формат старой версии: дни Пн–Вс с датами текущей недели."""
    grid: dict[int, list[dict]] = {wd: [] for wd in range(7)}
    seen: set[str] = set()
    for wd, raw in rows:
        rel = _row_to_release(raw)
        if not rel:
            continue
        key = rel["anilibria_id"] or rel["alias"] or normalize_title(rel["title"])
        if key in seen:  # дубль релиза в соседнем дне — оставляем первый
            continue
        seen.add(key)
        grid[wd].append(rel)
    if not any(grid.values()):
        return None

    today = date.today()
    monday = today - timedelta(days=today.weekday())
    days = []
    for idx in range(7):
        d = monday + timedelta(days=idx)
        days.append({
            "key": _WEEK_KEYS[idx],
            "label": _WEEK_LABELS[idx],
            "date": d.isoformat(),
            "isToday": d == today,
            "items": grid[idx],
        })

    def by_date(offset: int) -> list:
        target = (today + timedelta(days=offset)).isoformat()
        return next((d["items"] for d in days if d["date"] == target), [])

    return {
        "days": days,
        "yesterday": by_date(-1),
        "today": days[today.weekday()]["items"],
        "tomorrow": by_date(1),
    }


# ---------- склейка с каталогом ----------

async def _match_catalog(db: AsyncSession, releases: list[dict]) -> dict[str, int]:
    """{anilibria_id → наш titles.id}: shikimori → anilibria → название."""
    by_shiki: dict[str, list[str]] = {}
    by_ani: dict[str, list[str]] = {}
    names: list[tuple[str, str]] = []
    for rel in releases:
        aid = rel.get("anilibria_id")
        if not aid:
            continue
        if rel.get("shikimori_id"):
            by_shiki.setdefault(str(rel["shikimori_id"]), []).append(aid)
        by_ani.setdefault(str(rel.get("alias") or aid), []).append(aid)
        by_ani.setdefault(str(aid), []).append(aid)
        nq = normalize_title(rel.get("title") or "")
        if len(nq) >= 3:
            names.append((aid, nq))

    matched: dict[str, int] = {}
    found: set[str] = set()

    if by_shiki:
        for tid, value in (await db.execute(
            select(ExternalId.title_id, ExternalId.value)
            .where(ExternalId.source == "shikimori",
                   ExternalId.value.in_(list(by_shiki.keys())))
        )).all():
            for aid in by_shiki.get(value, []):
                if aid not in found:
                    matched[aid] = tid
                    found.add(aid)

    if by_ani:
        rest = [v for v in by_ani if v not in found]  # только не найденные
        if rest:
            for tid, value in (await db.execute(
                select(ExternalId.title_id, ExternalId.value)
                .where(ExternalId.source == "anilibria",
                       ExternalId.value.in_(rest))
            )).all():
                for aid in by_ani.get(value, []):
                    if aid not in found:
                        matched[aid] = tid
                        found.add(aid)

    # точное совпадение нормализованного названия (одно из слов блоба)
    for aid, nq in names:
        if aid in found:
            continue
        t = await db.scalar(
            select(Title).where(Title.search_blob == nq).limit(1)
        )
        if t is None:
            for cand in await db.scalars(
                select(Title).where(Title.search_blob.like(f"%{nq}%"))
                .order_by(Title.vote_count.desc()).limit(5)
            ):
                if any(score_name(nq, w) >= 100 for w in (cand.search_blob or "").split(" ")):
                    t = cand
                    break
        if t is not None:
            matched[aid] = t.id
            found.add(aid)
    return matched


def _ep_number(rel: dict):
    """Номер выходящей серии: будущая (next), иначе вышедшая."""
    return rel.get("next_episode") or rel.get("episode")


def _is_final(rel: dict) -> bool:
    if rel.get("season_done"):
        return True
    total = rel.get("episodes_total")
    next_ep = rel.get("next_episode")
    try:
        return bool(total and next_ep and int(next_ep) >= int(total))
    except (TypeError, ValueError):
        return False


def _schedule_fields(rel: dict) -> dict:
    """Поля сетки расписания из релиза AniLiberty (для любой карточки)."""
    ep = _ep_number(rel)
    return {
        "time": rel.get("publish_time") or None,
        "ep": int(ep) if ep else None,
        "fin": _is_final(rel),
        "src": "anilibria",
    }


def _synthetic_card(rel: dict) -> dict:
    """Карточка-заглушка для релиза, которого нет в каталоге.

    Форма — как карточка каталога: фронт делает t.rating.toFixed(1),
    t.genres.join('…'), открывает /title/?id=… (id «anilibria:<id>»
    резолвится через by-external, когда тайтл появится в каталоге).
    """
    rating = rel.get("rating") or rel.get("rating_mal")
    try:
        rating = round(float(rating), 1) if rating is not None else 0.0
    except (TypeError, ValueError):
        rating = 0.0
    return {
        "id": f"anilibria:{rel.get('anilibria_id') or rel.get('alias')}",
        "title": rel.get("title") or "",
        "alt": rel.get("title_orig") or "",
        "year": rel.get("year"),
        "type": "Аниме",
        "kind": "anime",
        "genres": rel.get("genres") or [],
        "country": [],
        "rating": rating,
        "poster": rel.get("poster") or None,
        "wide": None, "wideList": [],
        "isNew": False,
        "ongoing": True,
        "pop": 0, "added": None,
        "desc": rel.get("description") or "",
        "_schedule": _schedule_fields(rel),
    }


async def _apply_catalog(db: AsyncSession, week: dict) -> dict:
    """Наложить каталог на строки недели: matchedId + card (наша или заглушка)."""
    from app.modules.catalog import title_card

    releases = [rel for day in week["days"] for rel in day["items"]]
    matched = await _match_catalog(db, releases) if releases else {}
    if matched:
        rows = await db.scalars(
            select(Title).where(Title.id.in_(sorted(set(matched.values()))))
        )
        titles = {t.id: t for t in rows}
    else:
        titles = {}

    def _pick(rel: dict) -> dict:
        tid = matched.get(rel.get("anilibria_id"))
        t = titles.get(tid) if tid else None
        if t is not None:
            rel["matchedId"] = t.id
            card = title_card(t)
            card["id"] = str(t.id)
        else:
            rel["matchedId"] = None
            card = _synthetic_card(rel)
        # время/серия/финал — из релиза, даже когда карточка наша
        card["_schedule"] = _schedule_fields(rel)
        return card

    for day in week["days"]:
        for rel in day["items"]:
            rel["card"] = _pick(rel)
    # yesterday/today/tomorrow ссылаются на те же объекты — карточки уже наложены
    return week


# ---------- публичное API ----------

async def refresh_anilibria_week(db: AsyncSession) -> dict | None:
    """Принудительно собрать неделю AniLiberty и записать в кэш.

    Вызывается фоновой задачей schedule_sync_loop (раз в сутки) и при
    отсутствии сохранённых данных. None — AniLiberty недоступен."""
    rows = await _fetch_rows_with_days()
    week = _week_from_rows(rows) if rows else None
    if week is None:
        return None
    week = await _apply_catalog(db, week)
    await cache_set(db, CACHE_KEY, week)
    return week


_schedule_refresh_lock = asyncio.Lock()


def _spawn_schedule_refresh() -> None:
    """Обновить протухшую неделю в фоне — не блокировать ответ."""
    if not _schedule_refresh_lock.locked():
        asyncio.create_task(_refresh_in_background())


async def _refresh_in_background() -> None:
    from app.core.db import get_sessionmaker

    async with _schedule_refresh_lock:
        try:
            async with get_sessionmaker()() as db:
                week = await refresh_anilibria_week(db)
                if week:
                    log.info("[schedule] неделя обновлена фоном")
        except Exception as ex:  # noqa: BLE001 — фон не должен ронять воркер
            log.warning("[schedule] фоновое обновление не удалось: %s", ex)


async def schedule_sync_loop(check_interval: float = 1800) -> None:
    """Суточная синхронизация расписания (запускается в lifespan).

    Раз в check_interval (30 мин) сверяем возраст сохранённой недели;
    протухла старше schedule_sync_hours — обновляем. Так страница
    расписания никогда не ждёт обращения к AniLiberty: фоновая задача
    держит сохранённые данные свежими, а пользователи читают их из БД.
    Первый проход сразу после старта закрывает простои (ПК был выключен
    ночью — утренний посетитель получает свежую неделю мгновенно)."""
    from app.core.db import get_sessionmaker

    period = max(1, get_settings().schedule_sync_hours) * 3600
    while True:
        try:
            async with get_sessionmaker()() as db:
                age = await cache_age(db, CACHE_KEY)
                if age >= period:
                    week = await refresh_anilibria_week(db)
                    if week:
                        log.info("[schedule] неделя обновлена (возраст %.1f ч)",
                                 age / 3600)
        except Exception as ex:  # noqa: BLE001 — цикл не должен падать
            log.warning("[schedule] синхронизация не удалась: %s", ex)
        await asyncio.sleep(check_interval)


async def anilibria_week_cached(db: AsyncSession) -> dict | None:
    """Неделя AniLiberty в формате старой версии — из сохранённого кэша.

    {days: [{key,label,date,isToday,items:[release]}], yesterday, today, tomorrow};
    у каждого items[i]: поля релиза + matchedId + card (карточка каталога
    или заглушка, card._schedule = {time, ep, fin, src}).

    Обновления делает фоновая задача (schedule_sync_loop, раз в сутки):
    пользовательские запросы наружу не ходят. Записи нет совсем (первый
    запуск) — собираем сейчас; протухла (фон не успел) — отдаём старую
    сразу, обновление уходит фоном (stale-while-revalidate)."""
    cfg = get_settings()
    fresh = cfg.schedule_sync_hours * 3600
    stale = cfg.schedule_stale_days * 86400

    cached = await cache_get(db, CACHE_KEY, stale)
    if cached:
        if await cache_age(db, CACHE_KEY) > fresh:
            _spawn_schedule_refresh()   # протухла — обновим фоном
        return cached

    week = await refresh_anilibria_week(db)
    if week is not None:
        return week
    # AniLiberty лёг и сохранённых данных нет — последнее средство:
    # совсем старая запись лучше пустой страницы
    return await cache_get(db, CACHE_KEY, stale * 10)


def schedule_task_from_item(item: dict) -> dict | None:
    """Строка недели (items[i]) → item сетки расписания фронтенда {t, time, ep, fin}."""
    card = item.get("card")
    if not isinstance(card, dict):
        return None
    sched = card.get("_schedule") or {}
    clean = {k: v for k, v in card.items() if k != "_schedule"}
    return {
        "t": clean,
        "time": sched.get("time"),
        "ep": sched.get("ep"),
        "fin": sched.get("fin"),
        "src": "anilibria",
    }
