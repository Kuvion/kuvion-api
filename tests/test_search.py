"""Поиск: нормализация/скоринг (юнит) + эндпоинт /api/v1/search на SQLite.

Нечёткий поиск по опечаткам на PostgreSQL использует pg_trgm (в тестах
SQLite этот путь отключён — скоринг проверяем юнит-тестами), а вот
нормализованный блоб, регистр, alt_names и внешние ID проверяются тут
полностью: именно они ломались из-за локали БД (lower() для кириллицы).
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"

import httpx  # noqa: E402

from app.core.db import Base, backfill_search_blobs, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Genre, Person, Title, TitleCountry, TitleGenre  # noqa: E402
from app.models.catalog import Country  # noqa: E402
from app.services.normalize import build_search_blob, normalize_title, score_name  # noqa: E402


# ---------- юнит: нормализация и скоринг ----------

def test_normalize_title_strips_punctuation_cyrillic():
    assert normalize_title("Дюна: Часть вторая") == "дюначастьвторая"
    assert normalize_title("Attack on Titan!") == "attackontitan"


def test_build_search_blob_joins_all_names():
    blob = build_search_blob("Дюна", "Dune", alt=["Планета Дюны", "Dune: Part One"])
    assert blob == "дюна dune планетадюны dunepartone"


def test_score_name_levels():
    assert score_name("дюна", "дюна") == 100          # точное
    assert score_name("дюн", "дюна") == 94           # префикс
    assert score_name("юна", "дюначастьвторая") == 88  # подстрока
    # название целиком внутри запроса («полное название + шум вокруг»)
    assert score_name("дюначастьвтораясмотреть", "дюначастьвторая") == 78


def test_score_name_typo_tolerance():
    # опечатка в длинном названии — порог мягкий (0.62)
    assert score_name("интерстелар", "интерстеллар") > 0
    assert score_name("атакатитанов", "атакатитанв") > 0
    # короткое несовпадение — порог строгий (0.82): мусор не проходит
    assert score_name("дюна", "матрица") == 0


def test_score_name_empty():
    assert score_name("", "дюна") == 0
    assert score_name("дюна", "") == 0


# ---------- интеграционно: эндпоинт на SQLite ----------

async def seed() -> None:
    async with get_sessionmaker()() as db:
        g = Genre(slug="scifi", name_ru="Фантастика", kind="title")
        db.add(g)
        await db.flush()

        dune = Title(
            slug="kp:1064169", kind="film", name_ru="Дюна", name_orig="Dune",
            alt_names=["Планета Дюны"], year=2021, popularity=100,
        )
        db.add(dune)
        await db.flush()
        db.add(TitleGenre(title_id=dune.id, genre_id=g.id))
        db.add(ExternalId(title_id=dune.id, source="kinopoisk", value="1064169"))

        inter = Title(
            slug="kp:258687", kind="film", name_ru="Интерстеллар",
            name_orig="Interstellar", year=2014, popularity=90,
        )
        db.add(inter)
        await db.flush()
        db.add(TitleGenre(title_id=inter.id, genre_id=g.id))

        usa = Country(name_ru="США")
        db.add(usa)
        await db.flush()
        db.add(TitleCountry(title_id=inter.id, country_id=usa.id))

        db.add(Person(slug="person-mikasa", name_ru="Микаса Аккерман", name_orig="Mikasa Ackerman"))
        await db.commit()


async def run() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            await seed()

            # русский поиск в нижнем регистре — раньше не работал из-за
            # локали БД (SQL lower() не опускает кириллицу)
            r = await client.get("/api/v1/search", params={"q": "дюна"})
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["titles"]["count"] == 1, data
            assert data["titles"]["items"][0]["title"] == "Дюна", data

            # ВЕРХНИЙ регистр тоже находит
            r = await client.get("/api/v1/search", params={"q": "ДЮНА"})
            assert r.json()["titles"]["count"] == 1, r.json()

            # альтернативное название (alt_names) — раньше не искалось вообще
            r = await client.get("/api/v1/search", params={"q": "планета дюны"})
            assert r.json()["titles"]["count"] == 1, r.json()
            assert r.json()["titles"]["items"][0]["title"] == "Дюна", r.json()

            # оригинальное название
            r = await client.get("/api/v1/search", params={"q": "interstellar"})
            assert r.json()["titles"]["count"] == 1, r.json()

            # поиск по ID Кинопоиска (как раньше)
            r = await client.get("/api/v1/search", params={"q": "1064169"})
            data = r.json()
            assert data["titles"]["count"] == 1, data
            assert data["titles"]["items"][0]["title"] == "Дюна", data

            # ссылка Кинопоиска
            r = await client.get("/api/v1/search", params={"q": "kinopoisk.ru/film/1064169/"})
            assert r.json()["titles"]["count"] == 1, r.json()

            # пустой запрос — группы с нулями
            r = await client.get("/api/v1/search", params={"q": "   "})
            data = r.json()
            assert data["titles"]["count"] == 0 and data["titles"]["items"] == []
            assert data["manga"]["count"] == 0 and data["persons"]["count"] == 0

            # мусорный запрос (только пунктуация)
            r = await client.get("/api/v1/search", params={"q": "!!!"})
            assert r.json()["titles"]["count"] == 0

            # персоны — тоже по блобу, в нижнем регистре
            r = await client.get("/api/v1/search", params={"q": "микаса"})
            assert r.json()["persons"]["count"] == 1, r.json()

            # q в каталоге /titles (поисковая строка панели фильтров)
            r = await client.get("/api/v1/titles", params={"q": "дюна"})
            assert len(r.json()["items"]) == 1, r.json()
            r = await client.get("/api/v1/titles", params={"q": "планета дюны"})
            assert len(r.json()["items"]) == 1, r.json()

            # фильтр по жанру в нижнем регистре (Python-side matching)
            r = await client.get("/api/v1/titles", params={"genre": "фантастика"})
            assert len(r.json()["items"]) == 2, r.json()
            r = await client.get("/api/v1/titles", params={"genre": "ФАНТАСТИКА"})
            assert len(r.json()["items"]) == 2, r.json()
            # жанр + поиск вместе
            r = await client.get("/api/v1/titles", params={"genre": "фантастика", "q": "дюна"})
            assert len(r.json()["items"]) == 1, r.json()

            # фильтр по стране в нижнем регистре
            r = await client.get("/api/v1/titles", params={"country": "сша"})
            assert len(r.json()["items"]) == 1, r.json()
            assert r.json()["items"][0]["title"] == "Интерстеллар", r.json()
            # исключение страны
            r = await client.get("/api/v1/titles", params={"exclude_country": "сша"})
            assert len(r.json()["items"]) == 1
            assert r.json()["items"][0]["title"] == "Дюна", r.json()

            # ---------- опечатка «без ъ»: нечёткие кандидаты мержатся ----------
            # к LIKE-подстрочным ВСЕГДА, а не только при пустой выдаче
            # (как в старом каталоге): иначе единственная точная подстрока
            # («Сверх/Естественное» — там ъ нет в названии) глушит фолбэк,
            # и настоящее «Сверхъестественное» не попадает в выдачу
            async with get_sessionmaker()() as db:
                db.add(Title(
                    slug="kp:178707", kind="serial", name_ru="Сверхъестественное",
                    name_orig="Supernatural", year=2005, popularity=80,
                ))
                db.add(Title(
                    slug="kp:5072576", kind="film", name_ru="Сверх/Естественное",
                    name_orig="Supernatural Academy", year=2022, popularity=70,
                ))
                await db.commit()

            r = await client.get("/api/v1/search", params={"q": "сверхестественное"})
            titles = [t["title"] for t in r.json()["titles"]["items"]]
            assert "Сверхъестественное" in titles, r.json()
            assert "Сверх/Естественное" in titles, r.json()
            assert titles[0] == "Сверх/Естественное", r.json()  # точное совпадение выше

            # ---------- бэкфилл: search_blob=NULL (миграция старой базы) ----------
            from sqlalchemy import update

            async with get_sessionmaker()() as db:
                dune_row = (await db.execute(
                    Title.__table__.select().where(Title.name_ru == "Дюна")
                )).first()
                await db.execute(
                    update(Title).where(Title.name_ru == "Дюна").values(search_blob=None)
                )
                await db.commit()

            # блоб пуст → LIKE не находит, но Python-фолбэк скорит сами
            # названия — тайтл всё равно находится: поиск не зависит от
            # того, проснулся ли слушатель блоба при core-обновлении
            r = await client.get("/api/v1/search", params={"q": "дюна"})
            assert r.json()["titles"]["count"] == 1, r.json()

            filled = await backfill_search_blobs()
            assert filled == 1, filled

            r = await client.get("/api/v1/search", params={"q": "дюна"})
            assert r.json()["titles"]["count"] == 1, r.json()

    print("SEARCH OK — все проверки прошли")


def test_search():
    """pytest-обёртка: поиск на SQLite (как test_smoke, своя пересадка таблиц)."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")


if __name__ == "__main__":
    test_search()
