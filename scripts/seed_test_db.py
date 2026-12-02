#!/usr/bin/env python3
"""Сид тестовой SQLite-базы для проверки live-режима фронта.

Создаёт несколько тайтлов (с жанрами, странами, сезонами, персонами),
мангу, публичную подборку и слоты расписания — чтобы все пространства
/api/v1/spaces/* вернули непустые данные.

Запуск: DATABASE_URL=sqlite+aiosqlite:///./test-live.db python scripts/seed_test_db.py
"""
import asyncio
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.core.db import create_all, get_sessionmaker  # noqa: E402
from app.models.catalog import (  # noqa: E402
    Country, Episode, Franchise, Genre, Person, Role, ScheduleSlot, Season, Title,
)
from app.models.manga import MangaTitle  # noqa: E402
from app.models.social import Collection, CollectionItem  # noqa: E402
from app.models.users import User  # noqa: E402

CDN = "https://z-cdn.chatglm.cn/image-search-mcp/images-ppt/"


async def main() -> None:
    await create_all()
    sm = get_sessionmaker()
    async with sm() as db:
        # пользователь-владелец подборки
        owner = await db.scalar(select(User).where(User.id == 1))
        if not owner:
            owner = User(id=1, handle="kuvion", email="kuvion@example.com",
                         display_name="Kuvion", created_at=datetime.now(timezone.utc))
            db.add(owner)

        genres = {}
        for slug, ru in [
            ("action", "Экшен"), ("drama", "Драма"), ("fantasy", "Фэнтези"),
            ("scifi", "Фантастика"), ("adventure", "Приключения"), ("shonen", "Сёнэн"),
        ]:
            g = await db.scalar(select(Genre).where(Genre.slug == slug))
            if not g:
                g = Genre(slug=slug, name_ru=ru)
                db.add(g)
            genres[slug] = g

        countries = {}
        for name in ["Япония", "США", "СССР"]:
            c = await db.scalar(select(Country).where(Country.name_ru == name))
            if not c:
                c = Country(name_ru=name)
                db.add(c)
            countries[name] = c
        await db.flush()

        def title(seed_id, name, kind, year, slugs, ctrs, **kw):
            t = Title(
                id=seed_id,
                slug=kw.pop("slug", f"t{seed_id}"),
                kind=kind,
                name_ru=name,
                name_orig=kw.pop("orig", None),
                description=kw.pop("desc", ""),
                year=year,
                release_status=kw.pop("status", "done"),
                rating=kw.pop("rating", 8.0),
                popularity=kw.pop("pop", 50),
                is_new=kw.pop("is_new", False),
                poster_url=kw.pop("poster", None),
                wide_urls=kw.pop("wide", []),
                stills=kw.pop("stills", []),
                **kw,
            )
            db.add(t)
            db.flush()
            for s in slugs:
                db.add(_assoc_genre(t.id, genres[s].id))
            for c in ctrs:
                db.add(_assoc_country(t.id, countries[c].id))
            return t

        from app.models.catalog import TitleCountry, TitleGenre

        def _assoc_genre(tid, gid):
            return TitleGenre(title_id=tid, genre_id=gid)

        def _assoc_country(tid, cid):
            return TitleCountry(title_id=tid, country_id=cid)

        # уже есть данные? — сид идемпотентен
        if await db.get(Title, 1):
            print("данные уже есть — пропускаем")
            await db.commit()
            return

        t1 = title(1, "Интерстеллар", "film", 2014, ["scifi", "drama"], ["США"],
                   orig="Interstellar", rating=8.6, pop=95,
                   poster=CDN + "85bb955e60e9.jpg", wide=[CDN + "1290a963615d.jpg"],
                   desc="Проверочный фильм №1: живые данные с бэкенда.")
        t2 = title(2, "Атака титанов", "anime", 2013, ["action", "drama"], ["Япония"],
                   orig="Shingeki no Kyojin", rating=9.0, pop=96,
                   poster=CDN + "9a35191d1d09.jpg", wide=[CDN + "7e53c74c6dda.jpg"],
                   desc="Проверочное аниме: сезонная карточка из живой базы.",
                   status="ongoing")
        t3 = title(3, "Атака титанов: Финальный сезон", "anime", 2023, ["action", "drama"],
                   ["Япония"], orig="Shingeki no Kyojin: The Final Season",
                   rating=9.1, pop=55, is_new=True,
                   poster=CDN + "bbc4ed32da5c.jpg", wide=[CDN + "be104465fb7f.jpg"],
                   desc="Финальный сезон живой базы.")
        t4 = title(4, "Кин-дза-дза!", "film", 1986, ["scifi", "drama"], ["СССР"],
                   orig="Кин-дза-дза!", rating=8.0, pop=40,
                   poster=CDN + "0b6a6b5e4164.jpeg",
                   desc="Советская фантастика в живой базе.")
        t5 = title(5, "Дюна: Часть вторая", "film", 2024, ["scifi", "adventure"], ["США"],
                   orig="Dune: Part Two", rating=8.5, pop=87, is_new=True,
                   poster=CDN + "d4500e7dac80.jpg", wide=[CDN + "12422b422cee.jpg"],
                   desc="Проверочный фильм №2.")
        t6 = title(6, "Ван Пис", "anime", 1999, ["adventure", "shonen"], ["Япония"],
                   orig="One Piece", rating=9.0, pop=99,
                   poster=CDN + "136bb118e1b5.jpg", wide=[CDN + "556492005b92.jpg"],
                   desc="Длинное аниме из живой базы.", status="ongoing")

        # франшиза + хронология для Атаки титанов
        fr = Franchise(id=1, name_ru="Атака титанов", name_orig="Shingeki no Kyojin")
        db.add(fr)
        await db.flush()
        t2.franchise_id, t2.season_number, t2.timeline_position, t2.timeline_kind = 1, 1, 1, "Сезон 1"
        t3.franchise_id, t3.season_number, t3.timeline_position, t3.timeline_kind = 1, 4, 2, "Сезон 4"

        # сезоны и эпизоды тайтла 2
        s1 = Season(id=1, title_id=2, number=1, year=2013, episode_count=25)
        db.add(s1)
        await db.flush()
        for n in range(1, 6):
            db.add(Episode(season_id=1, number=n, name_ru=f"Тестовая серия {n}"))

        # персоны и роли
        p1 = Person(id=1, slug="yuki-kaji", name_ru="Юки Кадзи", name_orig="梶裕貴",
                    kind="seiyuu", photo_url=CDN + "6bd882e82d3f.jpg",
                    description="Тестовый сэйю из живой базы.",
                    extra={"birth_date": "3 сентября 1985", "birth_place": "Токио, Япония",
                           "facts": [["Дата рождения", "3 сентября 1985"]],
                           "photos": [CDN + "f0a61ef25a3c.jpg"]})
        p2 = Person(id=2, slug="timothee-chalamet", name_ru="Тимоти Шаламе",
                    name_orig="Timothée Chalamet", kind="people",
                    photo_url=CDN + "05cfd656a9c3.jpg",
                    description="Тестовый актёр из живой базы.",
                    extra={"birth_date": "27 декабря 1995",
                           "photos": [CDN + "016f2f81a6a7.jpg"]})
        db.add_all([p1, p2])
        await db.flush()
        db.add(Role(title_id=2, person_id=1, character_name="Эрен Йегер",
                    character_role="Главный герой",
                    character_photo=CDN + "0f6fbc82685d.png", position=1, is_character=True))
        db.add(Role(title_id=1, person_id=2, character_role="Том Купер",
                    character_photo=CDN + "88757a931df1.jpg", position=1, is_character=False))
        db.add(Role(title_id=5, person_id=2, character_role="Пол Атрейдес", position=2,
                    is_character=False))

        # манга
        db.add(MangaTitle(
            id=1, slug="berserk", kind="manga", name_ru="Берсерк",
            name_orig="ベルセルク", year=1989, pub_status="ongoing",
            chapters=375, volumes=42, cadence="monthly", start_date=date(1989, 8, 25),
            author="Кэнтаро Миура", publisher="Hakusensha", magazine="Young Animal",
            rating=9.4, age="18+", popularity=87,
            poster_url=CDN + "8822a7d2f6e1.jpg",
            description="Тестовая манга из живой базы.",
            extra={"country": "Япония", "genres": ["Экшен", "Тёмное фэнтези"],
                   "artist": "Кодзи Мори (после 2021)", "isNew": False},
        ))
        db.add(MangaTitle(
            id=2, slug="one-piece-m", kind="manga", name_ru="Ван Пис",
            name_orig="ONE PIECE", year=1997, pub_status="ongoing",
            chapters=1128, volumes=107, cadence="weekly", start_date=date(1997, 7, 22),
            author="Эйитиро Ода", publisher="Shueisha",
            rating=9.2, age="12+", popularity=99,
            poster_url=CDN + "306108982d99.jpg",
            description="Тестовая манга №2.",
            extra={"country": "Япония", "genres": ["Приключения", "Сёнэн"]},
        ))

        # подборка
        col = Collection(id=1, user_id=1, title="Живая подборка №1",
                         description="Собрана из живой базы для проверки страницы подборок.",
                         is_public=True, created_at=datetime.now(timezone.utc),
                         updated_at=datetime.now(timezone.utc))
        db.add(col)
        await db.flush()
        for pos, tid in enumerate([1, 2, 5, 6], start=1):
            db.add(CollectionItem(collection_id=1, title_id=tid, position=pos))

        # расписание
        for i, (tid, wd, tm) in enumerate(
            [(2, 1, "19:30"), (6, 2, "09:30"), (3, 6, "20:00")], start=1
        ):
            db.add(ScheduleSlot(id=i, title_id=tid, weekday=wd, time=tm, episode=10 + i,
                                is_final=False))

        await db.commit()
        print("тестовая база засеяна: 6 тайтлов, 2 манги, 2 персоны, подборка, расписание")


if __name__ == "__main__":
    if not os.environ.get("DATABASE_URL"):
        os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-live.db"
    asyncio.run(main())
