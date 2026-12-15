"""«Мой список»: точечные PUT-обновления, снятие статуса, пространства.

Запуск: python -m pytest tests/test_mylist.py -q
"""
import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-mylist.db"
os.environ["MODULES"] = "auth,users,catalog,players,spaces,mylist,comments,collections,plus,admin"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["ADMIN_KEY"] = "smoke-admin-key"

import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Title  # noqa: E402


async def seed() -> dict:
    async with get_sessionmaker()() as db:
        a = Title(slug="kp:1", kind="anime", name_ru="Атака титанов",
                  name_orig="Shingeki no Kyojin", year=2013, release_status="done",
                  rating=9.0, popularity=90, vote_count=90000,
                  poster_url="https://example.com/a.jpg", description="...")
        b = Title(slug="kp:2", kind="film", name_ru="Интерстеллар",
                  name_orig="Interstellar", year=2014, release_status="done",
                  rating=8.6, popularity=60, vote_count=42000,
                  poster_url="https://example.com/b.jpg", description="...")
        db.add_all([a, b])
        await db.commit()
        return {"a": a.id, "b": b.id}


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

            # ---- без входа mylist недоступен ----
            r = await client.get("/api/v1/mylist")
            assert r.status_code == 401, r.text

            # ---- статус ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"status": "watching"}, headers=auth)
            assert r.status_code == 200, r.text
            assert r.json()["st"] == "watching" and r.json()["added"], r.text

            # ---- избранное поверх статуса, статус не трогаем ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"fav": True}, headers=auth)
            assert r.status_code == 200 and r.json()["st"] == "watching" and r.json()["fav"], r.text

            # ---- оценка; score:null убирает оценку ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"score": 8}, headers=auth)
            assert r.status_code == 200 and r.json()["score"] == 8, r.text
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"score": None}, headers=auth)
            assert r.status_code == 200 and r.json()["score"] is None, r.text

            # ---- снятие статуса у строки с избранным: строка живёт ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"status": ""}, headers=auth)
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/mylist", headers=auth)
            items = r.json()["items"]
            assert len(items) == 1 and items[0]["fav"] is True and items[0]["st"] is None, items

            # ---- «Избранное» — фильтр ----
            r = await client.get("/api/v1/mylist", params={"fav": True}, headers=auth)
            assert len(r.json()["items"]) == 1, r.text

            # ---- полный выход строки: fav off + статус уже снят → строки нет ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"fav": False}, headers=auth)
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/mylist", headers=auth)
            assert r.json()["items"] == [], r.text

            # ---- снятие статуса у чистой строки удаляет её ----
            await client.put(f"/api/v1/mylist/{ids['b']}", json={"status": "planned"}, headers=auth)
            r = await client.put(f"/api/v1/mylist/{ids['b']}", json={"status": ""}, headers=auth)
            assert r.status_code == 200 and r.json().get("cleared"), r.text
            r = await client.get("/api/v1/mylist", headers=auth)
            assert r.json()["items"] == [], r.text

            # ---- валидация ----
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"status": "wat"}, headers=auth)
            assert r.status_code == 422, r.text
            r = await client.put(f"/api/v1/mylist/{ids['a']}", json={"score": 11}, headers=auth)
            assert r.status_code == 422, r.text
            r = await client.put("/api/v1/mylist/999999", json={"status": "watching"}, headers=auth)
            assert r.status_code == 404, r.text

            # ---- summary ----
            await client.put(f"/api/v1/mylist/{ids['a']}", json={"status": "watching"}, headers=auth)
            r = await client.get("/api/v1/mylist/summary", headers=auth)
            assert r.json()["counts"]["watching"] == 1, r.text

            # ---- space mylist: карточки обогащены st/score/fav/added ----
            await client.put(f"/api/v1/mylist/{ids['a']}", json={"score": 9, "fav": True}, headers=auth)
            r = await client.get("/api/v1/spaces/mylist", headers=auth)
            cards = r.json()["titles"]
            ca = cards[str(ids["a"])]
            assert ca["st"] == "watching" and ca["score"] == 9 and ca["fav"] is True, ca
            assert ca["status"] == "watching" and ca["added"], ca

            # ---- space title: сам тайтл в реестре + оценка/избранное ----
            r = await client.get(f"/api/v1/spaces/title?id={ids['a']}", headers=auth)
            d = r.json()
            assert str(ids["a"]) in d["titles"], "тайтл не в реестре — меню ⋮ не откроется"
            assert d["tp"]["score"] == 9 and d["tp"]["fav"] is True, d["tp"]
            assert d["tp"]["status"] == "watching", d["tp"]

            # гость: space mylist требует вход
            r = await client.get("/api/v1/spaces/mylist")
            assert r.status_code == 401, r.text

    await dispose()


def test_mylist():
    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(run())
    print("MYLIST OK — все проверки прошли")
