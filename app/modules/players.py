"""Модуль players (ядро): источники-плееры, озвучки, ссылки, прогресс просмотра.

Правило (решение владельца): ВСЕ плееры встраиваются своим iframe,
кроме Anilibria — её прямой HLS играет собственный плеер сайта.

Kinobox — НЕ плеер, а агрегатор: по ID Кинопоиска/IMDb тайтла его API
отдаёт список встроенных внешних плееров (Alloha, VeoVeo, Turbo,
Collaps, ...). Каждый из них попадает в список выбора плеера
отдельным пунктом и встраивается своим iframe (озвучки агрегатора
превращаются в пункты дропдауна «Озвучка»). Источник, найденный у
Kinobox, заменяет одноимённую строку из title_players — ссылки
агрегатора токенизированы и всегда свежие.
"""
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote, urljoin, urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, desc, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep, OptionalUser
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.catalog import ExternalId, Season, Title
from app.models.players import PlayerSource, TitlePlayer, Translation, WatchProgress
from app.models.social import WatchHistory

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
    global _hls_client
    for p in _providers.values():
        await p.close()
    _providers.clear()
    if _hls_client is not None:
        await _hls_client.aclose()
        _hls_client = None


# ---------- HLS-прокси Anilibria ----------

# CDN Anilibria разнобои зеркал: cache-rfn.libria.fun закрывает чужие Origin
# (на запрос с заголовком Origin: https://kuvion.github.io отвечает 503),
# а cache.libria.fun те же пути отдаёт с Access-Control-Allow-Origin.
# Поэтому, когда зеркало дружит к чужому Origin, видео идёт НАПРЯМУЮ в
# браузер (CDN → устройство), а через API — только крошечный .m3u8.
# Это разгружает домашний сервер: он не гоняет через себя мегабайты видео.
# Если зеркало с чужим Origin не дружит — автоматический фолбэк: плейлист
# и сегменты через наш прокси (как img-proxy в старой версии).

_HLS_HOSTS = ("libria.fun", "alibria.ru", "aniliberty.top")

# Зеркало, закрывающее чужие Origin → зеркало-близнец с теми же путями,
# но с CORS (Access-Control-Allow-Origin). Если близнец тоже закрыт —
# работает обычный прокси-фолбэк.
_HLS_DIRECT_TWIN = {"cache-rfn.libria.fun": "cache.libria.fun"}

_hls_client: httpx.AsyncClient | None = None

# Проверенный вердикт «браузер с этим Origin скачает с этого хоста напрямую»
# → (момент проверки, ок ли). Кэш живёт 10 минут: одна дешёвая проба
# bytes=0-255 на пару (хост, Origin), а не на каждый запрос.
_direct_cache: dict[tuple[str, str], tuple[float, bool]] = {}
_DIRECT_TTL = 600.0


def hls_http() -> httpx.AsyncClient:
    """Клиент прокси. Без RateLimiter: сегменты идут со скоростью видео,
    и это не API Anilibria, а её CDN."""
    global _hls_client
    if _hls_client is None or _hls_client.is_closed:
        _hls_client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": "Kuvion/0.1 (hls-proxy)"},
            follow_redirects=True,
        )
    return _hls_client


def _hls_host_allowed(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in _HLS_HOSTS)


def _proxied(request: Request, abs_url: str) -> str:
    """Ссылка через прокси: <api>/players/hls?url=<абсолютный URL>."""
    return f"{request.url_for('hls_proxy')}?url={quote(abs_url, safe='')}"


def _swap_host(url: str, new_host: str) -> str:
    """Тот же URL на другом хосте (зеркала CDN хранят одни и те же пути)."""
    return urlparse(url)._replace(netloc=new_host).geturl()


async def _direct_ok(url: str, origin: str | None) -> bool:
    """Сможет ли браузер (Origin) скачать url напрямую с CDN.

    Проба — GET bytes=0-255 с заголовком Origin, как это сделает hls.js.
    Нужен и Access-Control-Allow-Origin в ответе: без него hls.js не
    прочитает тело. Результат кэшируется на пару (хост, Origin).
    """
    if not origin:
        return False
    host = (urlparse(url).hostname or "").lower()
    now = time.monotonic()
    hit = _direct_cache.get((host, origin))
    if hit is not None and now - hit[0] < _DIRECT_TTL:
        return hit[1]
    ok = False
    try:
        probe = hls_http().build_request(
            "GET", url, headers={"Origin": origin, "Range": "bytes=0-255"})
        r = await hls_http().send(probe)
        ok = r.status_code in (200, 206) and \
            bool(r.headers.get("access-control-allow-origin"))
    except httpx.HTTPError:
        ok = False
    _direct_cache[(host, origin)] = (now, ok)
    return ok


async def _m3u8_for_browser(request: Request, m3u8: str) -> str:
    """Ссылка на плейлист для браузера: напрямую с CDN, если этот Origin
    пускают (или пускают на зеркало-близнеце) — тогда видео вообще не идёт
    через наш сервер. Иначе — через прокси.
    """
    origin = request.headers.get("origin")
    if origin:
        if await _direct_ok(m3u8, origin):
            return m3u8
        twin = _HLS_DIRECT_TWIN.get((urlparse(m3u8).hostname or "").lower())
        if twin and await _direct_ok(_swap_host(m3u8, twin), origin):
            return _swap_host(m3u8, twin)
    return f"{request.url_for('hls_proxy_m3u8')}?url={quote(m3u8, safe='')}"


# URI="…" у ключей/карт/альтернативных дорожек (#EXT-X-KEY, #EXT-X-MAP, …)
_URI_ATTR_RE = re.compile(r'(#EXT-[A-Z0-9-]+:.*?URI)="([^"]+)"')


def _rewrite_playlist(request: Request, text: str, playlist_url: str,
                      direct_host: str | None = None) -> str:
    """Плейлист с переписанными ссылками; относительные — абсолютными.

    direct_host=None — всё через наш прокси (зеркало CDN закрыло Origin).
    direct_host="cache.libria.fun" — сегменты и вложенные плейлисты
    НАПРЯМУЮ с CDN-зеркала с CORS (хост подменяется на direct_host),
    видео не проходит через наш сервер. URI ключей/карт (#EXT-X-KEY, …)
    в обоих режимах — через прокси: это байты, а не мегабайты, зато
    гарантированно работает с любым Origin.
    """
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            out.append(line)
            continue
        if s.startswith("#"):
            m = _URI_ATTR_RE.match(s)
            if m:
                line = (f'{m.group(1)}="'
                        f'{_proxied(request, urljoin(playlist_url, m.group(2).strip()))}"')
            out.append(line)
        elif direct_host:
            abs_url = urljoin(playlist_url, s)
            if (urlparse(abs_url).hostname or "").lower() != direct_host:
                abs_url = _swap_host(abs_url, direct_host)
            out.append(abs_url)
        else:
            out.append(_proxied(request, urljoin(playlist_url, s)))
    return "\n".join(out) + "\n"


async def _hls_proxy_response(request: Request, url: str) -> Response:
    """Ответ прокси: плейлист — с переписанными ссылками, сегмент —
    стримим как есть (Range проксируем, чтобы перемотка не качала лишнего)."""
    if not _hls_host_allowed(url):
        raise ApiError("forbidden", "Прокси разрешён только для потоков Anilibria", 403)
    headers = {}
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]
    try:
        upstream = await hls_http().send(
            hls_http().build_request("GET", url, headers=headers), stream=True
        )
    except httpx.HTTPError as ex:
        raise ApiError("no_stream", f"CDN Anilibria не отвечает: {ex}", 502)

    try:
        ct = (upstream.headers.get("content-type") or "").lower()
        is_playlist = "mpegurl" in ct or url.split("?")[0].endswith(".m3u8")
        if upstream.status_code == 200 and is_playlist:
            text = (await upstream.aread()).decode("utf-8", errors="replace")
            await upstream.aclose()
            # Могут ли сегменты идти напрямую в браузер (мимо нас)?
            # Пробуем хост плейлиста, затем его зеркало-близнец с CORS.
            direct_host = None
            origin = request.headers.get("origin")
            if origin:
                first = next((l.strip() for l in text.splitlines()
                              if l.strip() and not l.strip().startswith("#")), None)
                if first:
                    abs_first = urljoin(url, first)
                    seg_host = (urlparse(abs_first).hostname or "").lower()
                    if await _direct_ok(abs_first, origin):
                        direct_host = seg_host
                    else:
                        twin = _HLS_DIRECT_TWIN.get(seg_host)
                        if twin and await _direct_ok(
                                _swap_host(abs_first, twin), origin):
                            direct_host = twin
            return Response(
                content=_rewrite_playlist(request, text, url, direct_host),
                media_type="application/vnd.apple.mpegurl",
            )
        if upstream.status_code >= 400:
            body = await upstream.aread()
            await upstream.aclose()
            return Response(content=body, status_code=upstream.status_code,
                            media_type=ct or "text/plain")

        passthrough = {h: upstream.headers[h] for h in (
            "content-range", "accept-ranges", "etag", "last-modified",
            "cache-control") if h in upstream.headers}

        async def _stream():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(_stream(), status_code=upstream.status_code,
                                  media_type=ct or "video/mp2t",
                                  headers=passthrough)
    except httpx.HTTPError as ex:
        await upstream.aclose()
        raise ApiError("no_stream", f"CDN Anilibria: {ex}", 502)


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

async def _title_ext_ids(db, title_id: int) -> dict[str, str]:
    """Внешние ID тайтла для агрегаторов: kinopoisk / imdb (строками)."""
    rows = await db.scalars(
        select(ExternalId).where(
            ExternalId.title_id == title_id,
            ExternalId.source.in_(("kinopoisk", "imdb")),
        )
    )
    ext = {e.source: str(e.value).strip() for e in rows}
    ext = {k: v for k, v in ext.items() if v}
    return ext


async def _kinobox_players(db, title_id: int) -> list[dict]:
    """Плееры тайтла из Kinobox: по ID Кинопоиска, при его отсутствии — IMDb.

    Возвращает [{type, iframeUrl, translations[]}]. Ошибки зеркала
    проглатываются провайдером (пустой список, короткий кэш).
    """
    if not get_settings().kinobox_enabled:
        return []
    ext = await _title_ext_ids(db, title_id)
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
         плееры (Alloha, VeoVeo, Turbo, Collaps, ...) с озвучками;
         каждый — отдельный пункт списка, встраивается своим iframe.
    В ответе ещё extIds (kinopoisk/imdb) и метка kb у агрегаторных
    источников: если сервер не смог собрать список Kinobox (зеркала
    молчат с сети сервера), фронт по этим данным ходит к зеркалам
    НАПРЯМУЮ из браузера — как в старой версии сайта.
    Anilibria (kind=hls): ссылка в title_players одна на весь релиз
    (season=NULL, url = id/alias релиза) — карту серий берём у самого
    релиза: seasons + episodes {сезон: число серий} (кэш 10 мин),
    по ней фронт строит полосу серий и переключает их в нашем плеере.
    """
    rows = (await db.execute(
        select(TitlePlayer, PlayerSource)
        .options(selectinload(TitlePlayer.translation))
        .join(PlayerSource, PlayerSource.id == TitlePlayer.source_id)
        .where(TitlePlayer.title_id == title_id)
    )).all()
    by_src: dict[str, dict] = {}
    hls_link: dict[str, tuple[str, int | None]] = {}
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
        if link.kind == "hls" and link.url and src.id not in hls_link:
            hls_link[src.id] = (link.url, link.season)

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
            "kb": True,   # источник собран агрегатором (для фолбэка фронта)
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

    # Anilibria (kind=hls): сезон и число серий — у самого релиза;
    # номер сезона, если у ссылки его нет, — из Seasons тайтла (или 1)
    if hls_link:
        title_seasons = {s.number: (s.episode_count or 0) for s in await db.scalars(
            select(Season).where(Season.title_id == title_id))}
        provider = get_player_provider("anilibria")
        for s in items:
            if s["kind"] != "hls" or s["id"] not in hls_link:
                continue
            alias, link_season = hls_link[s["id"]]
            s_num = link_season if link_season is not None else (
                min(title_seasons) if title_seasons else 1)
            n_eps = 0
            if provider is not None and alias and ".m3u8" not in alias:
                try:
                    release = await provider.release(alias)
                    n_eps = len(release.get("episodes") or []) \
                        or int(release.get("episodes_total") or 0)
                except Exception:
                    n_eps = 0   # API Anilibria недоступен — карта серий недоступна
            s["seasons"] = sorted(set(s["seasons"]) | {s_num})
            if n_eps > 0:
                s["episodes"] = {str(s_num): int(n_eps)}
    # внешние ID — фронт по ним делает браузерный фолбэк к зеркалам
    # агрегатора, когда сервер не смог собрать список (все зеркала
    # молчали с сети сервера, а у тайтла ID Кинопоиска есть)
    return {"items": items, "extIds": await _title_ext_ids(db, title_id)}


class ResolveIn(BaseModel):
    title_id: int
    source: str
    season: int | None = None
    episode: int | None = None
    voice: str | None = None  # название озвучки
    quality: str | None = None  # fhd | hd | sd (Anilibria; пусто = hd)


@router.post("/players/resolve")
async def resolve(data: ResolveIn, request: Request, db: DbDep, user: OptionalUser):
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
    rows = list(await db.scalars(
        select(TitlePlayer)
        .options(selectinload(TitlePlayer.translation))
        .where(
            TitlePlayer.title_id == data.title_id,
            TitlePlayer.source_id == data.source,
        )
    ))
    if data.season is not None:
        candidates = [r for r in rows if r.season == data.season]
        if not candidates:
            # у Anilibria ссылка одна на весь релиз (season=NULL):
            # серию выбирает episode, сезон — карта серий фронта
            candidates = [r for r in rows if r.season is None and r.kind == "hls"]
    else:
        candidates = [r for r in rows if r.season is None]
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
    # и отдаём браузеру прямую ссылку CDN, если его Origin пускают
    # (видео не проходит через наш сервер). Иначе — наш прокси: CDN
    # некоторых зеркал отвечает 503 на чужой Origin, и hls.js на домене
    # фронта напрямую плейлист не скачает. Оба варианта заканчиваются
    # на .m3u8 — по этому признаку фронт включает собственный плеер с
    # hls.js (kind=hls).
    if link.kind == "hls":
        provider = get_player_provider("anilibria")
        if provider is None:
            raise ApiError("no_stream", "Провайдер Anilibria недоступен", 503)
        episode = data.episode or 1
        quality = (data.quality or "hd").lower()
        if quality not in ("fhd", "hd", "sd"):
            quality = "hd"
        if ".m3u8" not in url:
            m3u8 = await provider.hls_for_episode(url, episode, quality)
            if not m3u8:
                raise ApiError("not_found", f"Серия {episode} не найдена у Anilibria", 404)
            url = m3u8
        url = await _m3u8_for_browser(request, url)

    return {"kind": link.kind, "url": url,
            "quality": data.quality or None,
            "voice": link.translation.title if link.translation else None}


@router.get("/players/hls")
async def hls_proxy(request: Request, url: str, user: OptionalUser):
    """Сегмент/плейлист CDN Anilibria через прокси (для hls.js)."""
    return await _hls_proxy_response(request, url)


@router.get("/players/hls.m3u8")
async def hls_proxy_m3u8(request: Request, url: str, user: OptionalUser):
    """То же, но путь заканчивается на .m3u8 — фронт по этому признаку
    понимает, что ссылку надо играть в собственном плеере с hls.js."""
    return await _hls_proxy_response(request, url)


@router.get("/players/anilibria/stream.m3u8")
async def anilibria_stream(request: Request, release: str, episode: int = 1,
                           quality: str = "hd", user: OptionalUser = None):
    """Плейлист серии Anilibria через прокси — точка входа для hls.js.
    release — id или alias релиза (то, что хранится в title_players.url)."""
    provider = get_player_provider("anilibria")
    if provider is None:
        raise ApiError("no_stream", "Провайдер Anilibria недоступен", 503)
    if quality not in ("fhd", "hd", "sd"):
        quality = "hd"
    m3u8 = await provider.hls_for_episode(release, episode, quality)
    if not m3u8:
        raise ApiError("not_found", f"Серия {episode} не найдена", 404)
    return await _hls_proxy_response(request, m3u8)


@router.get("/players/anilibria/{release_id}/{episode}")
async def anilibria_episode(request: Request, release_id: str, episode: int, quality: str = "hd",
                            user: OptionalUser = None, db: DbDep = None):
    """Прямой HLS (.m3u8) серии у Anilibria — для собственного плеера фронта.
    release_id — id или alias релиза (то, что хранится в title_players.url).
    Ссылка — прямая с CDN, если Origin пускают, иначе через прокси."""
    provider = get_player_provider("anilibria")
    if provider is None:
        raise ApiError("no_stream", "Провайдер Anilibria недоступен", 503)
    if quality not in ("fhd", "hd", "sd"):
        quality = "hd"
    m3u8 = await provider.hls_for_episode(release_id, episode, quality)
    if not m3u8:
        raise ApiError("not_found", f"Серия {episode} не найдена", 404)
    return {"kind": "hls",
            "url": await _m3u8_for_browser(request, m3u8),
            "quality": quality}


# ---------- прогресс просмотра ----------

class ProgressIn(BaseModel):
    source: str | None = None
    season: int | None = None
    episode: int | None = None
    voice: str | None = None
    pct: float | None = None        # 0..1; фолбэк, если время не известно
    time: float | None = None       # сек — позиция от самого плеера
    duration: float | None = None   # сек — длительность серии/фильма


@router.get("/players/progress/{title_id}")
async def get_progress(title_id: int, user: CurrentUser, db: DbDep):
    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if not row:
        return None
    return {"src": row.source_id, "season": row.season, "ep": row.episode,
            "voice": row.voice, "pct": round(row.position_pct, 3),
            "time": row.time, "duration": row.duration}


async def _prune_watch_history(db, user_id: int) -> None:
    """Не больше watch_history_max записей — самые старые вытесняем.

    Тай-брейк по title_id: у записей, сделанных в одну секунду
    (совпадает updated_at), порядок всё равно детерминирован."""
    keep = get_settings().watch_history_max
    stale = (await db.execute(
        select(WatchProgress.title_id)
        .where(WatchProgress.user_id == user_id)
        .order_by(desc(WatchProgress.updated_at), desc(WatchProgress.title_id))
        .offset(keep)
    )).scalars().all()
    if stale:
        await db.execute(delete(WatchProgress).where(
            WatchProgress.user_id == user_id,
            WatchProgress.title_id.in_(stale)))
        await db.commit()


async def _touch_history(db, user_id: int, title_id: int) -> None:
    """«История»: тайтл, который начали смотреть, попадает в последние
    ~watch_history_max записей пользователя.

    Отдельна от WatchProgress: здесь нет «досмотрел — убрать» (даже
    полностью просмотренный фильм остаётся в истории), лимит — тем же
    механизмом вытеснения самых старых. Дата обновляется при каждом
    новом просмотре — тайтл поднимается наверх страницы «История»."""
    row = await db.get(WatchHistory, {"user_id": user_id, "title_id": title_id})
    if row is None:
        db.add(WatchHistory(user_id=user_id, title_id=title_id))
    else:
        row.updated_at = datetime.now(timezone.utc)
    await db.flush()
    keep = get_settings().watch_history_max
    stale = (await db.execute(
        select(WatchHistory.title_id)
        .where(WatchHistory.user_id == user_id)
        .order_by(desc(WatchHistory.updated_at), desc(WatchHistory.title_id))
        .offset(keep)
    )).scalars().all()
    if stale:
        await db.execute(delete(WatchHistory).where(
            WatchHistory.user_id == user_id,
            WatchHistory.title_id.in_(stale)))


@router.put("/players/progress/{title_id}")
async def put_progress(title_id: int, data: ProgressIn, user: CurrentUser, db: DbDep):
    """Сохранить позицию просмотра — ряд «Продолжить просмотр» на главной.

    Позицию сообщают сами плееры: наш <video> (Anilibria/HLS) и alloha
    (postMessage-события timeupdate) шлют время в секундах; по нему же
    страница тайтла возобновляет просмотр. Если время неизвестно (тихий
    iframe-плеер без API), страница присылает pct=None и time=None:
    обновляем источник/сезон/серию, уже сохранённую позицию не трогаем.

    Фильм, досмотренный почти до конца (pct ≥ 0.97), из «продолжить»
    убираем: продолжать нечего. Сериалы/аниме остаются — следующий
    сезон/повтор продолжаются. История просмотров (watch_history) при
    этом фиксируется в любом случае — просмотр состоялся.
    """
    title = await db.get(Title, title_id)
    if title is None:
        raise ApiError("not_found", "Тайтл не найден", 404)

    # «посмотрел хоть сколько-то» — тайтл уходит в историю
    await _touch_history(db, user.id, title_id)

    # позиция в процентах: время точнее (сообщает плеер), pct — фолбэк
    pct = data.pct
    if data.time is not None and data.duration and data.duration > 0:
        pct = data.time / data.duration
        pct = max(0.0, min(1.0, pct))

    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if pct is not None and title.kind == "film" and pct >= 0.97:
        if row is not None:
            await db.delete(row)
        await db.commit()
        return {"ok": True, "removed": True}

    if row is None:
        row = WatchProgress(user_id=user.id, title_id=title_id)
        db.add(row)
    row.source_id = data.source
    row.season = data.season
    row.episode = data.episode
    row.voice = data.voice
    if pct is None:
        # позиция неизвестна — не затираем уже записанную
        if row.position_pct is None:
            row.position_pct = 0.0
    else:
        row.position_pct = max(0.0, min(1.0, pct))
    if data.time is not None and data.time > 0:
        row.time = data.time
    if data.duration is not None and data.duration > 0:
        row.duration = data.duration
    await db.commit()
    await _prune_watch_history(db, user.id)
    return {"ok": True}


@router.delete("/players/progress/{title_id}")
async def delete_progress(title_id: int, user: CurrentUser, db: DbDep):
    """Убрать тайтл из «Продолжить просмотр» (крестик на карточке)."""
    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if row is not None:
        await db.delete(row)
        await db.commit()
    return {"ok": True}
