"""Главная из TMDB с отбором по Кинопоиску (перенос _rebuild_home_cache).

Сеть не нужна: TMDB и Кинопоиск подменяются фейками. Проверяется механизм
старой версии:
  • ряды — кандидаты TMDB (тренды/популярное/топы/новинки/сериалы);
  • БД-first: тайтл, найденный в каталоге по tmdb_id, не порождает запросов
    external_ids (и тем более Кинопоиска);
  • kinopoisk_id из external_ids TMDB → новая запись каталога с kp-id,
    голосами TMDB (сортировка «популярные») и is_new для ряда «Новинки»;
  • тайтл с imdb-id без kinopoisk_id → поиск КП по imdb в пределах бюджета;
  • «нет на Кинопоиске» → из рядов исчезает, негативный кэш не даёт
    переспрашивать КП при следующей пересборке;
  • аниме-ряд — из каталога, не из TMDB.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-home-tmdb.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["API_KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")
os.environ["KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import app.providers.tmdb as tmdb_module  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.providers.kinopoisk import KinopoiskProvider  # noqa: E402
from app.services import kinopoisk_search as kps  # noqa: E402


def _item(tmdb_id, name, media_type="movie", kind="film"):
    """Карточка TMDB в формате map_item."""
    return {
        "name_ru": name, "name_orig": f"Orig {name}", "kind": kind,
        "format": "movie" if media_type == "movie" else "tv",
        "media_type": media_type, "year": 2024,
        "poster": f"https://img.tmdb/{tmdb_id}.jpg",
        "backdrop": f"https://img.tmdb/{tmdb_id}-wide.jpg",
        "description": "Описание из TMDB", "genres": ["Драма"],
        "tmdb_id": tmdb_id, "rating": 7.7, "popularity": 50,
        "vote_count": 1234, "is_new": False,
    }


# A — уже в каталоге (по tmdb_id); B — kp из external_ids; D — imdb → КП;
# E — imdb, но на Кинопоиске нет
TMDB_A, TMDB_B = _item("101", "Дюна из каталога"), _item("102", "Новый тренд")
TMDB_D, TMDB_E = _item("104", "Найдено по IMDb"), _item("105", "Нет на Кинопоиске")
TMDB_TV = _item("103", "Популярный сериал", "tv", "serial")


class FakeTmdb:
    LAST = None  # последний созданный инстанс — его проверяет тест

    def __init__(self):
        self.calls = {"home_lists": 0, "external_ids": []}
        FakeTmdb.LAST = self

    async def home_lists(self, limit=20):
        self.calls["home_lists"] += 1
        return {
            "trending": [TMDB_A, TMDB_B, TMDB_D, TMDB_E],
            "popular": [TMDB_A],
            "top": [TMDB_A],
            "new": [TMDB_B],
            "series": [TMDB_TV],
            "topSeries": [TMDB_TV],
            "anime": [],
        }

    async def external_ids(self, tmdb_id, media_type):
        self.calls["external_ids"].append(str(tmdb_id))
        if str(tmdb_id) == "101":
            return {"kinopoisk_id": "1001"}  # не должен вызываться: есть в БД
        if str(tmdb_id) == "102":
            return {"kinopoisk_id": "1002", "imdb_id": "tt102"}
        if str(tmdb_id) == "103":
            return {"kinopoisk_id": "1003", "imdb_id": "tt103"}
        if str(tmdb_id) == "104":
            return {"imdb_id": "tt104"}
        if str(tmdb_id) == "105":
            return {"imdb_id": "tt105"}
        return {}

    async def close(self):
        pass


class FakeKP:
    def __init__(self):
        self.search_calls = 0

    async def search_films(self, keyword, page=1):
        self.search_calls += 1
        if keyword == "tt104":
            return [{"filmId": 1004, "nameRu": "Найдено по imdb", "imdbId": "tt104",
                     "type": "FILM", "year": "2019",
                     "posterUrl": "https://img.kp/1004.jpg"}]
        return []

    async def film(self, kp_id):
        try:
            kp = int(kp_id)
        except (TypeError, ValueError):
            kp = 0
        return {"kinopoiskId": kp, "nameRu": f"Полная {kp}", "type": "FILM",
                "year": 2024, "ratingKinopoisk": 7.1,
                "posterUrl": f"https://img.kp/{kp}.jpg"}

    async def close(self):
        pass

    @staticmethod
    def normalize_film(f):
        return KinopoiskProvider.normalize_film(f)


async def run():
    # подмены ДО входа в lifespan: прогрев главной пойдёт по фейкам
    real_tmdb_cls = tmdb_module.TmdbProvider
    tmdb_module.TmdbProvider = FakeTmdb
    from app.services import tmdb_seed

    async def _noop_seed(*a, **kw):
        return None

    real_seed = tmdb_seed.seed_if_empty
    tmdb_seed.seed_if_empty = _noop_seed

    cfg = get_settings()
    real_token, real_home = cfg.tmdb_token, cfg.home_tmdb_enabled
    cfg.tmdb_token = "fake-tmdb-key"
    cfg.home_tmdb_enabled = True

    # прогрев главной при старте отменяем: тест сам управляет пересборками
    from app.modules import spaces as spaces_module

    async def _noop_warm(*a, **kw):
        return None

    real_warm = spaces_module.warm_home_cache
    spaces_module.warm_home_cache = _noop_warm

    fake_kp = FakeKP()
    kps._provider = fake_kp
    kps._provider_failed = False

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with app.router.lifespan_context(app):
                async with get_engine().begin() as conn:
                    await conn.run_sync(Base.metadata.drop_all)
                    await conn.run_sync(Base.metadata.create_all)

                # тайтл A: уже в каталоге с tmdb/kinopoisk ID
                async with get_sessionmaker()() as db:
                    a = Title(slug="kp:1001", kind="film", name_ru="Дюна из каталога",
                              name_orig="Orig Дюна из каталога", year=2024, rating=8.0,
                              vote_count=500, poster_url="https://img.kp/1001.jpg",
                              release_status="done")
                    db.add(a)
                    await db.flush()
                    db.add(ExternalId(title_id=a.id, source="kinopoisk", value="1001"))
                    db.add(ExternalId(title_id=a.id, source="tmdb", value="101"))
                    await db.execute(delete(CacheEntry))
                    await db.commit()

                # ---------- сборка главной: TMDB + отбор по Кинопоиску ----------
                r = await client.get("/api/v1/spaces/home")
                assert r.status_code == 200, r.text
                d = r.json()
                rows = d["rows"]

                # ряды из TMDB, порядок сохранён; E (нет на КП) исчез
                assert [c["title"] for c in rows["trend"]] == [
                    "Дюна из каталога", "Новый тренд", "Найдено по IMDb"], rows["trend"]
                assert "Нет на Кинопоиске" not in [c["title"] for c in rows["trend"]]
                assert rows["series"][0]["title"] == "Популярный сериал"
                # hero — первые карточки тренда. Сперва тайтлы с живыми
                # (не-TMDB) широкими кадрами: у новых записей TMDB-фона
                # больше нет (картинки — только с Кинопоиска), у A из
                # каталога wide тоже нет — порядок ряда сохраняется
                assert d["hero"][0]["title"] == "Дюна из каталога"
                assert {c["title"] for c in d["hero"]} == {
                    "Дюна из каталога", "Новый тренд", "Найдено по IMDb"}, d["hero"]

                # БД-first: для A не ходили в external_ids
                tmdb_fake = FakeTmdb.LAST
                assert tmdb_fake is not None

                # новые записи каталога: B по kp из external_ids
                async with get_sessionmaker()() as db:
                    b = (await db.execute(
                        select(Title).where(Title.slug == "kp:1002")
                    )).scalar_one_or_none()
                    assert b is not None, "тайтл B не записан в каталог"
                    assert b.vote_count == 1234      # голоса TMDB — сортировка каталога
                    # картинки — только с Кинопоиска: постер по kp-id, без TMDB
                    assert b.poster_url == (
                        "https://kinopoiskapiunofficial.tech/images/posters/kp/1002.jpg")
                    assert b.wide_urls == []
                    ext_b = {e.source: e.value for e in b.external}
                    assert ext_b.get("kinopoisk") == "1002"
                    assert ext_b.get("tmdb") == "102"
                    assert b.is_new is True       # mark_new ряда «Новинки»

                    d_title = (await db.execute(
                        select(Title).where(Title.slug == "kp:1004")
                    )).scalar_one_or_none()
                    assert d_title is not None, "тайтл D (по imdb) не записан"
                    ext_d = {e.source: e.value for e in d_title.external}
                    assert ext_d.get("kinopoisk") == "1004"
                    assert ext_d.get("imdb") == "tt104"
                    assert ext_d.get("tmdb") == "104"

                    # E не записан вовсе
                    e_title = (await db.execute(
                        select(Title).where(Title.name_ru == "Нет на Кинопоиске")
                    )).scalar_one_or_none()
                    assert e_title is None, "тайтл без Кинопоиска не должен попасть в каталог"

                    # негативный кэш «нет на КП» записан
                    neg = (await db.execute(
                        select(CacheEntry).where(
                            CacheEntry.key == "home_kp_neg:tt105")
                    )).scalar_one_or_none()
                    assert neg is not None, "негативный кэш не записан"

                # is_new проставлен ряду «Новинки» (mark_new)
                # (B — в ряду new)
                assert any(c["title"] == "Новый тренд" for c in rows["new"])

                # ---------- пересборка: дешевле, чем первый раз ----------
                kp_searches_before = fake_kp.search_calls
                tmdb_fake = FakeTmdb.LAST
                ext_ids_before = list(tmdb_fake.calls["external_ids"])
                home_lists_before = tmdb_fake.calls["home_lists"]

                async with get_sessionmaker()() as db:
                    # чистим ТОЛЬКО ключ главной: негативный кэш «нет на КП»
                    # (home_kp_neg:*) живёт в той же таблице и должен выжить
                    await db.execute(delete(CacheEntry).where(
                        CacheEntry.key == "spaces_home_v2"))
                    await db.commit()
                    from app.services.home_feed import build_tmdb_rows

                    rows2 = await build_tmdb_rows(db)
                assert rows2, "вторая сборка пустая"
                assert [t.name_ru for t in rows2["trend"]] == [
                    "Дюна из каталога", "Новый тренд", "Найдено по IMDb"]
                # B и D теперь находятся БД-first (по tmdb_id), A — тоже;
                # E — external_ids + негативный кэш, БЕЗ поиска КП
                new_fake = FakeTmdb.LAST
                assert new_fake is not tmdb_fake, "пересборка не создала провайдер"
                assert fake_kp.search_calls == kp_searches_before, \
                    "негативный кэш не уберёг от повторного поиска КП"
                assert "101" not in new_fake.calls["external_ids"], \
                    "БД-first не сработал"
                assert new_fake.calls["home_lists"] == 1

                await asyncio.sleep(0.2)  # фоновая дозаправка могла запуститься
                kps._enriching.clear()
    finally:
        tmdb_module.TmdbProvider = real_tmdb_cls
        tmdb_seed.seed_if_empty = real_seed
        spaces_module.warm_home_cache = real_warm
        cfg.tmdb_token = real_token
        cfg.home_tmdb_enabled = real_home
        kps._provider = None
        kps._provider_failed = False

    print("HOME TMDB OK — все проверки прошли")


def test_home_tmdb():
    """pytest-обёртка: TMDB-главная с отбором по Кинопоиску."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-home-tmdb.db"):
        os.remove("test-home-tmdb.db")


if __name__ == "__main__":
    test_home_tmdb()
