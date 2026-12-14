"""Админ-панель: доступ по ключу, CRUD тайтлов/персон/пользователей, кэш главной.

Мини-приложение только с роутером admin (не зависит от MODULES общего app).
Запуск: cd kuvion-api && python -m pytest tests/test_admin.py -q
(или python tests/test_admin.py)
"""
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-admin.db"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["ADMIN_KEY"] = "test-admin-key"

import asyncio  # noqa: E402

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.core.errors import ApiError, api_error_handler  # noqa: E402
from app.models.catalog import ExternalId, Person, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.models.users import User  # noqa: E402
from app.modules.admin import router as admin_router  # noqa: E402
from app.services.normalize import build_search_blob  # noqa: E402


async def run() -> None:
    # свои настройки на время прогона: другие тест-файлы перезаписывают
    # ADMIN_KEY при импорте — фиксируем и сбрасываем кэш настроек
    os.environ["ADMIN_KEY"] = "test-admin-key"
    get_settings.cache_clear()
    app = FastAPI()
    app.add_exception_handler(ApiError, api_error_handler)  # как в app.main
    app.include_router(admin_router, prefix="/api/v1")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with get_engine().begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

        KEY = {"X-Admin-Key": "test-admin-key"}

        # ---------- доступ ----------
        r = await client.get("/api/v1/admin/stats")
        assert r.status_code == 401, r.text
        r = await client.get("/api/v1/admin/stats", headers={"X-Admin-Key": "wrong"})
        assert r.status_code == 401, r.text

        # ---------- сид: тайтл с кадрами + персона + пользователь ----------
        async with get_sessionmaker()() as db:
            t = Title(
                slug="kp:77044", kind="anime", name_ru="Атака титанов",
                name_orig="Shingeki no Kyojin", year=2013, rating=8.0,
                vote_count=1000, poster_url="https://ex.com/p.jpg",
                stills=["https://ex.com/s1.jpg", "https://ex.com/s2.jpg"],
            )
            db.add(t)
            await db.flush()
            db.add(ExternalId(title_id=t.id, source="kinopoisk", value="77044"))
            db.add(Person(slug="kp-person:123", name_ru="Актёр Тестовый",
                          kind="people", extra={"kp_staff_id": "123"},
                          search_blob=build_search_blob("Актёр Тестовый")))
            db.add(User(handle="tester", email="t@example.com", role="user"))
            await db.commit()
            tid = t.id

        # ---------- сводка ----------
        r = await client.get("/api/v1/admin/stats", headers=KEY)
        assert r.status_code == 200, r.text
        st = r.json()
        assert st["counts"]["titles"] == 1 and st["counts"]["persons"] == 1
        assert st["adminKeySet"] is True

        # ---------- тайтлы: список и карточка ----------
        r = await client.get("/api/v1/admin/titles", params={"q": "титан"}, headers=KEY)
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert len(items) == 1 and items[0]["kp"] == "77044", items

        r = await client.get(f"/api/v1/admin/titles/{tid}", headers=KEY)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["stills"] == ["https://ex.com/s1.jpg", "https://ex.com/s2.jpg"]
        assert d["siteUrl"].endswith(f"/title/?id={tid}")

        # ---------- правка: кадры (hover-превью), жанры, название ----------
        r = await client.patch(
            f"/api/v1/admin/titles/{tid}", headers=KEY,
            json={"stills": ["https://ex.com/s1.jpg", "https://ex.com/s3.jpg",
                             "https://ex.com/s4.jpg"],
                  "rating": 9.1, "genres": ["Экшен", "Драма"],
                  "nameRu": "Атака титанов (осн.)"},
        )
        assert r.status_code == 200, r.text
        async with get_sessionmaker()() as db:
            t = (await db.scalars(select(Title).where(Title.id == tid))).first()
            assert t.stills == ["https://ex.com/s1.jpg", "https://ex.com/s3.jpg",
                                "https://ex.com/s4.jpg"]
            assert t.rating == 9.1
            assert [g.name_ru for g in t.genres] == ["Экшен", "Драма"]
            assert t.search_blob  # после смены названия блоб пересобран

        # ---------- создание и удаление ----------
        r = await client.post("/api/v1/admin/titles", headers=KEY, json={
            "nameRu": "Тестовый фильм", "kind": "film", "year": 2024, "kpId": "1234567"})
        assert r.status_code == 200, r.text
        new_id = r.json()["id"]
        r = await client.get(f"/api/v1/admin/titles/{new_id}", headers=KEY)
        assert r.json()["kp"] == "1234567"
        r = await client.delete(f"/api/v1/admin/titles/{new_id}", headers=KEY)
        assert r.status_code == 200
        r = await client.get(f"/api/v1/admin/titles/{new_id}", headers=KEY)
        assert r.status_code == 404

        # ---------- персоны ----------
        r = await client.get("/api/v1/admin/persons", params={"q": "актёр"}, headers=KEY)
        assert r.status_code == 200 and len(r.json()["items"]) == 1, r.text
        pid = r.json()["items"][0]["id"]
        r = await client.patch(f"/api/v1/admin/persons/{pid}", headers=KEY,
                               json={"description": "Факты из админки"})
        assert r.status_code == 200, r.text

        # ---------- пользователи: роль ----------
        r = await client.get("/api/v1/admin/users", params={"q": "tester"}, headers=KEY)
        assert r.status_code == 200 and len(r.json()["items"]) == 1, r.text
        uid = r.json()["items"][0]["id"]
        r = await client.patch(f"/api/v1/admin/users/{uid}", headers=KEY,
                               json={"role": "admin", "plusUntil": "2027-01-31"})
        assert r.status_code == 200, r.text
        r = await client.get("/api/v1/admin/users", params={"q": "tester"}, headers=KEY)
        assert r.json()["items"][0]["role"] == "admin"
        assert (r.json()["items"][0]["plusUntil"] or "").startswith("2027-01-31")

        # ---------- кэш главной ----------
        async with get_sessionmaker()() as db:
            db.add(CacheEntry(key="spaces_home_v2", payload={"titles": {}}))
            await db.commit()
        r = await client.post("/api/v1/admin/home/invalidate", headers=KEY)
        assert r.status_code == 200, r.text
        r = await client.post("/api/v1/admin/home/rebuild", headers=KEY)
        assert r.status_code == 200 and r.json()["hero"], r.text

        print("\n[test_admin] все проверки пройдены")


def test_admin():
    """pytest-обёртка: панель администратора на SQLite."""
    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(run())
    from app.core.db import dispose as _d

    asyncio.run(_d())
