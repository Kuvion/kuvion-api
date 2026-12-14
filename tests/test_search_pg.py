"""Нечёткий поиск по опечаткам на PostgreSQL + pg_trgm (word_similarity).

Запускается ТОЛЬКО при заданном KUVION_TEST_PG_URL (например
postgresql+asyncpg://postgres@127.0.0.1:5433/kuvion_test): на SQLite
pg_trgm-ветка отключена (см. _trgm_fuzzy), поэтому общий прогон этот файл
пропускает. Проверяет главный кейс: «сверхестественное» без ъ находит
«Сверхъестественное», мусор — не находит.
"""
import asyncio
import os

PG_URL = os.environ.get("KUVION_TEST_PG_URL", "")

if not PG_URL:
    import pytest

    pytest.skip("KUVION_TEST_PG_URL не задан — pg_trgm только на PostgreSQL",
                allow_module_level=True)

os.environ["DATABASE_URL"] = PG_URL
os.environ.setdefault(
    "MODULES",
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin",
)
os.environ.setdefault("SECRET_KEY", "test-secret")

import httpx  # noqa: E402

from app.core.db import Base, create_all, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Title  # noqa: E402

from sqlalchemy import delete  # noqa: E402


async def run() -> None:
    await create_all()          # + расширение pg_trgm и индекс (ensure_search_support)
    sm = get_sessionmaker()
    async with sm() as db:
        # чистим только свои строки (база может быть тестовая, но не пустая)
        await db.execute(delete(Title).where(Title.slug.like("fz:%")))
        db.add(Title(slug="fz:1", kind="serial", name_ru="Сверхъестественное",
                     name_orig="Supernatural",
                     alt_names=["Supernatural The Series", "Сверхъестественное 15 сезон",
                                "Supernatural 2005", "The Winchesters Supernatural"],
                     year=2005, vote_count=4125, rating=7.9))
        db.add(Title(slug="fz:2", kind="anime", name_ru="Атака титанов",
                     name_orig="Shingeki no Kyojin",
                     alt_names=["Attack on Titan", "進撃の巨人"],
                     year=2013, vote_count=18000, rating=8.6))
        await db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            # пропущенная буква ъ — раньше пусто (similarity 0.26 < 0.3)
            r = await client.get("/api/v1/search", params={"q": "сверхестественное"})
            assert r.status_code == 200, r.text
            titles = r.json()["titles"]["items"]
            assert any(t["title"] == "Сверхъестественное" for t in titles), \
                f"пропущенная буква не находится: {[t['title'] for t in titles]}"
            assert r.json()["titles"]["count"] > 0, "count не синхронизирован с items"

            # правильное написание — как раньше, через подстроку
            r = await client.get("/api/v1/search", params={"q": "сверхъестественное"})
            assert any(t["title"] == "Сверхъестественное"
                       for t in r.json()["titles"]["items"])

            # опечатка в другом слове (а↔ы) + склейка слов нормализацией
            r = await client.get("/api/v1/search", params={"q": "атыка титанов"})
            assert any(t["title"] == "Атака титанов"
                       for t in r.json()["titles"]["items"]), \
                f"опечатка в «Атака титанов» не находится: {r.json()['titles']}"

            # мусор не находим (Python-скоринг отсекает)
            r = await client.get("/api/v1/search", params={"q": "мывкаролд"})
            assert r.json()["titles"]["items"] == [], "мусор прошёл в выдачу"

    async with sm() as db:
        await db.execute(delete(Title).where(Title.slug.like("fz:%")))
        await db.commit()
    print("PG FUZZY SEARCH OK — все проверки прошли")


def test_pg_fuzzy_search():
    asyncio.run(run())
    asyncio.run(dispose())


if __name__ == "__main__":
    test_pg_fuzzy_search()
