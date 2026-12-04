"""Kinobox — агрегатор внешних плееров (не плеер сам по себе).

Зеркало API (по умолчанию fbphdplay.top):
  GET {base}/api/players?kinopoisk=<kp_id>  — плееры по ID Кинопоиска
  GET {base}/api/players?imdb=<imdb_id>     — то же по IMDb ID

Ответ: {"data": [
    {"type": "Alloha", "iframeUrl": "https://…",
     "translations": [{"id": 87, "name": "Профессиональный многоголосый",
                       "quality": "BDRip", "iframeUrl": "https://…"}]},
    …
]}
«type» — имя встроенного плеера агрегатора (Alloha, Veoveo, Turbo,
Collaps, …): каждый встраивается своим iframe и в списке выбора плеера
на странице тайтла — отдельный пункт. Балансировщики, не отдающие
iframeUrl, тайтла не имеют и отбрасываются.

Ответы кэшируются в памяти (TTL из настроек, по умолчанию 30 минут):
токены в ссылках долгоживущие, а зеркало не любит частые запросы.
При недоступности зеркала ошибка не пробрасывается — возвращается
пустой список, закэшированный на короткий срок (60 секунд), чтобы
не «замораживать» пустоту надолго.
"""
import time

from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter


class KinoboxProvider(Provider):
    name = "kinobox"

    def __init__(self):
        cfg = get_settings()
        self.base_url = cfg.kinobox_base.rstrip("/")
        super().__init__()
        self.limiter = RateLimiter(rps=1)
        # ключ фильтра → (момент истечения кэша, список плееров)
        self._cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}

    @staticmethod
    def _parse(data) -> list[dict]:
        rows = data.get("data") if isinstance(data, dict) else None
        players: list[dict] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            url = (row.get("iframeUrl") or "").strip()
            if not url:
                continue  # у этого плеера нет тайтла
            translations = []
            for tr in (row.get("translations") or []):
                if not isinstance(tr, dict):
                    continue
                tr_url = (tr.get("iframeUrl") or "").strip()
                tr_name = (tr.get("name") or "").strip()
                if tr_url and tr_name:
                    translations.append({
                        "id": tr.get("id"),
                        "name": tr_name,
                        "quality": tr.get("quality"),
                        "iframeUrl": tr_url,
                    })
            players.append({
                "type": (row.get("type") or "").strip(),
                "iframeUrl": url,
                "translations": translations,
            })
        return players

    async def players_for(self, kinopoisk: str | None = None,
                          imdb: str | None = None) -> list[dict]:
        """Плееры тайтла по ID Кинопоиска (или IMDb): только доступные."""
        kinopoisk = (kinopoisk or "").strip()
        imdb = (imdb or "").strip()
        key = ("kp", kinopoisk) if kinopoisk else ("imdb", imdb)
        if not key[1]:
            return []
        cfg = get_settings()
        now = time.monotonic()
        hit = self._cache.get(key)
        if hit and now < hit[0]:
            return hit[1]
        await self.limiter.wait()
        params = {"kinopoisk": kinopoisk} if kinopoisk else {"imdb": imdb}
        try:
            data = await self.get("/api/players", params=params)
            players = self._parse(data)
            self._cache[key] = (now + cfg.kinobox_cache_ttl, players)
            return players
        except Exception:  # noqa: BLE001 — зеркало недоступно: пусто, не роняем API
            self._cache[key] = (now + 60, [])
            return []

    async def close(self):
        await self.client.aclose()
