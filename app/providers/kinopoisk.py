"""Kinopoisk Unofficial API: метаданные фильмов/сериалов + люди.

Поддерживает ПУЛЫ ключей (как site_keys/builder_keys в api_keys.json старой
версии): сначала ротация site-ключей, при исчерпании (402 — дневной лимит,
429) — аварийный фолбэк на builder-ключи. Внешние ID Кинопоиска — главный
идентификатор тайтлов сайта (решение пользователя: 95.8% старого каталога
уже с kp-id).

normalize_film() приводит карточки v2.1 (search-by-keyword, поле filmId,
жанры/страны бывают строками) и v2.2 (films/{id}, kinopoiskId) к одному
плоскому виду — на нём строится запись новых тайтлов в БД
(services/kinopoisk_search.py).
"""
import asyncio
from datetime import datetime, timedelta, timezone

from app.core.errors import ApiError
from app.providers.base import Provider, RateLimiter

BASE = "https://kinopoiskapiunofficial.tech/api"

# типы Кинопоиска, которые считаем сериальными
_KP_SERIAL_TYPES = {"TV_SERIES", "TV_SHOW", "MINI_SERIES", "SERIES"}


class _KeyState:
    def __init__(self, token: str):
        self.token = token
        self.exhausted_until: datetime | None = None

    @property
    def available(self) -> bool:
        return not (self.exhausted_until and self.exhausted_until > datetime.now(timezone.utc))


# Статистика расхода ключей для админ-панели (модуль app.modules.panel):
# KEY_USAGE — счётчики за сегодня {token: {used, day}}, обнуляются сами при
# смене дня; KEY_HISTORY — счётчики за прошлые дни {(day, api, pool): count}.
# Живут в памяти процесса (пока бэкенд запущен), панель забирает их оттуда.
KEY_USAGE: dict[str, dict] = {}
KEY_HISTORY: dict[tuple, int] = {}


def key_usage(token: str) -> int:
    """Запросов этим ключом сегодня (для панели)."""
    row = KEY_USAGE.get(token)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not row or row.get("day") != today:
        return 0
    return int(row.get("used") or 0)


def _bump_key_usage(token: str, pool: str, api: str = "api1", n: int = 1) -> None:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row = KEY_USAGE.get(token)
    if row and row.get("day") != today:
        # день сменился — сегодняшний счётчик уходит в историю
        KEY_HISTORY[(row["day"], api, pool)] = KEY_HISTORY.get((row["day"], api, pool), 0) + row.get("used", 0)
        row = None
    if row is None:
        row = {"used": 0, "day": today}
        KEY_USAGE[token] = row
    row["used"] = int(row.get("used") or 0) + n
    KEY_HISTORY[(today, api, pool)] = KEY_HISTORY.get((today, api, pool), 0) + n


def reset_key_usage(tokens: list[str] | None = None) -> int:
    """Сброс дневных счётчиков (панель: «сбросить день»). Возвращает число."""
    if tokens is None:
        tokens = list(KEY_USAGE.keys())
    n = 0
    for t in tokens:
        row = KEY_USAGE.get(t)
        if row and row.get("used"):
            n += 1
        KEY_USAGE[t] = {"used": 0, "day": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    return n


def _to_float(value) -> float | None:
    """Рейтинг Кинопоиска бывает числом и строкой («8.5»/«null»)."""
    if value in (None, "", "null", 0, "0", "0.0"):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if 0 < v <= 10 else None


def _parse_year(value) -> int | None:
    if value in (None, "", "null", "—", "null, null"):
        return None
    text = str(value)
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 4:
        return int(digits[:4])
    return None


def _parse_length(value) -> int | None:
    """filmLength: «02:32» / «2:32:00» / 152 (минуты)."""
    if value in (None, "", "null"):
        return None
    text = str(value).strip()
    parts = text.split(":")
    try:
        if len(parts) == 1:
            minutes = int(float(parts[0]))
        elif len(parts) == 2:
            minutes = int(parts[0]) * 60 + int(parts[1])
        else:
            minutes = int(parts[0]) * 60 + int(parts[1]) + int(parts[2]) // 60
    except (TypeError, ValueError):
        return None
    return minutes if minutes > 0 else None


def _parse_age(item: dict) -> str | None:
    """mpaa («pg», «r») либо ratingAgeLimits («age16») → «16+»."""
    mpaa = (item.get("ratingMpaa") or "").strip() if isinstance(item.get("ratingMpaa"), str) else None
    if mpaa:
        return mpaa.upper()
    limits = item.get("ratingAgeLimits")
    if isinstance(limits, str) and limits.strip().lower().startswith("age"):
        digits = "".join(ch for ch in limits if ch.isdigit())
        if digits:
            return f"{digits}+"
    return None


def _split_names(item: dict, key: str) -> list[str]:
    """Жанры/страны: v2.2 отдаёт массивами объектов, v2.1 — строкой
    «фантастика, драма» (и то и другое бывает одновременно)."""
    out: list[str] = []
    for entry in item.get(key) or []:
        if isinstance(entry, dict):
            value = entry.get("genre") or entry.get("country") or entry.get("name")
        else:
            value = entry
        value = str(value or "").strip()
        if value and value not in out:
            out.append(value)
    single = item.get("genre" if key == "genres" else "country")
    if isinstance(single, str):
        for value in (v.strip() for v in single.split(",")):
            if value and value not in out:
                out.append(value)
    return out


def kp_kind(item: dict, genres: list[str] | None = None) -> str:
    """Тип Кинопоиска + жанры → kind каталога (film|serial|anime|cartoon).

    У Кинопоиска аниме и мультфильмы — жанры, а не типы (как в старом
    каталоге, см. services/normalize.py::coarse_type).
    """
    if genres is None:
        genres = _split_names(item, "genres")
    genres_lower = {g.lower() for g in genres}
    if "аниме" in genres_lower or "anime" in genres_lower:
        return "anime"
    t = str(item.get("type") or "").upper()
    if t in _KP_SERIAL_TYPES:
        return "serial"
    if "мультфильм" in genres_lower:
        return "cartoon"
    return "film"


class KinopoiskProvider(Provider):
    name = "kinopoisk"
    base_url = BASE

    def __init__(self):
        from app.core.config import get_settings
        super().__init__()
        cfg = get_settings()
        site = cfg.kinopoisk_keys
        builder = cfg.kinopoisk_builder_keys
        if not site and not builder:
            raise ApiError(
                "no_token",
                "Ключи Кинопоиска не заданы (api_keys.json / keys.json / KINOPOISK_TOKEN)",
                503,
            )
        # сначала сайт, builder — только когда site-ключи исчерпаны
        self._site = [_KeyState(k) for k in site]
        self._builder = [_KeyState(k) for k in builder]
        self._idx = 0
        self.limiter = RateLimiter(rps=0.5)  # вежливо к бесплатному тарифу

    async def _request(self, path: str, params: dict | None = None) -> dict:
        last_error: ApiError | None = None
        for _ in range(len(self._site) + len(self._builder)):
            picked = self._pick()
            if picked is None:
                break
            key, pool = picked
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
            _bump_key_usage(key.token, pool)
            return r.json()
        raise last_error or ApiError("no_token", "kinopoisk: нет доступных ключей", 503)

    def _pick(self) -> tuple[_KeyState, str] | None:
        """Очередной доступный ключ: пул сайта, при исчерпании — builder.

        Возвращает (ключ, имя пула site|builder) — имя пула нужно для
        статистики расхода в админ-панели."""
        for pool_name, pool in (("site", self._site), ("builder", self._builder)):
            if not pool:
                continue
            for _ in range(len(pool)):
                key = pool[self._idx % len(pool)]
                self._idx += 1
                if key.available:
                    return key, pool_name
        return None

    # ---------- эндпоинты ----------

    async def film(self, kp_id: int | str) -> dict:
        """Карточка по kinopoisk id (v2.2 /films/{id}) — полная карточка."""
        return await self._request(f"/v2.2/films/{kp_id}")

    async def search(self, query: str, page: int = 1) -> dict:
        """Сырой ответ поиска по ключевому слову (v2.1)."""
        return await self._request("/v2.1/films/search-by-keyword", {"keyword": query, "page": page})

    async def search_films(self, keyword: str, page: int = 1) -> list[dict]:
        """Список карточек поиска по ключевому слову (films[])."""
        data = await self.search(keyword, page)
        items = data.get("films") or data.get("items") or []
        return [x for x in items if isinstance(x, dict)]

    async def seasons(self, kp_id: int | str) -> list[dict]:
        data = await self._request(f"/v2.2/films/{kp_id}/seasons")
        return data.get("items", [])

    async def staff(self, kp_id: int | str) -> list[dict]:
        return await self._request(f"/v1/staff", {"filmId": kp_id}) or []

    async def person(self, staff_id: int | str) -> dict:
        """Полная карточка человека (v1/staff/{id}): факты, рост, дата и
        место рождения, вся фильмография — для страницы актёра."""
        return await self._request(f"/v1/staff/{staff_id}")

    async def images(self, kp_id: int | str, img_type: str = "STILL", page: int = 1) -> dict:
        """Кадры/постеры/арты (v2.2 /films/{id}/images). type=STILL — кадры."""
        return await self._request(
            f"/v2.2/films/{kp_id}/images", {"type": img_type, "page": page}
        )

    async def sequels(self, kp_id: int | str) -> list[dict]:
        """Сиквелы/приквелы/спин-оффы (v2.1 sequels_and_prequels) — хронология.

        Перенос старой версии (kinopoisk_provider.sequels): эндпоинт живёт
        только в v2.1; фильтруем однозначные связи — ANOTHER и пустой
        relation сайт Кинопоиска не показывает, из-за них появлялись
        «лишние» сиквелы."""
        data = await self._request(f"/v2.1/films/{kp_id}/sequels_and_prequels")
        keep = {"SEQUEL", "PREQUEL", "FRESH", "REMAKE", "SPIN_OFF"}
        out: list[dict] = []
        for s in data if isinstance(data, list) else []:
            if not isinstance(s, dict):
                continue
            fid = str(s.get("filmId") or s.get("kinopoiskId") or "").strip()
            rel = str(s.get("relationType") or s.get("relation") or "").upper()
            if not fid or rel not in keep:
                continue
            out.append({
                "kinopoisk_id": fid,
                "name_ru": (s.get("nameRu") or "").strip() or None,
                "name_orig": (s.get("nameEn") or s.get("nameOriginal") or "").strip() or None,
                "poster": s.get("posterUrl") or s.get("posterUrlPreview") or None,
                "relation": rel,
            })
        return out

    async def similars(self, kp_id: int | str) -> dict:
        return await self._request(f"/v2.2/films/{kp_id}/similars")

    # ---------- нормализация ----------

    @staticmethod
    def normalize_film(f: dict) -> dict:
        """Карточка v2.1 search-by-keyword ИЛИ v2.2 films/{id} → плоский dict.

        Отличия форматов: поиск отдаёт filmId и жанры/страны строками,
        карточка — kinopoiskId и массивами; год бывает «2024», «2024–2026»,
        null (у сериалов startYear/endYear).
        """
        if not isinstance(f, dict):
            return {}
        kp_id = f.get("kinopoiskId") or f.get("filmId") or f.get("kinopoisk_id") or f.get("id")
        try:
            kp_id = int(kp_id)
        except (TypeError, ValueError):
            kp_id = None

        name_ru = (f.get("nameRu") or "").strip() or None
        name_orig = (f.get("nameOriginal") or f.get("nameEn") or "").strip() or None
        genres = _split_names(f, "genres")
        countries = _split_names(f, "countries")
        is_serial = str(f.get("type") or "").upper() in _KP_SERIAL_TYPES

        rating_kp = _to_float(f.get("ratingKinopoisk"))
        if rating_kp is None:
            rating_kp = _to_float(f.get("rating"))
        rating_imdb = _to_float(f.get("ratingImdb"))

        description = (f.get("description") or f.get("shortDescription") or "").strip() or None

        return {
            "kinopoisk_id": kp_id,
            "imdb_id": (f.get("imdbId") or "").strip() or None,
            "name_ru": name_ru,
            "name_orig": name_orig,
            "name_en": (f.get("nameEn") or "").strip() or None,
            "year": _parse_year(f.get("year") or f.get("startYear")),
            "end_year": _parse_year(f.get("endYear")),
            "kind": kp_kind(f, genres),
            "is_serial": is_serial,
            "rating_kp": rating_kp,
            "rating_imdb": rating_imdb,
            "rating_kp_votes": f.get("ratingKinopoiskVoteCount") or f.get("ratingVoteCount") or 0,
            "rating_imdb_votes": f.get("ratingImdbVoteCount") or 0,
            "poster": f.get("posterUrl") or f.get("posterUrlPreview") or None,
            "cover": f.get("coverUrl") or None,
            "description": description,
            "short_description": (f.get("shortDescription") or "").strip() or None,
            "genres": genres,
            "countries": countries,
            "age_rating": _parse_age(f),
            "duration_min": _parse_length(f.get("filmLength")),
            "slogan": (f.get("slogan") or "").strip() or None,
        }

    @staticmethod
    def map_film(f: dict) -> dict:
        """Карточка v2.2/films/{id} → плоский dict (совместимость)."""
        return KinopoiskProvider.normalize_film(f)
