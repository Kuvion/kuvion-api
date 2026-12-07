"""Kinobox — агрегатор внешних плееров (не плеер сам по себе).

Зеркала API — пробуем по очереди, пока какое-нибудь не ответит:
  GET {base}/api/players?kinopoisk=<kp_id>  — плееры по ID Кинопоиска
  GET {base}/api/players?imdb=<imdb_id>     — то же по IMDb ID

Зеркала одного и того же API (JSON идентичен):
  • fbphdplay.top — зеркало, с которого сам kinobox раздаёт kinobox.js;
  • api.kinobox.tv — «родной» API (с части сетей рвёт соединение/5xx);
  • kinobox.tube — запасное.
Первым идёт домен из kinobox_base, список расширяется настройкой
kinobox_mirrors (можно переопределить в .env). Зеркало, ответившее в
последний раз, запоминается и пробуется первым. Так нет зависимости от
одного домена: если он недоступен с сети пользователя (раньше без
VPN/WARP плееры превращались в заглушки — зеркало молчало), список всё
равно приходит с другого зеркала.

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
токены в ссылках долгоживущие, а зеркала не любят частые запросы.
При недоступности ВСЕХ зеркал ошибка наружу не идёт — пустой список
кэшируется на 60 секунд, чтобы не «замораживать» пустоту надолго.
"""
import time

import httpx

from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter


class KinoboxProvider(Provider):
    name = "kinobox"

    def __init__(self):
        super().__init__()
        self.limiter = RateLimiter(rps=1)
        # своё короткое время ожидания зеркала: плееры нужны быстро,
        # а молчащий домен не должен подвешивать страницу тайтла
        self.mirror_timeout = httpx.Timeout(9.0, connect=4.0)
        # последнее удачное зеркало — пробуем первым
        self._ok_mirror: str | None = None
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

    def _mirrors(self, cfg) -> list[str]:
        """Домены-зеркала: kinobox_base + kinobox_mirrors, последнее удачное — первым."""
        mirrors: list[str] = []
        for base in [cfg.kinobox_base] + [
            m.strip().rstrip("/") for m in (cfg.kinobox_mirrors or "").split(",")
            if m.strip()
        ]:
            if base and base not in mirrors:
                mirrors.append(base)
        if self._ok_mirror and self._ok_mirror in mirrors:
            mirrors.remove(self._ok_mirror)
            mirrors.insert(0, self._ok_mirror)
        return mirrors

    async def _fetch(self, base: str, params: dict) -> list[dict]:
        r = await self.client.get(
            f"{base}/api/players", params=params, timeout=self.mirror_timeout
        )
        if r.status_code != 200:
            raise RuntimeError(f"{base}: HTTP {r.status_code}")
        data = r.json()  # некорректный JSON → исключение → следующее зеркало
        return self._parse(data)

    async def players_for(self, kinopoisk: str | None = None,
                          imdb: str | None = None) -> list[dict]:
        """Плееры тайтла по ID Кинопоиска (или IMDb): только доступные.

        Зеркала перебираются по очереди: первое удачное отвечает и
        запоминается как приоритетное на следующие запросы.
        """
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
        if not cfg.kinobox_enabled:
            self._cache[key] = (now + 60, [])
            return []
        await self.limiter.wait()
        params = {"kinopoisk": kinopoisk} if kinopoisk else {"imdb": imdb}
        for base in self._mirrors(cfg):
            try:
                players = await self._fetch(base, params)
                self._ok_mirror = base
                self._cache[key] = (now + cfg.kinobox_cache_ttl, players)
                return players
            except Exception:  # noqa: BLE001 — это зеркало не ответило: следующее
                continue
        # все зеркала молчат: пусто, но недолго (через минуту попробуем снова)
        self._cache[key] = (now + 60, [])
        return []

    async def close(self):
        await self.client.aclose()
