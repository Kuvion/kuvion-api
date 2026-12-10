"""TMDB (themoviedb.org): главная страница и наполнение каталога.

Перенос логики старой версии (old-version-backend/main.py):
  • /trending/all/week, /movie/popular, /movie/top_rated, /tv/popular,
    /tv/top_rated, /discover/movie (новинки), /discover/tv (аниме, JP) —
    те же списки, что собирали главную старого сайта;
  • /{movie|tv}/{id}/external_ids — IMDb/Kinopoisk мост: проставленный
    kinopoisk_id включает плеер Kinobox, imdb_id склеивает карточки;
  • language=ru-RU — названия, описания и жанры сразу на русском.

Ключ — v3 api_key из keys.json ("tmdb") или .env (TMDB_TOKEN).
"""
from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter

# Жанры TMDB → русский каталог (как в старой версии)
TMDB_MOVIE_GENRES = {
    28: "Боевик", 12: "Приключения", 16: "Мультфильм", 35: "Комедия",
    80: "Криминал", 99: "Документальный", 18: "Драма", 10751: "Семейный",
    14: "Фэнтези", 36: "История", 27: "Ужасы", 10402: "Музыка",
    9648: "Детектив", 10749: "Мелодрама", 878: "Фантастика",
    10770: "Телефильм", 53: "Триллер", 10752: "Военный", 37: "Вестерн",
}
TMDB_TV_GENRES = {
    10759: "Боевик и приключения", 16: "Мультфильм", 35: "Комедия",
    80: "Криминал", 99: "Документальный", 18: "Драма", 10751: "Семейный",
    10762: "Детский", 9648: "Детектив", 10763: "Новости",
    10764: "Реалити-шоу", 10765: "Фантастика и фэнтези",
    10766: "Мыльная опера", 10767: "Ток-шоу", 10768: "Война и политика",
    37: "Вестерн",
}


class TmdbProvider(Provider):
    name = "tmdb"

    def __init__(self):
        cfg = get_settings()
        self.api_key = cfg.tmdb_token
        self.language = cfg.tmdb_language
        self.base_url = cfg.tmdb_base.rstrip("/")
        super().__init__(proxy=cfg.tmdb_proxy or None)
        self.limiter = RateLimiter(rps=8)

    async def get(self, path: str, retries: int = 1, **kwargs):  # noqa: D102
        params = kwargs.pop("params", {}) or {}
        params.update({"api_key": self.api_key, "language": self.language,
                       "include_adult": False})
        await self.limiter.wait()
        return await super().get(path, retries, params=params, **kwargs)

    # ---------- карточка в форме каталога ----------

    @staticmethod
    def map_item(item: dict, forced_type: str = "") -> dict | None:
        """Карточка TMDB → плоский dict для сеялки каталога."""
        media_type = forced_type or item.get("media_type")
        if media_type not in ("movie", "tv"):
            return None
        name_ru = item.get("title") or item.get("name") or ""
        name_orig = item.get("original_title") or item.get("original_name") or ""
        if not name_ru and not name_orig:
            return None
        date = item.get("release_date") or item.get("first_air_date") or ""
        year = int(date[:4]) if date[:4].isdigit() else None
        poster = f"https://image.tmdb.org/t/p/w500{item['poster_path']}" if item.get("poster_path") else ""
        backdrop = f"https://image.tmdb.org/t/p/w1280{item['backdrop_path']}" if item.get("backdrop_path") else ""
        genre_map = TMDB_TV_GENRES if media_type == "tv" else TMDB_MOVIE_GENRES
        genres = [genre_map[g] for g in (item.get("genre_ids") or []) if g in genre_map]
        # категория каталога: сериал/фильм; аниме (tv из Японии) и
        # мультфильмы жанром — как coarse_type в старом каталоге
        is_animation = 16 in (item.get("genre_ids") or [])
        origin_jp = "JP" in (item.get("origin_country") or [])
        if media_type == "tv":
            kind = "anime" if (is_animation and origin_jp) else "serial"
        else:
            kind = "cartoon" if is_animation else "film"
        rating = item.get("vote_average")
        return {
            "name_ru": name_ru or name_orig,
            "name_orig": name_orig or None,
            "kind": kind,
            "format": "tv" if media_type == "tv" else "movie",
            "media_type": media_type,
            "year": year,
            "poster": poster or None,
            "backdrop": backdrop or None,
            "description": item.get("overview") or None,
            "genres": genres,
            "tmdb_id": str(item.get("id") or "") or None,
            "rating": round(float(rating), 1) if isinstance(rating, (int, float)) and rating else None,
            "popularity": int(item.get("popularity") or 0),
            # голоса TMDB — драйвер сортировки каталога «популярные»
            # (как vote_count_tmdb в старом каталоге)
            "vote_count": int(item.get("vote_count") or 0),
            "is_new": media_type == "movie" and bool(date),
        }

    async def list_page(self, path: str, forced_type: str = "",
                        params: dict | None = None, limit: int = 20) -> list[dict]:
        """Одна страница списка TMDB → карточки каталога (без повторов)."""
        data = await self.get(path, params=params or {})
        if not isinstance(data, dict):
            return []
        result, seen = [], set()
        for raw in (data.get("results") or []):
            item = self.map_item(raw, forced_type)
            if not item or not item["tmdb_id"]:
                continue
            key = f"{item['tmdb_id']}|{item['kind']}"
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
            if len(result) >= limit:
                break
        return result

    async def external_ids(self, tmdb_id: str | int, media_type: str) -> dict:
        """Внешние id карточки: imdb_id, kinopoisk_id (если TMDB его отдаёт)."""
        if not tmdb_id:
            return {}
        t = media_type if media_type in ("movie", "tv") else "movie"
        data = await self.get(f"/{t}/{tmdb_id}/external_ids")
        return data if isinstance(data, dict) else {}

    # ---------- списки главной (как в старой версии) ----------

    async def home_lists(self, limit: int = 20) -> dict[str, list[dict]]:
        """Все ряды главной за один вызов (тренды/популярное/топы/новинки/аниме).

        Новинки — окно последнего месяца, как в _rebuild_home_cache старой
        версии: sort_by=popularity.desc + primary_release_date.gte/lte +
        vote_count.gte=20 (а не свежая-дата-первой: без фильтра голосов в
        ряд попадает студийный мусор с 2 оценками)."""
        from datetime import date as _date, timedelta as _td

        today = _date.today()
        month_ago = (today - _td(days=30)).isoformat()
        trending, popular_movies, top_movies, new_movies, popular_tv, top_tv, anime = (
            await self.list_page("/trending/all/week", limit=limit),
            await self.list_page("/movie/popular", "movie", limit=limit),
            await self.list_page("/movie/top_rated", "movie", limit=limit),
            await self.list_page("/discover/movie", "movie", params={
                "sort_by": "popularity.desc",
                "primary_release_date.gte": month_ago,
                "primary_release_date.lte": today.isoformat(),
                "vote_count.gte": 20,
            }, limit=limit),
            await self.list_page("/tv/popular", "tv", limit=limit),
            await self.list_page("/tv/top_rated", "tv", limit=limit),
            await self.list_page("/discover/tv", "tv", params={
                "sort_by": "popularity.desc",
                "with_genres": 16,
                "with_origin_country": "JP",
            }, limit=limit),
        )
        return {
            "trending": trending, "popular": popular_movies, "top": top_movies,
            "new": new_movies, "series": popular_tv, "topSeries": top_tv,
            "anime": anime,
        }
