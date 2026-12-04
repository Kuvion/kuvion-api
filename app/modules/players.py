"""Модуль players (ядро): источники-плееры, озвучки, ссылки, прогресс просмотра.

Правило (решение владельца): ВСЕ плееры встраиваются своим iframe,
кроме Anilibria — её прямой HLS играет собственный плеер сайта.

Kinobox — НЕ плеер, а агрегатор: по ID Кинопоиска/IMDb тайтла его API
отдаёт список встроенных внешних плееров (Alloha, Veoveo, Turbo,
Collaps, ...). Каждый из них попадает в список выбора плеера
отдельным пунктом и встраивается своим iframe (озвучки агрегатора
превращаются в пункты дропдауна «Озвучка»). Источник, найденный у
Kinobox, заменяет одноимённую строку из title_players — ссылки
агрегатора токенизированы и всегда свежие.
"""
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep, OptionalUser
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.catalog import ExternalId
from app.models.players import PlayerSource, TitlePlayer, Translation, WatchProgress

router = APIRouter(tags=["players"])

# Стартовый реестр источников (приоритет: меньше — раньше в списке).
# Правило: все — iframe; anilibria — наш плеер (kind=hls).
# kinobox здесь нет и не должно быть: это агрегатор, а не плеер —
# его встроенные плееры приходят в списке тайтла динамически.
SEED_SOURCES = [
    {"id": "alloha", "name": "Alloha", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 10, "hue": "#22D3EE",
     "caps": {"seasons": True, "eps": True, "voice": True}},
    {"id": "kodik", "name": "Kodik", "native": False, "kind": "iframe",
     "has_fallback": False, "priority": 20, "hue": "#818CF8",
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

# Поля реестра, которые поддерживаются актуальными при каждом старте
# (правило «все iframe кроме anilibria» должно доезжать до готовой базы)
_MUTABLE_SOURCE_FIELDS = ("name", "native", "kind", "has_fallback", "priority", "hue", "caps")


async def seed_player_sources() -> None:
    """Заполняет/обновляет реестр источников при старте (идемпотентно)."""
    from app.core.db import get_sessionmaker

    async with get_sessionmaker()() as db:
        for src in SEED_SOURCES:
            existing = await db.get(PlayerSource, src["id"])
            if existing is None:
                db.add(PlayerSource(**src))
            else:
                changed = False
                for field in _MUTABLE_SOURCE_FIELDS:
                    if field in src and getattr(existing, field) != src[field]:
                        setattr(existing, field, src[field])
                        changed = True
                if changed:
                    existing.enabled = True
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
        elif name == "kinobox":
            from app.providers.kinobox import KinoboxProvider
            _providers[name] = KinoboxProvider()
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


# ---------- агрегатор Kinobox ----------

async def _kinobox_players(db, title_id: int) -> list[dict]:
    """Плееры тайтла из Kinobox: по ID Кинопоиска, при его отсутствии — IMDb.

    Возвращает [{type, iframeUrl, translations[]}]. Ошибки зеркала
    проглатываются провайдером (пустой список, короткий кэш).
    """
    if not get_settings().kinobox_enabled:
        return []
    rows = await db.scalars(
        select(ExternalId).where(
            ExternalId.title_id == title_id,
            ExternalId.source.in_(("kinopoisk", "imdb")),
        )
    )
    ext = {e.source: str(e.value).strip() for e in rows}
    if not ext:
        return []
    provider = get_player_provider("kinobox")
    if provider is None:
        return []
    return await provider.players_for(ext.get("kinopoisk"), ext.get("imdb"))


# ---------- источники тайтла ----------

@router.get("/titles/{title_id}/players")
async def title_players(title_id: int, db: DbDep, user: OptionalUser):
    """Что доступно по тайтлу: источники + сезоны + озвучки (для дропдаунов плеера).

    Публичный эндпоинт (OptionalUser): смотреть можно без входа —
    авторизация нужна только для сохранения прогресса просмотра.
    Список собирается из двух мест:
      1. title_players — ссылки, сохранённые в базе (миграция старого
         каталога: kodik/anilibria);
      2. агрегатор Kinobox — по ID Кинопоиска/IMDb отдаёт встроенные
         плееры (Alloha, Veoveo, Turbo, Collaps, ...) с озвучками;
         каждый — отдельный пункт списка, встраивается своим iframe.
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

    # Kinobox — агрегатор: его встроенные плееры становятся источниками
    # тайтла. Одноимённая строка из title_players заменяется (ссылка
    # агрегатора свежее), озвучки — в дропдаун «Озвучка».
    kb_players = await _kinobox_players(db, title_id)
    for p in kb_players:
        sid = (p["type"] or "").lower()
        if not sid:
            continue
        voices = sorted({t["name"] for t in p["translations"]})
        by_src[sid] = {
            "id": sid, "name": p["type"], "native": False, "kind": "iframe",
            "fallback": False, "hue": (by_src.get(sid) or {}).get("hue"),
            "caps": {"seasons": False, "eps": False, "voice": bool(voices)},
            "seasons": set(), "voices": set(voices),
        }

    # порядок — по приоритету из настроек (Alloha → Kodik → …);
    # неизвестные агрегатору плееры — в конце по алфавиту
    priority = [p.strip() for p in get_settings().player_priority.split(",")]
    items = sorted(
        by_src.values(),
        key=lambda s: priority.index(s["id"]) if s["id"] in priority else 999,
    )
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
    quality: str | None = None  # fhd | hd | sd (Anilibria; пусто = hd)


@router.post("/players/resolve")
async def resolve(data: ResolveIn, db: DbDep, user: OptionalUser):
    """Ссылка для конкретной серии/озвучки: {kind: iframe|hls, url}.

    Публичный эндпоинт (OptionalUser): просмотр без входа — как на
    старом Kuvion; прогресс (PUT /players/progress/…) требует входа.
    • iframe — у всех внешних плееров, включая встроенные плееры
       Kinobox (озвучка выбирается переводом агрегатора);
    • hls — Anilibria: url может быть alias/id релиза, тогда .m3u8 серии
      запрашивается у провайдера (quality: fhd|hd|sd).
    """
    # 1) встроенные плееры Kinobox: ссылка агрегатора + перевод-озвучка
    kb_players = await _kinobox_players(db, data.title_id)
    for p in kb_players:
        if (p["type"] or "").lower() == (data.source or "").strip().lower():
            url = p["iframeUrl"]
            voice = None
            if data.voice:
                tr = next((t for t in p["translations"] if t["name"] == data.voice), None)
                if tr is not None:
                    url, voice = tr["iframeUrl"], tr["name"]
            return {"kind": "iframe", "url": url,
                    "quality": data.quality or None,
                    "voice": voice, "kinobox": True}

    # 2) ссылки из базы (миграция: kodik-iframe, anilibria-hls)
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
        quality = (data.quality or "hd").lower()
        if quality not in ("fhd", "hd", "sd"):
            quality = "hd"
        m3u8 = await provider.hls_for_episode(url, episode, quality)
        if not m3u8:
            raise ApiError("not_found", f"Серия {episode} не найдена у Anilibria", 404)
        url = m3u8

    return {"kind": link.kind, "url": url,
            "quality": data.quality or None,
            "voice": link.translation.title if link.translation else None}


@router.get("/players/anilibria/{release_id}/{episode}")
async def anilibria_episode(release_id: str, episode: int, quality: str = "hd",
                            user: OptionalUser = None, db: DbDep = None):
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
