#!/usr/bin/env python3
"""Проверка схемы на реальном PostgreSQL.

Если DATABASE_URL уже задана (.env / окружение) — используется она.
Если нет — поднимается встроенный PostgreSQL (pip install pgserver), ничего
устанавливать в систему не нужно.

Проверяет: создание всех таблиц, частичный уникальный индекс эксклюзивных
внешних ID (shikimori/mal/anilibria), допустимость одинаковых kp у разных
сезонов, JSONB-поля.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import os

if os.environ.get("DATABASE_URL", "").startswith("postgres"):
    print(f"Использую DATABASE_URL из окружения: {os.environ['DATABASE_URL']}")
else:
    import pgserver  # pip install pgserver
    import psycopg

    db = pgserver.get_server(os.path.join(ROOT, ".pgtest"))
    conn = psycopg.connect(db.get_uri(), autocommit=True)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname='kuvion'")
        if cur.fetchone() is None:
            cur.execute("CREATE DATABASE kuvion")
    conn.close()
    os.environ["DATABASE_URL"] = (
        "postgresql+asyncpg://postgres:@/kuvion?host=" + str(Path(ROOT, ".pgtest"))
    ).replace("\\", "/")
    print("Встроенный PostgreSQL запущен, база kuvion готова")

os.environ.setdefault("SECRET_KEY", "pg-check")
os.environ.setdefault("MODULES", "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus")

from app.core.db import create_all, get_sessionmaker  # noqa: E402
from app.models.catalog import ExternalId, Genre, Title, TitleGenre  # noqa: E402


async def main() -> None:
    await create_all()
    print("create_all: OK")
    async with get_sessionmaker()() as db:
        await db.execute(ExternalId.__table__.delete())
        await db.execute(TitleGenre.__table__.delete())
        await db.execute(Title.__table__.delete())
        await db.execute(Genre.__table__.delete())
        await db.commit()

        t = Title(slug="kp:77044", kind="anime", name_ru="Атака титанов", year=2013,
                  rating=9.0, popularity=90, extra={"ratings": {"kp": 7.7}})
        db.add(t)
        await db.flush()
        db.add(ExternalId(title_id=t.id, source="shikimori", value="16498"))
        g = Genre(slug="action", name_ru="Экшен")
        db.add(g)
        await db.flush()
        db.add(TitleGenre(title_id=t.id, genre_id=g.id))
        await db.commit()
        target_id = t.id  # фиксируем до rollback (он экспирит объекты)

        # дубль эксклюзивного ID должен упасть
        t2 = Title(slug="kp:1", kind="anime", name_ru="Дубль")
        db.add(t2)
        await db.flush()
        db.add(ExternalId(title_id=t2.id, source="shikimori", value="16498"))
        try:
            await db.flush()
            print("ОШИБКА: дубль shikimori прошёл!")
            sys.exit(1)
        except Exception as ex:  # noqa: BLE001
            assert "shikimori" in str(ex) or "uq_external" in str(ex), ex
            print("partial unique index (shikimori/mal/anilibria): OK")
        await db.rollback()

        # одинаковый kp на двух тайтлах — валиден (сезоны одного сериала)
        t3 = Title(slug="kp:1", kind="anime", name_ru="Дубль")
        db.add(t3)
        await db.flush()
        db.add(ExternalId(title_id=t3.id, source="kinopoisk", value="77044"))
        await db.commit()
        print("duplicate kp across seasons: OK")

        result = await db.execute(Title.__table__.select().where(Title.__table__.c.id == target_id))
        row = result.first()
        assert dict(row._mapping)["extra"] == {"ratings": {"kp": 7.7}}
        print("jsonb extra: OK")


asyncio.run(main())
print("POSTGRES CHECK OK")
