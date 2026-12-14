"""Полноценный поиск: Kinopoisk Unofficial + запись новых тайтлов в БД.

Сеть не нужна: провайдер подменяется фейковым. Проверяется перенос схемы
старой версии:
  • карточки v2.1 search-by-keyword нормализуются (filmId, жанры-строки,
    аниме по жанру, длительность «01:52» → минуты);
  • новый тайтл ЗАПИСЫВАЕТСЯ в БД (slug kp:<id>, внешний kinopoisk/imdb ID,
    жанры, страны, рейтинги) и появляется в выдаче /api/v1/search;
  • повторный поиск берёт выдачу из кэша — в API не ходим;
  • при недоступности API найденное всё равно отдаётся (уже из БД);
  • голый ID Кинопоиска → карточка по ID (film), не поиск по слову;
  • фоновая дозаправка доводит новые тайтлы до полных карточек;
  • старый формат api_keys.json читается (site_keys/builder_keys, tmdb).
"""
import asyncio
import json
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"
# изолируемся от api_keys.json/keys.json разработчика (тесты со своей конфигурацией)
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["API_KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")
os.environ["KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.providers.kinopoisk import KinopoiskProvider  # noqa: E402
from app.services import kinopoisk_search as kps  # noqa: E402


# ---------- юнит: нормализация v2.1 search-by-keyword ----------

RAW_SEARCH = {
    "films": [
        {
            "filmId": 111, "nameRu": "Незнакомец", "nameEn": "Stranger",
            "type": "FILM", "year": "2024", "description": "Поисковое описание",
            "filmLength": "01:52", "genres": [{"genre": "триллер"}, {"genre": "драма"}],
            "countries": [{"country": "США"}], "ratingKinopoisk": 6.9,
            "ratingKinopoiskVoteCount": 1200, "ratingImdb": 7.1,
            "posterUrl": "https://img.kp/111.jpg", "imdbId": "tt1111111",
            "ratingMpaa": "r",
        },
        {
            "filmId": 222, "nameRu": "Незнакомцы", "type": "TV_SERIES",
            "year": "2016", "genre": "аниме, драма", "country": "Япония",
            "rating": "8.0", "posterUrl": "https://img.kp/222.jpg",
            "ratingAgeLimits": "age16",
        },
    ]
}


def test_normalize_film_v21_search_item():
    card = KinopoiskProvider.normalize_film(RAW_SEARCH["films"][0])
    assert card["kinopoisk_id"] == 111
    assert card["kind"] == "film"
    assert card["is_serial"] is False
    assert card["year"] == 2024
    assert card["duration_min"] == 112          # «01:52» → 112 минут
    assert card["genres"] == ["триллер", "драма"]
    assert card["countries"] == ["США"]
    assert card["rating_kp"] == 6.9
    assert card["rating_imdb"] == 7.1
    assert card["imdb_id"] == "tt1111111"
    assert card["poster"] == "https://img.kp/111.jpg"
    assert card["age_rating"] == "R"


def test_normalize_film_anime_serial_and_strings():
    # v2.1 отдаёт жанры/страны строками; аниме — жанр, не тип
    card = KinopoiskProvider.normalize_film(RAW_SEARCH["films"][1])
    assert card["kinopoisk_id"] == 222
    assert card["kind"] == "anime"
    assert card["is_serial"] is True
    assert card["genres"] == ["аниме", "драма"]
    assert card["countries"] == ["Япония"]
    assert card["rating_kp"] == 8.0             # поле rating строкой
    assert card["age_rating"] == "16+"          # age16 → 16+


def test_normalize_film_cartoon_by_genre():
    card = KinopoiskProvider.normalize_film({
        "filmId": 5, "nameRu": "Матрица мультяшная", "type": "FILM",
        "year": 1999, "genre": "фантастика, мультфильм", "country": "США",
        "rating": "8.5",
    })
    assert card["kind"] == "cartoon"            # жанр «мультфильм» → cartoon


def test_normalize_film_series_years():
    card = KinopoiskProvider.normalize_film({
        "kinopoiskId": 7, "nameRu": "Долгий сериал", "type": "TV_SERIES",
        "startYear": 2010, "endYear": 2015,
    })
    assert card["year"] == 2010
    assert card["end_year"] == 2015


def test_kp_id_from_query():
    assert kps.kp_id_from_query("301") == "301"
    assert kps.kp_id_from_query("kinopoisk.ru/film/301/") == "301"
    assert kps.kp_id_from_query("дюна") is None
    assert kps.kp_id_from_query("") is None


# ---------- юнит: старый формат api_keys.json ----------

def test_legacy_api_keys_format(tmp_path):
    # файл со всеми ключами старой версии (ключи порезаны — важен формат)
    legacy = {
        "_readme": ["Единственное место с ключами."],
        "admin": {"password": "x", "secret": "y"},
        "kinopoisk_unofficial": {
            "site_keys": ["site-key-1", "site-key-2"],
            "builder_keys": ["builder-key-1"],
        },
        "poiskkino": {"site_keys": ["poisk-1"], "builder_keys": []},
        "tmdb": "tmdb-key",
        "limits": {"api1_daily": 500, "api2_daily": 200},
        "telegram": {"bot_token": "t", "chat_id": "1"},
        "google": {"client_id": "g-client", "client_secret": "g-secret"},
    }
    path = tmp_path / "api_keys.json"
    path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    old = os.environ.get("API_KEYS_FILE")
    os.environ["API_KEYS_FILE"] = str(path)
    try:
        s = Settings()
        assert s.kinopoisk_keys == ["site-key-1", "site-key-2"]
        assert s.kinopoisk_builder_keys == ["builder-key-1"]
        assert s.poiskkino_token == "poisk-1"
        assert s.tmdb_token == "tmdb-key"
        assert s.google_client_id == "g-client"
        assert s.google_client_secret == "g-secret"
        # admin/telegram/limits ничего не ломают
    finally:
        if old is None:
            os.environ.pop("API_KEYS_FILE", None)
        else:
            os.environ["API_KEYS_FILE"] = old


def test_keys_json_overrides_legacy(tmp_path):
    legacy = tmp_path / "api_keys.json"
    legacy.write_text(json.dumps({
        "kinopoisk_unofficial": {"site_keys": ["old-key"], "builder_keys": []},
    }), encoding="utf-8")
    flat = tmp_path / "keys.json"
    flat.write_text(json.dumps({"kinopoisk": ["new-key"]}), encoding="utf-8")

    old_l, old_f = os.environ.get("API_KEYS_FILE"), os.environ.get("KEYS_FILE")
    os.environ["API_KEYS_FILE"] = str(legacy)
    os.environ["KEYS_FILE"] = str(flat)
    try:
        s = Settings()
        # keys.json (новый формат) важнее api_keys.json (старого)
        assert s.kinopoisk_keys == ["new-key"]
    finally:
        for key, old in (("API_KEYS_FILE", old_l), ("KEYS_FILE", old_f)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


# ---------- интеграционно: эндпоинт поиска с фейковым провайдером ----------

FILM_435 = {
    "kinopoiskId": 435, "nameRu": "Незнакомец по ID",
    "nameOriginal": "Stranger by id", "type": "FILM", "year": 2024,
    "genres": [{"genre": "триллер"}], "countries": [{"country": "США"}],
    "ratingKinopoisk": 7.5, "posterUrl": "https://img.kp/id.jpg",
    "coverUrl": "https://img.kp/id-wide.jpg", "description": "Полная карточка",
}


class FakeProvider:
    """Провайдер с записанными ответами — сеть не нужна.

    film() честно отдаёт ПО ЗАПРОШЕННОМУ id (нужен для детерминированных
    подсчётов вызовов), счётчики ведутся по id.
    """

    def __init__(self, fail=False):
        self.search_calls = 0
        self.film_calls: dict[int, int] = {}
        self.fail = fail

    async def search_films(self, keyword, page=1):
        self.search_calls += 1
        if self.fail:
            raise RuntimeError("api down")
        return RAW_SEARCH["films"]

    async def film(self, kp_id):
        try:
            kp = int(kp_id)
        except (TypeError, ValueError):
            kp = 0
        self.film_calls[kp] = self.film_calls.get(kp, 0) + 1
        if self.fail:
            raise RuntimeError("api down")
        if kp == 435:
            return dict(FILM_435)
        # для остальных — «полная карточка» с тем же id
        return {
            "kinopoiskId": kp, "nameRu": f"Фильм {kp}", "type": "FILM",
            "year": 2024, "genres": [{"genre": "драма"}],
            "countries": [{"country": "США"}], "ratingKinopoisk": 5.5,
            "coverUrl": f"https://img.kp/{kp}-wide.jpg",
            "description": "Полная карточка",
        }

    async def close(self):
        pass

    @staticmethod
    def normalize_film(f):
        return KinopoiskProvider.normalize_film(f)


async def _wait_for(predicate, timeout: float = 10.0) -> bool:
    """Поллинг-ожидание (для фоновой дозаправки)."""
    for _ in range(int(timeout / 0.1)):
        await asyncio.sleep(0.1)
        if await predicate():
            return True
    return await predicate()


async def run():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)

            fake = FakeProvider()
            kps._provider = fake
            kps._provider_failed = False
            try:
                # 1) запроса нет в БД → внешний поиск находит и ПИШЕТ в БД
                r = await client.get("/api/v1/search", params={"q": "незнакомец"})
                assert r.status_code == 200, r.text
                data = r.json()
                titles = [t["title"] for t in data["titles"]["items"]]
                assert "Незнакомец" in titles, data
                assert "Незнакомцы" in titles, data
                assert fake.search_calls == 1, fake.search_calls

                async with get_sessionmaker()() as db:
                    row = (await db.execute(
                        select(Title).where(Title.slug == "kp:111")
                    )).scalar_one_or_none()
                    assert row is not None, "новый тайтл не записан в БД"
                    assert row.kind == "film"
                    assert row.poster_url == "https://img.kp/111.jpg"
                    assert row.duration_min == 112
                    assert row.vote_count == 1200
                    ext = {e.source: e.value for e in row.external}
                    assert ext.get("kinopoisk") == "111"
                    assert ext.get("imdb") == "tt1111111"
                    assert {g.name_ru for g in row.genres} == {"триллер", "драма"}
                    assert {c.name_ru for c in row.countries} == {"США"}

                # 2) кэш: провайдер «умер» — выдача та же, в API не ходим
                dead = FakeProvider(fail=True)
                kps._provider = dead
                r = await client.get("/api/v1/search", params={"q": "незнакомец"})
                data = r.json()
                titles = [t["title"] for t in data["titles"]["items"]]
                assert "Незнакомец" in titles, data
                assert dead.search_calls == 0, "кэш не сработал — пошли в API"

                # 3) кэш сброшен, провайдер мёртв → найденное отдаётся из БД
                async with get_sessionmaker()() as db:
                    await db.execute(delete(CacheEntry))
                    await db.commit()
                r = await client.get("/api/v1/search", params={"q": "незнакомец"})
                data = r.json()
                titles = [t["title"] for t in data["titles"]["items"]]
                assert "Незнакомец" in titles, data
                assert "Незнакомцы" in titles, data

                # 4) дублей не появилось (повторные поиски не плодят записи)
                kps._provider = fake
                await client.get("/api/v1/search", params={"q": "незнакомец"})
                async with get_sessionmaker()() as db:
                    rows = (await db.execute(
                        select(Title).where(Title.slug == "kp:111")
                    )).scalars().all()
                assert len(rows) == 1, "появился дубль тайтла"

                # 5) голый ID Кинопоиска → карточка по ID (film, не поиск)
                searches_before = fake.search_calls
                r = await client.get("/api/v1/search", params={"q": "435"})
                data = r.json()
                titles = [t["title"] for t in data["titles"]["items"]]
                assert "Незнакомец по ID" in titles, data
                assert fake.search_calls == searches_before, "должен быть film-by-id, не поиск"
                assert fake.film_calls.get(435) == 1, fake.film_calls

                # ссылка Кинопоиска — тоже карточка по ID
                r = await client.get("/api/v1/search", params={"q": "kinopoisk.ru/film/435/"})
                data = r.json()
                assert [t["title"] for t in data["titles"]["items"]] == ["Незнакомец по ID"]
                assert fake.film_calls.get(435) == 1, "карточка 435 должна быть из кэша"

                # 6) полный режим (страница поиска фронта) — без дублей id
                r = await client.get("/api/v1/search", params={"q": "незнакомец", "full": "1"})
                data = r.json()
                assert data["titles"]["count"] >= 3, data
                ids = [t["id"] for t in data["titles"]["items"]]
                assert len(ids) == len(set(ids)), "дубли в выдаче"

                # 7) фоновая дозаправка: новые тайтлы получают полные карточки
                async def enriched_111():
                    async with get_sessionmaker()() as db:
                        row = (await db.execute(
                            select(Title).where(Title.slug == "kp:111")
                        )).scalar_one_or_none()
                        return row is not None and bool((row.extra or {}).get("kp_enriched"))

                async def enriched_435():
                    async with get_sessionmaker()() as db:
                        row = (await db.execute(
                            select(Title).where(Title.slug == "kp:435")
                        )).scalar_one_or_none()
                        return (
                            row is not None
                            and bool((row.extra or {}).get("kp_enriched"))
                            and (row.wide_urls or [None])[0] == "https://img.kp/id-wide.jpg"
                        )

                assert await _wait_for(enriched_111), "дозаправка kp:111 не отработала"
                assert await _wait_for(enriched_435), "дозаправка kp:435 не отработала"

            finally:
                kps._provider = None
                kps._provider_failed = False
                kps._enriching.clear()

    print("KINOPOISK SEARCH OK — все проверки прошли")


def test_kinopoisk_search():
    """pytest-обёртка: внешний поиск на SQLite (своя пересадка таблиц)."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")


if __name__ == "__main__":
    test_kinopoisk_search()
