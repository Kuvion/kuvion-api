#!/usr/bin/env python3
"""Интеграционная проверка: мок TMDB → сеялка → spaces/home + плееры + kinobox."""
import asyncio
import os
import sys

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-integ.db"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["TMDB_TOKEN"] = "test-key"

sys.path.insert(0, ".")

import httpx  # noqa: E402
from app.core.db import Base, dispose, get_engine  # noqa: E402
from app.main import app  # noqa: E402


def _fake_item(mid, name, kind, media_type, year=2024, pop=100, genres=None, jp=False):
    return {
        "name_ru": name, "name_orig": name, "kind": kind, "format": "tv" if media_type == "tv" else "movie",
        "media_type": media_type, "year": year, "poster": f"https://img/{mid}.jpg",
        "backdrop": f"https://img/{mid}w.jpg", "description": f"Описание {name}",
        "genres": genres or [], "tmdb_id": str(mid), "rating": 8.0, "popularity": pop,
    }


async def main() -> None:
    # мокаем провайдер TMDB до первого запуска сеялки
    import app.providers.tmdb as tmdb_mod

    items = {
        "trending": [_fake_item(1, "Дюна 2", "film", "movie", 2024, 900, ["Фантастика"]),
                     _fake_item(2, "Дом Дракона", "serial", "tv", 2022, 800, ["Фантастика и фэнтези"])],
        "popular": [_fake_item(1, "Дюна 2", "film", "movie", 2024, 900, ["Фантастика"]),
                    _fake_item(3, "Барби", "film", "movie", 2023, 700, ["Комедия"])],
        "top": [_fake_item(4, "Начало", "film", "movie", 2010, 500, ["Фантастика", "Боевик"])],
        "new": [_fake_item(5, "Головоломка 2", "cartoon", "movie", 2024, 650, ["Мультфильм"])],
        "series": [_fake_item(2, "Дом Дракона", "serial", "tv", 2022, 800)],
        "topSeries": [_fake_item(6, "Во все тяжкие", "serial", "tv", 2008, 400)],
        "anime": [_fake_item(7, "Кайдзю №8", "anime", "tv", 2024, 300, ["Мультфильм"])],
    }

    async def fake_home_lists(self, limit=20):
        return items

    async def fake_external_ids(self, tmdb_id, media_type):
        return {"imdb_id": "tt%s" % tmdb_id, "kinopoisk_id": "100%s" % tmdb_id}

    tmdb_mod.TmdbProvider.home_lists = fake_home_lists
    tmdb_mod.TmdbProvider.external_ids = fake_external_ids

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            # lifespan сам вызовет seed_if_empty (каталог пуст) — ждём задачу
            from app.core.db import get_sessionmaker
            from app.models.catalog import Title
            from sqlalchemy import select

            await asyncio.sleep(0.3)
            async with get_sessionmaker()() as db:
                titles = (await db.scalars(select(Title))).all()
                print("titles seeded:", len(titles))
                for t in sorted(titles, key=lambda x: -x.popularity)[:4]:
                    print("  ", t.slug, "|", t.kind, "|", t.name_ru, "| pop", t.popularity)
                assert len(titles) == 7, len(titles)

            # главная из реальных данных
            r = await client.get("/api/v1/spaces/home")
            home = r.json()
            assert r.status_code == 200, r.text
            print("home hero:", [h["title"] for h in home["hero"][:3]])
            print("home rows:", {k: len(v) for k, v in home["rows"].items()})
            assert home["hero"], home
            assert home["rows"]["trend"], home
            hero_id = home["hero"][0]["id"]

            # карточка с kinopoisk_id → kinobox виртуальный
            r = await client.get(f"/api/v1/titles/{hero_id}/players")
            srcs = {s["id"]: s for s in r.json()["items"]}
            print("players:", list(srcs))
            assert "kinobox" in srcs, srcs

            r = await client.post("/api/v1/players/resolve", json={
                "title_id": int(hero_id), "source": "kinobox"})
            assert r.status_code == 200, r.text
            print("kinobox resolve:", r.json())
            assert r.json()["kind"] == "kinobox" and r.json()["kinopoisk_id"]

            # карточка без kinopoisk_id не отдаёт kinobox... все наши моки
            # имеют kp — проверяем плееры реестра
            r = await client.get("/api/v1/players/sources")
            order = [s["id"] for s in r.json()["items"]]
            print("registry:", order[:6])
            assert order[:4] == ["alloha", "kodik", "kinobox", "anilibria"], order

    await dispose()
    if os.path.exists("test-integ.db"):
        os.remove("test-integ.db")
    print("INTEGRATION OK")


asyncio.run(main())
