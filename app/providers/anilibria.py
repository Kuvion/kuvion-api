"""Anilibria (AniLiberty): прямой HLS-поток для собственного плеера фронта.

Актуальный API: https://aniliberty.top/api/v1 — старый api.anilibria.tv/v3
отключён (410 Gone). Ключевые эндпоинты (проверены пробником 2026-12-01):
  • GET /anime/catalog/releases?f[search]=…&limit=…&page=…  — поиск/каталог;
  • GET /anime/releases/{id}          — детали + episodes[].hls_*;
  • GET /anime/franchises/release/{id} — франшиза.
Склейка с нашим каталогом: по shikimori_id релиза, alias, франшизе.
"""
import time

from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter


def _names(raw) -> dict:
    """names бывает строкой или объектом {main, ru, en, alternative}."""
    if isinstance(raw, dict):
        return {
            "main": raw.get("main") or raw.get("ru") or "",
            "ru": raw.get("ru") or raw.get("main") or "",
            "en": raw.get("en") or "",
        }
    return {"main": str(raw or ""), "ru": str(raw or ""), "en": ""}


def _extract_hls(episode: dict) -> dict:
    """HLS серии в форме {fhd, hd, sd} — из hls_1080/720/480 или hls{fhd,hd,sd}."""
    hls = {}
    if isinstance(episode.get("hls"), dict):
        hls = episode["hls"]
    for src, dst in (("hls_1080", "fhd"), ("hls_720", "hd"), ("hls_480", "sd")):
        if episode.get(src):
            hls = {**hls, dst: episode[src]}
    return hls


class AnilibriaProvider(Provider):
    name = "anilibria"

    def __init__(self):
        cfg = get_settings()
        self.base_url = cfg.anilibria_base.rstrip("/")
        super().__init__()
        self.limiter = RateLimiter(rps=1)
        # Кэш релизов (10 минут): карта серий одного релиза нужна и
        # списку плееров тайтла, и каждому resolve серии — без кэша
        # лимитер 1 rps душит переключение серий.
        self._release_cache: dict[str, tuple[float, dict]] = {}
        self._release_ttl = 600.0

    @staticmethod
    def map_release(raw: dict) -> dict:
        """Нормализация релиза AniLiberty → плоский dict."""
        episodes_raw = raw.get("episodes") or []
        episodes = []
        for i, ep in enumerate(episodes_raw, start=1):
            if not isinstance(ep, dict):
                continue
            episodes.append({
                "number": ep.get("number") or ep.get("episode") or i,
                "name": ep.get("name") or ep.get("title") or {},
                "hls": _extract_hls(ep),
            })
        names = _names(raw.get("names"))
        return {
            "id": raw.get("id"),
            "alias": raw.get("alias") or raw.get("code"),
            "names": names,
            "ru": names["ru"] or names["main"],
            "en": names["en"],
            "season": (raw.get("season") or {}).get("value") if isinstance(raw.get("season"), dict) else raw.get("season"),
            "year": raw.get("year"),
            "shikimori_id": raw.get("shikimori_id") or (raw.get("shikimori") or {}).get("id"),
            "mal_id": raw.get("mal_id"),
            "external_player": raw.get("external_player"),
            "description": raw.get("description"),
            "poster": (raw.get("poster") or {}).get("url") if isinstance(raw.get("poster"), dict) else raw.get("poster"),
            "genres": [g.get("name") if isinstance(g, dict) else g for g in (raw.get("genres") or [])],
            "episodes_total": raw.get("episodes_total") or raw.get("episodes_ended"),
            "episodes": episodes,
            "has_hls": bool(episodes and any(e["hls"] for e in episodes)),
        }

    async def search(self, query: str, limit: int = 20, page: int = 1) -> list[dict]:
        await self.limiter.wait()
        data = await self.get("/anime/catalog/releases", params={
            "f[search]": query, "limit": limit, "page": page,
        })
        rows = data.get("data") if isinstance(data, dict) else data
        if isinstance(rows, dict):  # {items: [...], pagination: …}
            rows = rows.get("items") or rows.get("releases") or []
        return [self.map_release(r) for r in (rows or []) if isinstance(r, dict)]

    async def release(self, id_or_alias: str | int) -> dict:
        """Релиз с кэшем (10 минут): episodes[] и hls_* нужны и списку
        плееров тайтла, и resolve каждой серии."""
        key = str(id_or_alias)
        hit = self._release_cache.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < self._release_ttl:
            return hit[1]
        await self.limiter.wait()
        raw = await self.get(f"/anime/releases/{id_or_alias}")
        data = self.map_release(raw)
        self._release_cache[key] = (now, data)
        return data

    async def franchise(self, release_id: str | int) -> dict:
        """Франшиза релиза: {id, name, releases: [{id, alias, names}]}."""
        await self.limiter.wait()
        return await self.get(f"/anime/franchises/release/{release_id}")

    async def hls_for_episode(self, id_or_alias: str | int, episode: int,
                              quality: str = "hd") -> str | None:
        """Прямая ссылка .m3u8 для серии (качество fhd|hd|sd, фолбэк — любое)."""
        release = await self.release(id_or_alias)
        for ep in release["episodes"]:
            if ep["number"] == episode:
                hls = ep["hls"]
                url = hls.get(quality) or hls.get("hd") or hls.get("fhd") or hls.get("sd")
                if url and url.startswith("//"):
                    return f"https:{url}"
                return url
        return None
