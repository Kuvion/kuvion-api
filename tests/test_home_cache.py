"""Кэш главной (cache_entries): сборка раз в сутки, отдача из пула,
stale-while-revalidate и пользовательский слой поверх кэша.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-home.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"

import httpx  # noqa: E402

from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.models.players import WatchProgress  # noqa: E402
from app.models.social import ListStatus  # noqa: E402
from app.models.users import User  # noqa: E402

from sqlalchemy import select, update  # noqa: E402


async def seed() -> None:
    sm = get_sessionmaker()
    async with sm() as db:
        if not await db.scalar(select(User).where(User.id == 1)):
            db.add(User(id=1, handle="u1", email="u1@x.io", display_name="U1",
                        created_at=datetime.now(timezone.utc)))
        for i, (ru, orig, kind, year, votes, rating) in enumerate([
            ("Игра престолов", "Game of Thrones", "serial", 2011, 21000, 9.1),
            ("Во все тяжкие", "Breaking Bad", "serial", 2008, 12000, 8.9),
            ("Доктор Хаус", "House M.D.", "serial", 2004, 15000, 8.6),
            ("Дюна", "Dune", "film", 2021, 8000, 8.0),
            ("Интерстеллар", "Interstellar", "film", 2014, 11000, 8.5),
            ("Атака титанов", "Shingeki no Kyojin", "anime", 2013, 18000, 8.6),
        ], 1):
            if not await db.scalar(select(Title).where(Title.name_ru == ru)):
                db.add(Title(slug=f"t:{i}", kind=kind, name_ru=ru, name_orig=orig,
                             year=year, vote_count=votes, rating=rating,
                             release_status="done"))
        await db.commit()


async def run() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            await seed()

            # ---------- сборка и попадание в кэш ----------
            r1 = await client.get("/api/v1/spaces/home")
            assert r1.status_code == 200, r1.text
            d1 = r1.json()
            assert d1["hero"], "hero не должен быть пустым"
            assert "trend" in d1["rows"] and d1["rows"]["trend"], "ряд trend пуст"

            sm = get_sessionmaker()
            async with sm() as db:
                row = await db.scalar(select(CacheEntry).where(
                    CacheEntry.key == "spaces_home_v2"))
                assert row is not None, "сборка должна сохраниться в cache_entries"
                assert row.payload["hero"], "в кэше должен лежать hero"

            # второй запрос — из кэша, ответ идентичен по структуре
            r2 = await client.get("/api/v1/spaces/home")
            d2 = r2.json()
            assert d2["rows"].keys() == d1["rows"].keys()
            assert d2["hero"][0]["id"] == d1["hero"][0]["id"]

            # ---------- протухание: старую отдаём, в фоне пересобираем ----------
            async with sm() as db:
                stale_time = datetime.now(timezone.utc) - timedelta(days=3)
                await db.execute(update(CacheEntry).where(
                    CacheEntry.key == "spaces_home_v2").values(updated_at=stale_time))
                await db.commit()

            r3 = await client.get("/api/v1/spaces/home")  # старая, немедленно
            assert r3.status_code == 200 and r3.json()["hero"]
            await asyncio.sleep(0.6)                      # фоновая пересборка
            async with sm() as db:
                row = await db.scalar(select(CacheEntry.updated_at).where(
                    CacheEntry.key == "spaces_home_v2"))
                if row.tzinfo is None:                   # SQLite отдаёт наивный datetime
                    row = row.replace(tzinfo=timezone.utc)
                assert row > stale_time, "фоновая пересборка не обновила кэш"

            # совсем старая (>7 дней) — тоже отдаётся, пересборка в фоне
            async with sm() as db:
                await db.execute(update(CacheEntry).where(
                    CacheEntry.key == "spaces_home_v2").values(
                        updated_at=datetime.now(timezone.utc) - timedelta(days=30)))
                await db.commit()
            r4 = await client.get("/api/v1/spaces/home")
            assert r4.status_code == 200 and r4.json()["hero"]

            # ---------- пользовательский слой поверх кэша ----------
            reg = await client.post("/api/v1/auth/register", json={
                "email": "home@t.io", "password": "secret1", "handle": "homey"})
            assert reg.status_code in (200, 201), reg.text
            token = reg.json().get("accessToken") or reg.json().get("access_token")
            assert token, reg.json()
            auth = {"Authorization": f"Bearer {token}"}

            # статус и прогресс
            hero_id = d1["hero"][0]["id"]
            async with sm() as db:
                uid = (await db.scalar(select(User).where(User.email == "home@t.io"))).id
                db.add(ListStatus(user_id=uid, title_id=int(hero_id), status="watching"))
                db.add(WatchProgress(user_id=uid, title_id=int(hero_id),
                                      season=1, episode=3, position_pct=42.5,
                                      updated_at=datetime.now(timezone.utc)))
                await db.commit()

            r5 = await client.get("/api/v1/spaces/home", headers=auth)
            d5 = r5.json()
            # статус изгостя не должен попасть в кэш: до входа карточки чистые
            assert d5["hero"][0]["id"] == hero_id
            assert d5["hero"][0].get("status") == "watching", "статус не наложился на hero"
            assert any(c["t"]["id"] == hero_id for c in d5["cont"]), "нет «Продолжить просмотр»"

            # а гость после этого не видит чужой статус (кэш не мутируется)
            r6 = await client.get("/api/v1/spaces/home")
            hero_guest = [c for c in r6.json()["hero"] if c["id"] == hero_id][0]
            assert hero_guest.get("status") is None, "статус пользователя протёк в кэш"
            assert not r6.json()["cont"], "cont протёк к гостю"

    print("HOME CACHE OK — все проверки прошли")


def test_home_cache():
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-home.db"):
        os.remove("test-home.db")


if __name__ == "__main__":
    test_home_cache()
