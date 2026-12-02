"""Kinopoisk Unofficial API: метаданные фильмов/сериалов + люди.

Поддерживает ПУЛ ключей (KINOPOISK_TOKEN через запятую): при 402 (дневной
лимит исчерпан) или 429 ключ помечается исчерпанным до завтра и запрос
повторяется следующим. Внешние ID Кинопоиска — главный идентификатор
тайтлов сайта (решение пользователя: 95.8% старого каталога уже с kp-id).
"""
import asyncio
from datetime import date, datetime, timedelta, timezone

from app.core.errors import ApiError
from app.providers.base import Provider, RateLimiter

BASE = "https://kinopoiskapiunofficial.tech/api"


class _KeyState:
    def __init__(self, token: str):
        self.token = token
        self.exhausted_until: datetime | None = None

    @property
    def available(self) -> bool:
        return not (self.exhausted_until and self.exhausted_until > datetime.now(timezone.utc))


class KinopoiskProvider(Provider):
    name = "kinopoisk"
    base_url = BASE

    def __init__(self):
        from app.core.config import get_settings
        super().__init__()
        keys = get_settings().kinopoisk_keys
        if not keys:
            raise ApiError("no_token", "KINOPOISK_TOKEN не задан в .env", 503)
        self._keys = [_KeyState(k) for k in keys]
        self._idx = 0
        self.limiter = RateLimiter(rps=0.5)  # вежливо к бесплатному тарифу

    async def _request(self, path: str, params: dict | None = None) -> dict:
        last_error: ApiError | None = None
        for _ in range(len(self._keys)):
            key = self._pick()
            if key is None:
                break
            await self.limiter.wait()
            self.client.headers["X-API-KEY"] = key.token
            try:
                r = await self.client.get(f"{self.base_url}{path}", params=params)
            except Exception as ex:  # noqa: BLE001 — сеть
                raise ApiError("provider_unavailable", f"kinopoisk: нет связи ({ex})", 502)
            if r.status_code in (402, 429):
                key.exhausted_until = datetime.now(timezone.utc) + timedelta(days=1)
                last_error = ApiError("rate_limited", "kinopoisk: дневной лимит ключа исчерпан", 429)
                continue
            if r.status_code == 404:
                raise ApiError("not_found", "kinopoisk: не найдено", 404)
            if r.status_code >= 400:
                raise ApiError("provider_error", f"kinopoisk: {r.status_code} {r.text[:120]}", 502)
            return r.json()
        raise last_error or ApiError("no_token", "kinopoisk: нет доступных ключей", 503)

    def _pick(self) -> _KeyState | None:
        for _ in range(len(self._keys)):
            key = self._keys[self._idx % len(self._keys)]
            self._idx += 1
            if key.available:
                return key
        return None

    # ---------- эндпоинты ----------

    async def film(self, kp_id: int | str) -> dict:
        return await self._request(f"/v2.2/films/{kp_id}")

    async def search(self, query: str, page: int = 1) -> dict:
        return await self._request("/v2.1/films/search-by-keyword", {"keyword": query, "page": page})

    async def seasons(self, kp_id: int | str) -> list[dict]:
        data = await self._request(f"/v2.2/films/{kp_id}/seasons")
        return data.get("items", [])

    async def staff(self, kp_id: int | str) -> list[dict]:
        return await self._request(f"/v1/staff", {"filmId": kp_id}) or []

    async def similars(self, kp_id: int | str) -> dict:
        return await self._request(f"/v2.2/films/{kp_id}/similars")

    @staticmethod
    def map_film(f: dict) -> dict:
        """Карточка v2.2/films/{id} → плоский dict."""
        return {
            "kinopoisk_id": f.get("kinopoiskId"),
            "imdb_id": f.get("imdbId"),
            "title": f.get("nameRu"),
            "title_orig": f.get("nameOriginal"),
            "year": f.get("year"),
            "type": f.get("type"),                      # FILM | TV_SERIES | ...
            "rating_kp": f.get("ratingKinopoisk"),
            "rating_imdb": f.get("ratingImdb"),
            "poster": f.get("posterUrl"),
            "cover": f.get("coverUrl"),
            "description": f.get("description"),
            "short_description": f.get("shortDescription"),
            "genres": [g.get("genre") for g in (f.get("genres") or [])],
            "countries": [c.get("country") for c in (f.get("countries") or [])],
            "age_rating": f.get("ratingMpaa") or f.get("ratingAgeLimits"),
            "duration": f.get("filmLength"),
            "end_year": f.get("endYear"),
        }
