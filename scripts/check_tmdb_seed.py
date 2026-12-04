#!/usr/bin/env python3
"""Быстрая проверка сеялки TMDB на SQLite (без сети): upsert + мост id."""
import asyncio
import os
import sys

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-seed.db"
os.environ["SECRET_KEY"] = "test-secret"

sys.path.insert(0, ".")

from app.core.db import Base, dispose, get_engine, get_sessionmaker
from app.models.catalog import ExternalId, Title
from app.services.tmdb_seed import _GenreCache, catalog_is_empty, upsert_title


async def main() -> None:
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    stats = {"created": 0, "updated": 0, "ext_ids": 0, "genres": 0}
    item = {
        "name_ru": "Интерстеллар", "name_orig": "Interstellar", "kind": "film",
        "format": "movie", "media_type": "movie", "year": 2014,
        "poster": "https://image.tmdb.org/t/p/w500/x.jpg",
        "backdrop": "https://image.tmdb.org/t/p/w1280/y.jpg",
        "description": "Через червоточину", "genres": ["Фантастика", "Драма"],
        "tmdb_id": "157336", "rating": 8.4, "popularity": 150,
        "_ext": {"imdb_id": "tt0816692", "kinopoisk_id": "258687"},
    }
    async with get_sessionmaker()() as db:
        gc = _GenreCache(db)
        await upsert_title(db, item, gc, stats)
        await upsert_title(db, item, gc, stats)  # идемпотентность
        await db.commit()

        t = await db.scalar(__import__("sqlalchemy").select(Title))
        print("slug:", t.slug, "| kind:", t.kind, "| rating:", t.rating)
        exts = {(e.source, e.value) for e in t.external}
        print("ext:", sorted(exts))
        assert t.slug == "kp:258687", t.slug           # kp приоритетнее в slug
        assert ("kinopoisk", "258687") in exts
        assert ("imdb", "tt0816692") in exts
        assert ("tmdb", "157336") in exts
        assert not await catalog_is_empty(db)
        print("titles total:", len((await db.scalars(__import__("sqlalchemy").select(Title))).all()))

    await dispose()
    if os.path.exists("test-seed.db"):
        os.remove("test-seed.db")
    print("SEED TEST OK")


asyncio.run(main())
