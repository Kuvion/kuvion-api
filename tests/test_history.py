"""«История» просмотров: запись через прогресс, лимит ~30, досмотренный
фильм остаётся, крестик и полная очистка; фильмография актёра — полный
список с Кинопоиска (extra["kp_films"]), заглушки kp:<id> со ссылками.

Запуск: python -m pytest tests/test_history.py -q
"""
import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-history.db"
os.environ["MODULES"] = "auth,users,catalog,players,spaces,mylist,comments,collections,plus,admin"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["ADMIN_KEY"] = "smoke-admin-key"
os.environ["WATCH_HISTORY_MAX"] = "30"

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Person, Title  # noqa: E402
from app.models.social import WatchHistory  # noqa: E402

TMP = tempfile.mkdtemp()


async def seed() -> dict:
    """1 сериал + 35 фильмов + актриса с фильмографией Кинопоиска."""
    async with get_sessionmaker()() as db:
        anime = Title(slug="kp:1", kind="anime", name_ru="Атака титанов",
                      name_orig="Shingeki no Kyojin", year=2013, release_status="done",
                      rating=9.0, popularity=90, vote_count=90000,
                      poster_url="https://example.com/a.jpg", description="...")
        db.add(anime)
        in_catalog = Title(slug="kp:700", kind="film", name_ru="Титаник",
                            name_orig="Titanic", year=1997, release_status="done",
                            rating=8.0, popularity=10, vote_count=100,
                            poster_url="https://example.com/t.jpg", description="...")
        db.add(in_catalog)
        await db.commit()
        last_film = None
        for i in range(35):
            f = Title(slug=f"kp:h{i}", kind="film", name_ru=f"Фильм {i}",
                      name_orig=f"Film {i}", year=2000 + i % 20, release_status="done",
                      rating=7.0, popularity=10, vote_count=100,
                      poster_url="https://example.com/f.jpg", description="...")
            db.add(f)
            last_film = f
        # актриса: 2 работы — одна есть в каталоге (kp:700), другой нет (kp:777)
        person = Person(slug="kp-person:15", name_ru="Кейт Уинслет",
                        name_orig="Kate Winslet", kind="people",
                        photo_url="https://example.com/kate.jpg",
                        description="Британская актриса.",
                        extra={
                            "kp_staff_id": "15", "profession": "Актриса",
                            "kp_films": [
                                {"kp": "700", "name": "Титаник", "orig": "Titanic",
                                 "rating": 8.0, "poster": "https://example.com/t.jpg",
                                 "prof": "ACTOR"},
                                {"kp": "777", "name": "Чтец", "orig": "The Reader",
                                 "rating": 7.5, "poster": "https://example.com/r.jpg",
                                 "prof": "ACTOR"},
                            ],
                        })
        db.add(person)
        await db.commit()
        return {"anime": anime.id, "in_catalog": in_catalog.id,
                "last_film": last_film.id, "person": person.id}


async def run() -> None:
    get_settings.cache_clear()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            ids = await seed()

            # ---- гость: историю не отдают ----
            r = await client.get("/api/v1/history")
            assert r.status_code == 401, r.text

            r = await client.post("/api/v1/auth/register", json={
                "email": "danil@example.com", "password": "secret123", "handle": "danil"})
            assert r.status_code == 200, r.text
            auth = {"Authorization": f"Bearer {r.json()['accessToken']}"}

            # ---- посмотрели чуть-чуть — тайтл в истории ----
            r = await client.put(f"/api/v1/players/progress/{ids['anime']}", headers=auth,
                                 json={"source": "anilibria", "season": 1,
                                       "episode": 5, "pct": 0.42})
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/history", headers=auth)
            assert r.status_code == 200, r.text
            items = r.json()["items"]
            assert len(items) == 1, items
            assert items[0]["id"] == str(ids["anime"]), items
            assert items[0]["title"] == "Атака титанов"
            assert items[0]["watchedAt"], "нет даты просмотра"
            assert items[0]["progress"]["ep"] == 5 and items[0]["progress"]["pct"] == 0.42

            # ---- досмотренный фильм: из «продолжить» ушёл, в истории остался ----
            r = await client.put(f"/api/v1/players/progress/{ids['last_film']}", headers=auth,
                                 json={"source": "alloha", "pct": 0.99})
            assert r.status_code == 200 and r.json().get("removed"), r.text
            r = await client.get(f"/api/v1/players/progress/{ids['last_film']}", headers=auth)
            assert r.json() is None, "досмотренный фильм не ушёл из «продолжить»"
            r = await client.get("/api/v1/history", headers=auth)
            hist_ids = [x["id"] for x in r.json()["items"]]
            assert str(ids["last_film"]) in hist_ids, "досмотренный фильм пропал из истории"
            assert str(ids["anime"]) in hist_ids, hist_ids

            # ---- лимит 30: 35 фильмов по чуть-чуть — остаются последние 30 ----
            async with get_sessionmaker()() as db:
                film_ids = (await db.execute(
                    select(Title.id).where(Title.kind == "film")
                    .order_by(Title.id)
                )).scalars().all()
            for fid in film_ids:
                r = await client.put(f"/api/v1/players/progress/{fid}", headers=auth,
                                     json={"source": "alloha", "pct": 0.1})
                assert r.status_code == 200, r.text
            async with get_sessionmaker()() as db:
                count = len((await db.execute(
                    select(WatchHistory.title_id))).scalars().all())
            assert count == 30, f"лимит истории не работает: {count}"
            r = await client.get("/api/v1/history", headers=auth)
            items = r.json()["items"]
            assert len(items) == 30, len(items)
            # самый свежий просмотр — первым (последний фильм цикла),
            # самый ранний (аниме, трогали первым из 36) — вытеснен
            assert items[0]["id"] == str(film_ids[-1]), items[0]
            assert str(ids["anime"]) not in [x["id"] for x in items], "самый старый не вытеснился"

            # ---- крестик: убрали один тайтл — уходит и из «продолжить» ----
            r = await client.delete(f"/api/v1/history/{film_ids[-1]}", headers=auth)
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/history", headers=auth)
            assert str(film_ids[-1]) not in [x["id"] for x in r.json()["items"]]
            r = await client.get(f"/api/v1/players/progress/{film_ids[-1]}", headers=auth)
            assert r.json() is None, "крестик истории не убрал прогресс с «Продолжить просмотр»"
            # повторный DELETE не падает
            r = await client.delete(f"/api/v1/history/{film_ids[-1]}", headers=auth)
            assert r.status_code == 200, r.text

            # ---- «Очистить историю» ----
            r = await client.delete("/api/v1/history", headers=auth)
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/history", headers=auth)
            assert r.json()["items"] == [], r.json()
            async with get_sessionmaker()() as db:
                count = len((await db.execute(
                    select(WatchHistory.title_id))).scalars().all())
            assert count == 0, count
            # и «Продолжить просмотр» пуст: прогресс тоже почищен —
            # на главной после очистки истории карточек не остаётся
            async with get_sessionmaker()() as db:
                from app.models.players import WatchProgress
                left = len((await db.execute(
                    select(WatchProgress.title_id))).scalars().all())
            assert left == 0, f"прогресс не почищен: {left}"

            # ---- фильмография актёра: каталог + заглушки kp:<id> ----
            r = await client.get(f"/api/v1/spaces/person?id={ids['person']}&mode=people")
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["filmPending"] is False, "фильмография уже в БД"
            pn = data["persons"]["people"]
            films = {f["id"]: f for f in pn["film"]}
            assert str(ids["in_catalog"]) in films, "тайтл каталога не вошёл"
            assert "kp:777" in films, "нет карточки-заглушки"
            # у карточки каталога — роль из профессии (ролей в БД нет)
            assert films[str(ids["in_catalog"])]["role"] == "Актёр"
            # ссылка на страницу тайтла — у каждой работы
            assert films["kp:777"]["href"] == "/title/?id=kp:777"
            assert films[str(ids["in_catalog"])]["href"] == f"/title/?id={ids['in_catalog']}"
            # заглушка несёт постер и рейтинг Кинопоиска
            stub = data["titles"]["kp:777"]
            assert stub["poster"] == "https://example.com/r.jpg" and stub["kpOnly"] is True
            assert stub["rating"] == 7.5, stub
            # сортировка: сильная работа (рейтинг 8.0) выше заглушки (7.5)
            assert pn["film"][0]["id"] == str(ids["in_catalog"]), pn["film"]

            # ---- тайтл по требованию: заглушки быть в каталоге не обязано,
            #      но эндпоинт честно 404 без внешнего запроса (ключа нет) ----
            r = await client.get("/api/v1/spaces/title?id=kp:777")
            assert r.status_code == 404, r.text

    print("OK: история просмотров + фильмография персоны")


def test_history():
    asyncio.run(run())
    try:
        os.remove("test-history.db")
    except OSError:
        pass


if __name__ == "__main__":
    test_history()
