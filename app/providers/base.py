"""Базовый класс провайдера внешнего источника + общий HTTP-клиент."""
import asyncio
import time

import httpx

from app.core.config import get_settings
from app.core.errors import ApiError


class Provider:
    """Тонкий клиент внешнего API. Все провайдеры — расширения: ядро
    приложения работает и без них (данные уже в нашей БД).

    Обрабатывает: 429 (ждём Retry-After и повторяем), 5xx (один повтор),
    сетевые ошибки (один повтор), 404 → ApiError not_found.
    """

    name: str = "base"
    base_url: str = ""

    def __init__(self, *, proxy: str | None = None):
        cfg = get_settings()
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=10.0),
            headers=self.headers(cfg),
            follow_redirects=True,
            proxy=proxy or None,
        )

    def headers(self, cfg) -> dict:
        return {"User-Agent": f"Kuvion/0.1 (github.com/{cfg.frontend_repo})"}

    async def get(self, path: str, retries: int = 1, **kwargs):
        return await self._request("GET", path, retries, **kwargs)

    async def post(self, path: str, retries: int = 1, **kwargs):
        return await self._request("POST", path, retries, **kwargs)

    async def _request(self, method: str, path: str, retries: int, **kwargs):
        url = f"{self.base_url}{path}"
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                r = await self.client.request(method, url, **kwargs)
            except httpx.HTTPError as ex:  # сеть/таймаут
                last_error = ex
                if attempt < retries:
                    await asyncio.sleep(1.5)
                    continue
                raise ApiError("provider_unavailable", f"{self.name}: нет связи ({ex})", 502)

            if r.status_code == 429:
                if attempt < retries:
                    retry_after = 1.0
                    try:
                        retry_after = min(float(r.headers.get("Retry-After", "1")), 30.0)
                    except ValueError:
                        pass
                    await asyncio.sleep(retry_after)
                    continue
                raise ApiError("rate_limited", f"{self.name}: лимит запросов, повторите позже", 429)

            if r.status_code >= 500:
                last_error = ApiError("provider_error", f"{self.name}: {r.status_code}", 502)
                if attempt < retries:
                    await asyncio.sleep(1.0)
                    continue
                raise last_error

            if r.status_code == 404:
                raise ApiError("not_found", f"{self.name}: не найдено", 404)

            if r.status_code in (401, 402, 403):
                raise ApiError("provider_auth", f"{self.name}: {r.status_code} — проверьте ключ/токен", 502)

            r.raise_for_status()
            try:
                return r.json()
            except ValueError as ex:
                raise ApiError("provider_error", f"{self.name}: некорректный JSON", 502) from ex
        raise ApiError("provider_error", f"{self.name}: {last_error}", 502)

    async def close(self):
        await self.client.aclose()


class RateLimiter:
    """Простой локальный рейт-лимитер (RPS) для вежливых запросов к API."""

    def __init__(self, rps: float):
        self.min_interval = 1.0 / max(rps, 0.01)
        self._last = 0.0

    async def wait(self):
        now = time.monotonic()
        delta = now - self._last
        if delta < self.min_interval:
            await asyncio.sleep(self.min_interval - delta)
        self._last = time.monotonic()
