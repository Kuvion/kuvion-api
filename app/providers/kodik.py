"""Kodik: плеер-агрегатор (iframe). Поиск по shikimori_id/kinopoisk_id/imdb_id,
список переводов (озвучек), каталог с пагинацией.

Токен: если KODIK_TOKEN не задан — добываем публичный токен так же, как
библиотека anime_parsers_ru (список обфусцированных токенов из её репозитория
+ расшифровка + проверка). Проверено: поиск и /translations работают.

Решение пользователя: Kodik сразу встраиваем iframe; свой метод сбора потока
подключим позже (тогда kind источника станет api с фолбэком).
"""
import base64
import json
from datetime import date

import httpx

from app.core.config import get_settings
from app.core.errors import ApiError
from app.providers.base import Provider, RateLimiter

TOKENS_URL = ("https://raw.githubusercontent.com/YaNesyTortiK/AnimeParsers/"
              "refs/heads/main/kdk_tokns/tokens.json")


def decrypt_kodik_token(tkn: str) -> str:
    """Расшифровка токена из tokens.json: половины строки разворачиваются,
    каждая декодируется из base64, результат = p2 + p1."""
    p1 = tkn[: len(tkn) // 2][::-1]
    p2 = tkn[len(tkn) // 2 :][::-1]
    return base64.b64decode(p2.encode()).decode() + base64.b64decode(p1.encode()).decode()


_auto_token: str | None = None
_auto_token_day: date | None = None


async def fetch_public_token() -> str:
    """Публичный токен Kodik (кэш на сутки). Валидируем запросом /translations."""
    global _auto_token, _auto_token_day
    today = date.today()
    if _auto_token and _auto_token_day == today:
        return _auto_token
    try:
        r = await httpx.AsyncClient(timeout=20).get(TOKENS_URL, follow_redirects=True)
        r.raise_for_status()
        data = r.json()
    except Exception as ex:  # noqa: BLE001
        raise ApiError("no_token", f"Kodik: не удалось получить публичный токен ({ex})", 503)
    for entry in (data.get("stable") or []) + (data.get("unstable") or []):
        try:
            token = decrypt_kodik_token(entry["tokn"])
        except Exception:  # noqa: BLE001
            continue
        try:
            probe = await httpx.AsyncClient(timeout=20).get(
                "https://kodik-api.com/translations", params={"token": token}
            )
            if probe.status_code == 200 and probe.json():
                _auto_token, _auto_token_day = token, today
                return token
        except httpx.HTTPError:
            continue
    raise ApiError("no_token", "Kodik: рабочий публичный токен не найден", 503)


class KodikProvider(Provider):
    name = "kodik"

    def __init__(self):
        cfg = get_settings()
        self.base_url = cfg.kodik_base.rstrip("/")
        super().__init__(proxy=cfg.kodik_proxy or None)
        self.limiter = RateLimiter(rps=2)
        self.token = cfg.kodik_token
        self._token_checked = False

    async def ensure_token(self) -> str:
        if not self.token:
            self.token = await fetch_public_token()
        return self.token

    async def _get(self, path: str, params: dict) -> dict:
        await self.ensure_token()
        params = {"token": self.token, **params}
        await self.limiter.wait()
        return await self.get(path, params=params)

    async def search(self, *, shikimori_id: str | int | None = None,
                     kinopoisk_id: str | int | None = None,
                     imdb_id: str | None = None,
                     kodik_id: str | None = None,
                     title: str | None = None, limit: int = 30,
                     with_episodes: bool = True, with_material_data: bool = True) -> dict:
        """Поиск: по одному из ID (или по названию). Разные озвучки одного
        тайтла — отдельные результаты (это фича: список озвучек)."""
        params: dict = {"limit": limit}
        if with_episodes:
            params["with_episodes"] = "true"
            params["with_seasons"] = "true"
        if with_material_data:
            params["with_material_data"] = "true"
        if shikimori_id:
            params["shikimori_id"] = str(shikimori_id)
        elif kinopoisk_id:
            params["kinopoisk_id"] = str(kinopoisk_id)
        elif imdb_id:
            params["imdb_id"] = str(imdb_id)
        elif kodik_id:
            params["id"] = str(kodik_id)
        elif title:
            params["title"] = title
        else:
            raise ApiError("bad_query", "Нужен shikimori_id / kinopoisk_id / imdb_id / kodik_id / title", 422)
        return await self._get("/search", params)

    async def list_page(self, *, next_url: str | None = None, limit: int = 100,
                        types: str | None = None, params: dict | None = None) -> dict:
        """Каталог Kodik с пагинацией по токену (next_page из ответа)."""
        if next_url:
            await self.ensure_token()
            await self.limiter.wait()
            r = await self.client.get(next_url)
            r.raise_for_status()
            return r.json()
        p = {"limit": limit, "with_material_data": "true"}
        if types:
            p["types"] = types
        p.update(params or {})
        return await self._get("/list", p)

    async def translations(self) -> list[dict]:
        return await self._get("/translations", {})

    @staticmethod
    def embed_url(link: str | None) -> str:
        """link из search: '//kodik.info/serial/…' → 'https://kodik.info/…'"""
        link = link or ""
        if link.startswith("//"):
            return f"https:{link}"
        if link.startswith("http"):
            return link
        return f"https://kodik.info/{link}"

    @staticmethod
    def map_result(item: dict) -> dict:
        """Нормализация результата поиска Kodik → плоский dict."""
        tr = item.get("translation") or {}
        return {
            "kodik_id": item.get("id"),
            "type": item.get("type"),
            "link": KodikProvider.embed_url(item.get("link")),
            "title": item.get("title"),
            "title_orig": item.get("title_orig"),
            "other_title": item.get("other_title"),
            "year": item.get("year"),
            "last_season": item.get("last_season"),
            "last_episode": item.get("last_episode"),
            "episodes_count": item.get("episodes_count"),
            "kinopoisk_id": item.get("kinopoisk_id"),
            "shikimori_id": item.get("shikimori_id"),
            "imdb_id": item.get("imdb_id"),
            "mdl_id": item.get("mdl_id"),
            "worldart_link": item.get("worldart_link"),
            "quality": item.get("quality"),
            "translation_id": tr.get("id"),
            "translation_title": tr.get("title"),
            "translation_type": tr.get("type"),
            "seasons": item.get("seasons") or {},
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
        }
