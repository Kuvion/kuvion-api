"""Механизм каталога и главной — как в старой версии сайта.

Перенос _SORT_SQL старого catalog_store: COALESCE-схема, где NULL/пусто
= 0 = КОНЕЦ выдачи. Проверяем на SQLite (та же семантика ORDER BY):
  • «по рейтингу» — тайтлы БЕЗ рейтинга в конце (раньше NULLs-first
    в PostgreSQL вылезали первыми);
  • «популярные» — по голосам TMDB; kodik-минималки без голосов
    (индийские сериалы) уходят в самый конец каталога;
  • «по году» — записи без года в конце;
  • ряды главной строятся по правилам HOME_SECTIONS старой версии.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"

import httpx  # noqa: E402

from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Title  # noqa: E402


async def seed() -> None:
    async with get_sessionmaker()() as db:
        rows = [
            # голоса есть, рейтинг есть
            Title(slug="kp:1", kind="film", name_ru="Голосастый хит", year=2019,
                  rating=7.9, vote_count=5000),
            # больше голосов, но рейтинг ниже — в «популярных» выше по голосам
            Title(slug="kp:2", kind="film", name_ru="Ещё популярнее", year=2021,
                  rating=6.5, vote_count=9000),
            # рейтинг высокий, голосов мало — первый в «по рейтингу»
            Title(slug="kp:3", kind="film", name_ru="Шедевр", year=1998,
                  rating=8.9, vote_count=300),
            # kodik-минималка: ни голосов, ни рейтинга, ни года — «индийский сериал»
            Title(slug="kodik:777", kind="serial", name_ru="Индийский сериал"),
            # без рейтинга, но с голосами — в «по рейтингу» после всех рейтинговых
            Title(slug="kp:4", kind="serial", name_ru="Сериал без оценки", year=2024,
                  vote_count=800),
            # без года
            Title(slug="kp:5", kind="film", name_ru="Без года", rating=7.0,
                  vote_count=100),
        ]
        db.add_all(rows)
        await db.commit()


async def run() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            await seed()

            # ---- «по рейтингу»: без рейтинга — В КОНЦЕ (баг NULLs-first) ----
            r = await client.get("/api/v1/titles", params={"sort": "rating", "limit": 10})
            names = [c["title"] for c in r.json()["items"]]
            assert names[0] == "Шедевр", names
            assert names.index("Сериал без оценки") > names.index("Шедевр"), names
            # индийский сериал (без рейтинга вовсе) — самый последний
            assert names[-1] == "Индийский сериал", names

            # ---- «популярные»: по голосам; kodik-минималки в самом конце ----
            r = await client.get("/api/v1/titles", params={"sort": "pop", "limit": 10})
            names = [c["title"] for c in r.json()["items"]]
            assert names[0] == "Ещё популярнее", names     # голосов больше всех
            assert names[1] == "Голосастый хит", names
            # первичный ключ — голоса (рейтинг только добор, как в старой версии):
            # 800 голосов без оценки выше, чем 300 голосов с рейтингом
            assert names.index("Сериал без оценки") < names.index("Шедевр"), names
            assert names[-1] == "Индийский сериал", names  # ни голосов, ни рейтинга

            # ---- «по году»: свежие сверху, без года — в конце ----
            r = await client.get("/api/v1/titles", params={"sort": "year", "limit": 10})
            names = [c["title"] for c in r.json()["items"]]
            assert names[0] == "Сериал без оценки", names   # 2024
            assert names[-1] == "Индийский сериал", names    # года нет вообще

            # ---- стабильная пагинация: сортировка детерминирована ----
            r1 = await client.get("/api/v1/titles", params={"sort": "pop", "page": 1, "limit": 3})
            r2 = await client.get("/api/v1/titles", params={"sort": "pop", "page": 2, "limit": 3})
            page1 = [c["id"] for c in r1.json()["items"]]
            page2 = [c["id"] for c in r2.json()["items"]]
            assert len(set(page1) & set(page2)) == 0, (page1, page2)

            # ---- главная: ряды как HOME_SECTIONS старой версии ----
            r = await client.get("/api/v1/spaces/home")
            assert r.status_code == 200, r.text
            rows = r.json()["rows"]
            # порядок ключей = порядок рядов старой версии
            assert list(rows) == ["trend", "popular", "top", "new",
                                 "series", "topSeries", "anime"], list(rows)
            # в рядах не бывает карточек без голосов/рейтинга (kodik-минималки)
            for key, items in rows.items():
                for card in items:
                    assert card["title"] != "Индийский сериал", (key, card)
            # «Новинки» — только свежие по году
            for card in rows["new"]:
                assert card["year"] and card["year"] >= 2024, card
            # hero — верхушка популярного
            assert r.json()["hero"][0]["title"] == "Ещё популярнее", r.json()["hero"]

            print("CATALOG SORTS OK — все проверки прошли")


def test_catalog_sorts():
    """pytest-обёртка: сортировки каталога + механизм главной на SQLite."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")


if __name__ == "__main__":
    test_catalog_sorts()
