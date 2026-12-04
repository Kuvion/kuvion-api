"""Модуль players (ядро): источники-плееры, озвучки, ссылки, прогресс просмотра.

Реестр = SRC_ALL фронта (kuvion.github.io /title/):
  alloha (native, fallback iframe), kodik (native, fallback iframe),
  anilibria (native, hls), veoveo/turbo/collaps/gencit/videoseed (iframe, caps).
Решение пользователя: Kodik пока встроиваем iframe (наш метод потока позже),
Anilibria шлёт прямой HLS — играем в собственном плеере фронта.
"""
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep, OptionalUser
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.players import PlayerSource, TitlePlayer, Translation, WatchProgress

router = APIRouter(tags=["players"])

# Стартовый реестр источников (приоритет: меньше — раньше в списке)
SEED_SOURCES = [
    {"id": "alloha", "name": "Alloha", "native": True, "kind": "api",
     "has_fallback": True, "priority": 10, "hue": "#22D3EE",
     "caps": {"seasons": True, "eps": True, "voice": True}},
    {"id": "kodik", "name": "Kodik", "native": True, "kind": "iframe",
     "has_fallback": True, "priority": 20, "hue": "#818CF8",
     "caps": {"seasons": True, "eps": True, "voice": True}},
    {"id": "anilibria", "name": "Anilibria", "native": True, "kind": "hls",
     "has_fallback": False, "priority": 30, "hue": None,
     "caps": {"seasons": True, "eps": True, "voice": True}},
    {"id": "veoveo", "name": "VeoVeo", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 40, "hue": "#2DD4BF",
     "caps": {"seasons": False, "eps": False, "voice": False}},
    {"id": "turbo", "name": "Turbo", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 50, "hue": "#F87171",
     "caps": {"seasons": False, "eps": False, "voice": False}},
    {"id": "collaps", "name": "Collaps", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 60, "hue": "#FB923C",
     "caps": {"seasons": True, "eps": True, "voice": False}},
    {"id": "gencit", "name": "Gencit", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 70, "hue": "#38BDF8",
     "caps": {"seasons": False, "eps": False, "voice": False}},
    {"id": "videoseed", "name": "Videoseed", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 80, "hue": "#A3E635",
     "caps": {"seasons": True, "eps": True, "voice": True}},
]


async def seed_player_sources() -> None:
    """Заполняет реестр источников при первом старте (идемпотентно)."""
    from app.core.db import get_sessionmaker

    async with get_sessionmaker()() as db:
        for src in SEED_SOURCES:
            existing = await db.get(PlayerSource, src["id"])
            if existing is None:
                db.add(PlayerSource(**src))
        await db.commit()


# ---------- доступ к внешним провайдерам (лениво, по требованию) ----------

_providers: dict[str, object] = {}


def get_player_provider(name: str):
    """Провайдер потока по имени источника (создаётся при первом обращении)."""
    if name not in _providers:
        if name == "anilibria":
            from app.providers.anilibria import AnilibriaProvider
            _providers[name] = AnilibriaProvider()
        elif name == "kodik":
            from app.providers.kodik import KodikProvider
            _providers[name] = KodikProvider()
        else:
            return None
    return _providers[name]


async def close_providers() -> None:
    for p in _providers.values():
        await p.close()
    _providers.clear()


# ---------- реестр источников ----------

@router.get("/players/sources")
async def sources(db: DbDep):
    rows = await db.scalars(
        select(PlayerSource).where(PlayerSource.enabled.is_(True)).order_by(PlayerSource.priority)
    )
    return {"items": [{
        "id": s.id, "name": s.name, "native": s.native, "kind": s.kind,
        "fallback": s.has_fallback, "hue": s.hue, "caps": s.caps,
        "priority": s.priority,
    } for s in rows]}


# ---------- источники тайтла ----------

@router.get("/titles/{title_id}/players")
async def title_players(title_id: int, db: DbDep, user: OptionalUser):
    """Что доступно по тайтлу: источники + сезоны + озвучки (для дропдаунов плеера).

    Публичный эндпоинт (OptionalUser): смотреть можно без входа —
    авторизация нужна только для сохранения прогресса просмотра.
    Ответ собирается из title_players:
      sources: [{id, name, native, kind, fallback, hue, seasons: [n], voices: [названия]}]
    """
    rows = await db.execute(
        select(TitlePlayer, PlayerSource)
        .options(selectinload(TitlePlayer.translation))
        .join(PlayerSource, PlayerSource.id == TitlePlayer.source_id)
        .where(TitlePlayer.title_id == title_id)
    )
    by_src: dict[str, dict] = {}
    for link, src in rows:
        slot = by_src.setdefault(src.id, {
            "id": src.id, "name": src.name, "native": src.native, "kind": link.kind,
            "fallback": src.has_fallback, "hue": src.hue, "caps": src.caps,
            "seasons": set(), "voices": set(),
        })
        if link.season is not None:
            slot["seasons"].add(link.season)
        if link.translation:
            slot["voices"].add(link.translation.title)
    # порядок — по приоритету из настроек (Alloha → Kodik → …)
    priority = [p.strip() for p in get_settings().player_priority.split(",")]
    items = sorted(by_src.values(), key=lambda s: priority.index(s["id"]) if s["id"] in priority else 999)
    for s in items:
        s["seasons"] = sorted(s["seasons"])
        s["voices"] = sorted(s["voices"])
    return {"items": items}


class ResolveIn(BaseModel):
    title_id: int
    source: str
    season: int | None = None
    episode: int | None = None
    voice: str | None = None  # название озвучки


@router.post("/players/resolve")
async def resolve(data: ResolveIn, db: DbDep, user: OptionalUser):
    """Ссылка для конкретной серии/озвучки: {kind: iframe|hls, url}.

    Публичный эндпоинт (OptionalUser): просмотр без входа — как на
    старом Kuvion; прогресс (PUT /players/progress/…) требует входа.
    Alloha/Kodik: пока iframe (наш сбор потока — следующим этапом).
    Anilibria: url в title_players может быть alias/id релиза — тогда HLS
    серии запрашивается у провайдера на лету (кэшировать будем позже).
    """
    rows = await db.scalars(
        select(TitlePlayer)
        .options(selectinload(TitlePlayer.translation))
        .where(
            TitlePlayer.title_id == data.title_id,
            TitlePlayer.source_id == data.source,
            TitlePlayer.season == data.season if data.season is not None else TitlePlayer.season.is_(None),
        )
    )
    candidates = [r for r in rows]
    if data.episode is not None:
        exact = [r for r in candidates if r.episode == data.episode] or \
                [r for r in candidates if r.episode is None]
        candidates = exact
    if data.voice:
        with_voice = [r for r in candidates if r.translation and r.translation.title == data.voice]
        candidates = with_voice or candidates
    if not candidates:
        raise ApiError("not_found", "У этого плеера нет такой серии", 404)
    link = sorted(candidates, key=lambda r: (r.episode is None, r.episode or 0))[0]
    if not link.url:
        raise ApiError("no_stream", "Поток ещё не настроен для этого источника", 501)

    url = link.url
    # Anilibria: в url лежит alias/id релиза — получаем .m3u8 нужной серии
    if link.kind == "hls" and ".m3u8" not in url:
        provider = get_player_provider("anilibria")
        if provider is None:
            raise ApiError("no_stream", "Провайдер Anilibria недоступен", 503)
        episode = data.episode or 1
        m3u8 = await provider.hls_for_episode(url, episode)
        if not m3u8:
            raise ApiError("not_found", f"Серия {episode} не найдена у Anilibria", 404)
        url = m3u8

    return {"kind": link.kind, "url": url,
            "voice": link.translation.title if link.translation else None}


@router.get("/players/anilibria/{release_id}/{episode}")
async def anilibria_episode(release_id: str, episode: int, quality: str = "hd",
                            user: CurrentUser = None, db: DbDep = None):
    """Прямой HLS (.m3u8) серии у Anilibria — для собственного плеера фронта.
    release_id — id или alias релиза (то, что хранится в title_players.url)."""
    provider = get_player_provider("anilibria")
    if provider is None:
        raise ApiError("no_stream", "Провайдер Anilibria недоступен", 503)
    if quality not in ("fhd", "hd", "sd"):
        quality = "hd"
    m3u8 = await provider.hls_for_episode(release_id, episode, quality)
    if not m3u8:
        raise ApiError("not_found", f"Серия {episode} не найдена", 404)
    return {"kind": "hls", "url": m3u8, "quality": quality}


# ---------- прогресс просмотра ----------

class ProgressIn(BaseModel):
    source: str | None = None
    season: int | None = None
    episode: int | None = None
    voice: str | None = None
    pct: float = 0.0  # 0..1


@router.get("/players/progress/{title_id}")
async def get_progress(title_id: int, user: CurrentUser, db: DbDep):
    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if not row:
        return None
    return {"src": row.source_id, "season": row.season, "ep": row.episode,
            "voice": row.voice, "pct": round(row.position_pct, 3)}


@router.put("/players/progress/{title_id}")
async def put_progress(title_id: int, data: ProgressIn, user: CurrentUser, db: DbDep):
    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if row is None:
        row = WatchProgress(user_id=user.id, title_id=title_id)
        db.add(row)
    row.source_id = data.source
    row.season = data.season
    row.episode = data.episode
    row.voice = data.voice
    row.position_pct = max(0.0, min(1.0, data.pct))
    await db.commit()
    return {"ok": True}
