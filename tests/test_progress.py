"""Прогресс просмотра («Продолжить просмотр»): запись, лимит 30,
не затирание позиции iframe, удаление крестиком, досмотренный фильм.

Запуск: python -m pytest tests/test_progress.py -q
"""
import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-progress.db"
os.environ["MODULES"] = "auth,users,catalog,players,spaces,mylist,comments,collections,plus,admin"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["ADMIN_KEY"] = "smoke-admin-key"
os.environ["WATCH_HISTORY_MAX"] = "30"

import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Title  # noqa: E402
from app.models.players import WatchProgress  # noqa: E402

TMP = tempfile.mkdtemp()


async def seed() -> dict:
    """1 сериал + 40 фильмов: хватит на переполнение лимита истории."""
    async with get_sessionmaker()() as db:
        anime = Title(slug="kp:1", kind="anime", name_ru="Атака титанов",
                      name_orig="Shingeki no Kyojin", year=2013, release_status="done",
                      rating=9.0, popularity=90, vote_count=90000,
                      poster_url="https://example.com/a.jpg", description="...")
        db.add(anime)
        await db.commit()
        first_film = None
        for i in range(40):
            f = Title(slug=f"kp:f{i}", kind="film", name_ru=f"Фильм {i}",
                      name_orig=f"Film {i}", year=2000 + i % 20, release_status="done",
                      rating=7.0, popularity=10, vote_count=100,
                      poster_url="https://example.com/f.jpg", description="...")
            db.add(f)
            if i == 0:
                first_film = f
        await db.commit()
        return {"anime": anime.id, "first_film": first_film.id, "last_film": f.id}


async def run() -> None:
    get_settings.cache_clear()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            ids = await seed()

            r = await client.post("/api/v1/auth/register", json={
                "email": "danil@example.com", "password": "secret123", "handle": "danil"})
            assert r.status_code == 200, r.text
            auth = {"Authorization": f"Bearer {r.json()['accessToken']}"}

            # ---- без входа прогресс недоступен ----
            r = await client.put(f"/api/v1/players/progress/{ids['anime']}",
                                 json={"pct": 0.2})
            assert r.status_code == 401, r.text

            # ---- запись: сериал с позицией ----
            r = await client.put(f"/api/v1/players/progress/{ids['anime']}", headers=auth,
                                 json={"source": "anilibria", "season": 1,
                                       "episode": 5, "voice": "AniLibria", "pct": 0.42})
            assert r.status_code == 200, r.text
            r = await client.get(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            assert r.json()["pct"] == 0.42 and r.json()["ep"] == 5, r.text

            # ---- время от плеера (сек): хранится и возвращается для
            #      возобновления; pct вычисляется из time/duration точнее ----
            r = await client.put(f"/api/v1/players/progress/{ids['anime']}", headers=auth,
                                 json={"source": "anilibria", "season": 1, "episode": 5,
                                       "voice": "AniLibria", "time": 754, "duration": 1440})
            assert r.status_code == 200, r.text
            r = await client.get(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            j = r.json()
            assert j["time"] == 754 and j["duration"] == 1440, j
            assert abs(j["pct"] - 754 / 1440) < 0.01, f"pct из времени: {j['pct']}"

            # ---- iframe (pct=None): позиция не затирается ----
            r = await client.put(f"/api/v1/players/progress/{ids['anime']}", headers=auth,
                                 json={"source": "kodik", "season": 1,
                                       "episode": 6, "voice": None, "pct": None})
            assert r.status_code == 200, r.text
            r = await client.get(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            # позиция жива (последняя — из времени плеера) и не обнулилась
            assert abs(r.json()["pct"] - 754 / 1440) < 0.01, "позиция затёрлась!"
            assert r.json()["time"] == 754, r.json()
            assert r.json()["ep"] == 6, r.text                     # серия обновилась

            # ---- лимит 30: 40 фильмов по чуть-чуть — остаются последние 30 ----
            async with get_sessionmaker()() as db:
                film_ids = (await db.execute(
                    __import__("sqlalchemy").select(Title.id).where(Title.kind == "film")
                    .order_by(Title.id)
                )).scalars().all()
            for i, fid in enumerate(film_ids):
                r = await client.put(f"/api/v1/players/progress/{fid}", headers=auth,
                                     json={"source": "alloha", "pct": 0.01 * (i + 1)})
                assert r.status_code == 200, r.text
            async with get_sessionmaker()() as db:
                count = len((await db.execute(
                    __import__("sqlalchemy").select(WatchProgress.title_id)
                )).scalars().all())
            assert count == 30, f"лимит не работает: {count}"
            # самый первый фильм вытеснен, последний остался
            r = await client.get(f"/api/v1/players/progress/{film_ids[0]}", headers=auth)
            assert r.json() is None, "старая запись не вытеснилась"
            r = await client.get(f"/api/v1/players/progress/{film_ids[-1]}", headers=auth)
            assert r.json()["pct"] > 0, r.text

            # ---- досмотренный фильм уходит из «продолжить» ----
            r = await client.put(f"/api/v1/players/progress/{film_ids[-1]}", headers=auth,
                                 json={"source": "alloha", "pct": 0.99})
            assert r.status_code == 200 and r.json().get("removed"), r.text
            r = await client.get(f"/api/v1/players/progress/{film_ids[-1]}", headers=auth)
            assert r.json() is None, "досмотренный фильм остался в истории"

            # ---- «Продолжить просмотр»: статус «Просмотрено» убирает тайтл ----
            r = await client.put(f"/api/v1/players/progress/{film_ids[1]}", headers=auth,
                                 json={"source": "alloha", "pct": 0.35})
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/spaces/home", headers=auth)
            cont_ids = [int(c["t"]["id"]) for c in r.json()["cont"]]
            assert film_ids[1] in cont_ids, "тайтл с прогрессом не попал в «Продолжить»"
            r = await client.put(f"/api/v1/mylist/{film_ids[1]}", headers=auth,
                                 json={"status": "watched"})
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/spaces/home", headers=auth)
            cont_ids = [int(c["t"]["id"]) for c in r.json()["cont"]]
            assert film_ids[1] not in cont_ids, "просмотренный тайтл остался в «Продолжить»"

            # ---- крестик: DELETE убирает запись ----
            r = await client.delete(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            assert r.status_code == 200, r.text
            r = await client.get(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            assert r.json() is None, r.text
            # повторный DELETE не падает
            r = await client.delete(f"/api/v1/players/progress/{ids['anime']}", headers=auth)
            assert r.status_code == 200, r.text

            # ---- чужого тайтла нет ----
            r = await client.put("/api/v1/players/progress/99999", headers=auth,
                                 json={"pct": 0.1})
            assert r.status_code == 404, r.text

    print("OK: прогресс просмотра — запись/лимит/iframe/удаление")


def test_progress():
    asyncio.run(run())
    try:
        os.remove("test-progress.db")
    except OSError:
        pass


if __name__ == "__main__":
    test_progress()
