#!/usr/bin/env python3
"""Локальная проверка фронта: патчим сид-базу под новые механики.

Добавляет к «Интерстеллару» (id=1):
  • kp-id 301 + хронологию Кинопоиска (extra["kp_chronology"]):
    приквел (200), текущий (301, rel=CURRENT → kind=null — раньше
    на карточке рисовался бейдж «null»), сиквел (400);
  • похожее Кинопоиска (extra["kp_similars"]): 400 и 500;
  • кадры (stills) — их увидит всплывающее превью (/titles/1/preview);
  • актёров (persons/roles) — карточки-ссылки, drag-скролл ленты.

Запуск: DATABASE_URL=sqlite+aiosqlite:///./test-live.db python tools/check_front_local.py
"""
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

CDN = "https://z-cdn.chatglm.cn/image-search-mcp/images-ppt/"
STILLS = [
    CDN + "1290a963615d.jpg",
    CDN + "be104465fb7f.jpg",
    CDN + "12422b422cee.jpg",
    CDN + "7e53c74c6dda.jpg",
]


async def main() -> None:
    from sqlalchemy import select

    from app.core.db import get_sessionmaker
    from app.models.catalog import ExternalId, Person, Role, Title

    sm = get_sessionmaker()
    async with sm() as db:
        t1 = await db.get(Title, 1)
        if t1 is None:
            print("сначала посейте базу: python scripts/seed_test_db.py")
            return
        t1.slug = "kp:301"
        t1.stills = STILLS
        t1.extra = {
            "kp_chronology": [
                {"kp": "200", "rel": "PREQUEL"},
                {"kp": "301", "rel": "CURRENT"},
                {"kp": "400", "rel": "SEQUEL"},
            ],
            "kp_similars": ["400", "500"],
            "kp_extras": {  # маркеры: локальный тест без ключей Кинопоиска
                "stills": {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": 4},
                "similars": {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": 2},
            },
        }
        db.add(ExternalId(title_id=1, source="kinopoisk", value="301"))

        # приквел/сиквел/похожие тайтлы с kp-id
        for tid, kp, name, orig, rel in [
            (40, "200", "Интерстеллар: Пролог", "Interstellar: Prologue", "PREQUEL"),
            (41, "400", "Интерстеллар 2", "Interstellar 2", "SEQUEL"),
            (42, "500", "Прибытие", "Arrival", None),
        ]:
            t = await db.get(Title, tid)
            if t is None:
                t = Title(id=tid, slug=f"kp:{kp}", kind="film", name_ru=name,
                          name_orig=orig, year=2016, rating=7.9,
                          poster_url=CDN + "d4500e7dac80.jpg",
                          description=f"Связанный тайтл ({rel or 'SIMILAR'}).")
                db.add(t)
                await db.flush()
            db.add(ExternalId(title_id=tid, source="kinopoisk", value=kp))

        # актёры-карточки (ссылки на страницы персон — drag-скролл)
        for n, (pid, name, role_txt) in enumerate([
            (910, "Мэттью Макконаххи", "Купер"),
            (911, "Энн Хэтэуэй", "Брэнд"),
            (912, "Джессика Честейн", "Мёрфи"),
            (913, "Майкл Кейн", "Профессор Брэнд"),
        ], start=1):
            p = await db.scalar(select(Person).where(Person.slug == f"kp-person:{pid}"))
            if p is None:
                p = Person(slug=f"kp-person:{pid}", name_ru=name, kind="people",
                           photo_url=CDN + "9a35191d1d09.jpg")
                db.add(p)
                await db.flush()
            db.add(Role(title_id=1, person_id=p.id, character_name=name,
                        character_role=role_txt, character_photo=p.photo_url,
                        position=n, is_character=False))
        await db.commit()
    print("OK: хронология/похожее/кадры/актёры записаны")


if __name__ == "__main__":
    asyncio.run(main())
