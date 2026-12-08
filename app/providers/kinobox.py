"""Kinobox — агрегатор внешних плееров (не плеер сам по себе).

Зеркала API — пробуем по очереди, пока какое-нибудь не ответит:
  GET {base}/api/players?kinopoisk=<kp_id>  — плееры по ID Кинопоиска
  GET {base}/api/players?imdb=<imdb_id>     — то же по IMDb ID

Зеркала одного и того же API (JSON идентичен):
  • fbcdnplayer.com — рабочее зеркало (его использует kinokino.red),
    доступно из РФ без VPN — основной с 2026-12-09;
  • fbphdplay.top — прежний основной (раздаёт kinobox.js), у части
    провайдеров РФ заблокирован без VPN — именно из-за него список
    плееров пропадал;
  • kinobox.in — редирект на актуальный API агрегатора;
  • api.kinobox.tv — «родной» API (с части сетей рвёт соединение/5xx);
  • kinobox.tube — запасное.
Первым идёт домен из kinobox_base, список расширяется настройкой
kinobox_mirrors (можно переопределить в .env). Зеркало, ответившее в
последний раз, запоминается и пробуется первым. Так нет зависимости от
одного домена: если он недоступен с сети пользователя (раньше без
VPN/WARP плееры превращались в заглушки — зеркало молчало), список всё
равно приходит с другого зеркала. Если заблокированы ВСЕ зеркала —
настройка kinobox_proxy (KINOBOX_PROXY в .env) гоняет запросы через
свой HTTP-прокси, как KODIK_PROXY/TMDB_PROXY.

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

Ответы кэшируются в памяти: непустой список — TTL из настроек (30 мин,
токены в ссылках долгоживущие), ПУСТОЙ успешный ответ всех живых
зеркал — 5 минут («у агрегатора нет тайтла» и мягкий рейт-лимит
зеркала неотличимы, поэтому пустоту не храним полчаса), полный
отказ/молчание части зеркал — 60 секунд. Зеркала опрашиваются
ПАРАЛЛЕЛЬНО (v7): последовательный перебор с двумя попытками на
зеркало мог длиться до ~77с (3 зеркала × 2 попытки × 12с таймаут
чтения) и подвешивал страницу тайтла на холодном кэше. Теперь
страница ждёт не дольше одного таймаута зеркала (~12с), побеждает
первый непустой ответ (в порядке приоритета зеркал) — пустой ответ
одного зеркала не перекрывает плееры, отданные другим. Ошибка
наружу не идёт — пустой список.
"""
import asyncio
import time

import httpx

from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter


class KinoboxProvider(Provider):
    name = "kinobox"

    # «Успешно, но пусто» — короткий кэш: это может быть и честное
    # «у агрегатора нет тайтла», и мягкий рейт-лимит зеркала (200 без
    # данных). Полчаса такое не храним — перепроверим через 5 минут.
    EMPTY_TTL = 300.0
    # своё короткое время ожидания зеркала: плееры нужны быстро,
    # а молчащий домен не должен подвешивать страницу тайтла
    mirror_timeout = httpx.Timeout(12.0, connect=4.0)

    def __init__(self):
        super().__init__(proxy=get_settings().kinobox_proxy or None)
        self.limiter = RateLimiter(rps=1)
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

        Зеркала опрашиваются ПАРАЛЛЕЛЬНО (v7): побеждает первый
        непустой ответ в порядке приоритета зеркал; пустой ответ
        одного зеркала не перекрывает плееры, отданные другим.
        Раньше зеркала перебирались по очереди с двумя попытками на
        каждое — до ~77с на холодном кэше, когда все молчат.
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

        async def ask(base: str) -> list[dict] | None:
            try:
                return await self._fetch(base, params)
            except Exception:  # noqa: BLE001 — зеркало молчит: не мешаем остальным
                return None

        mirrors = self._mirrors(cfg)
        results = await asyncio.gather(*(ask(b) for b in mirrors))
        for base, players in zip(mirrors, results):
            if players:
                self._ok_mirror = base
                self._cache[key] = (now + cfg.kinobox_cache_ttl, players)
                return players
        # непустых нет: если ВСЕ зеркала ответили (пусть пусто) — честное
        # «у агрегатора нет тайтла», кэшим на 5 минут; если хоть одно
        # молчало (Cloudflare рвёт соединения) — правда неизвестна,
        # перепроверим через минуту
        if mirrors and all(r is not None for r in results):
            self._cache[key] = (now + self.EMPTY_TTL, [])
        else:
            self._cache[key] = (now + 60, [])
        return []

    async def close(self):
        await self.client.aclose()
