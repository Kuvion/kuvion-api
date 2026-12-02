#!/usr/bin/env python3
"""Импорт старого каталога (catalog.db) в новую базу kuvion-api.

Старая схема: title_catalog (27 колонок, canonical_id PK). Правила маппинга
(см. docs/MIGRATION_CHECKLIST.md):
  • canonical_id        → titles.slug (старые ссылки /t/kp:258621 работают дальше);
  • kinopoisk_id/imdb_id/tmdb_id/kodik_id/anilibria_id → external_ids;
  • type + genres       → (kind, format) через services.normalize.coarse_type;
    нераспознанный тип → visibility='pending_review';
  • kodik_link          → title_players (kodik, iframe);
  • anilibria_id/alias  → title_players (anilibria, hls, ref=alias|id);
  • sources (JSON)      → title.extra.sources (аудит происхождения).

Запуск (на машине со старой базой, при настроенном .env с DATABASE_URL):
  python -m scripts.import_legacy --db "F:\\сайт\\anime-site\\catalog.db" \
      [--cache-db "F:\\сайт\\anime-site\\cache.db"] [--with-staff] \
      [--limit N] [--dry-run] [--batch 500]

--with-staff: перенести людей (kp_staff, 25 546 строк) и составы (kp_title_staff,
26 586) из cache.db в persons/roles. PII из cache.db не переносится — только
профессиональные данные.
"""
import argparse
import asyncio
import json
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.core.db import create_all, get_sessionmaker  # noqa: E402
from app.models.catalog import (  # noqa: E402
    Country, ExternalId, Genre, Person, Role, Title, TitleCountry, TitleGenre,
)
from app.models.players import TitlePlayer  # noqa: E402
from app.services.identity import build_slug  # noqa: E402
from app.services.normalize import coarse_type, normalize_title  # noqa: E402

PROFESSION_RU = {
    "ACTOR": "Актёр", "DIRECTOR": "Режиссёр", "WRITER": "Сценарист",
    "PRODUCER": "Продюсер", "COMPOSER": "Композитор", "EDITOR": "Монтажёр",
    "DESIGNER": "Художник", "OPERATOR": "Оператор",
}


def parse_json_list(raw, default=None):
    if not raw:
        return default if default is not None else []
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (json.JSONDecodeError, TypeError):
        return default if default is not None else []


def parse_year(raw):
    if raw in (None, "", "null"):
        return None
    match = re.match(r"(\d{4})", str(raw))
    return int(match.group(1)) if match else None


def translit_handle(name: str) -> str:
    """Ник из русского имени: транслит + очистка (для персон slug не нужен)."""
    table = str.maketrans("абвгдеёзийклмнопрстуфхцыэАБВГДЕЁЗИЙКЛМНОПРСТУФХЦЫЭ",
                          "abvgdeezijklmnoprstufhcieABVGDEEZIJKLMNOPRSTUFHCIE")
    s = name.translate(table).lower()
    s = re.sub(r"[^a-z0-9_]+", "_", s).strip("_")
    return s[:20] or "user"


class GenreCache:
    def __init__(self, db):
        self.db = db
        self.by_name: dict[str, Genre] = {}

    async def get(self, name: str) -> Genre | None:
        name = (name or "").strip()
        if not name:
            return None
        key = name.lower()
        if key not in self.by_name:
            genre = await self.db.scalar(select(Genre).where(Genre.name_ru == name))
            if genre is None:
                genre = Genre(slug=normalize_title(name)[:60] or key, name_ru=name,
                              kind="title")
                self.db.add(genre)
                await self.db.flush()
            self.by_name[key] = genre
        return self.by_name[key]


class CountryCache:
    def __init__(self, db):
        self.db = db
        self.by_name: dict[str, Country] = {}

    async def get(self, name: str) -> Country | None:
        name = (name or "").strip()
        if not name:
            return None
        key = name.lower()
        if key not in self.by_name:
            country = await self.db.scalar(select(Country).where(Country.name_ru == name))
            if country is None:
                country = Country(name_ru=name)
                self.db.add(country)
                await self.db.flush()
            self.by_name[key] = country
        return self.by_name[key]


async def import_title(db, row, genres_cache, countries_cache, stats) -> None:
    canonical_id = row["canonical_id"]
    title_ru = (row["title"] or "").strip() or "Без названия"
    genres = parse_json_list(row["genres"])
    countries = parse_json_list(row["countries"])
    alt_names = parse_json_list(row["alternative_titles"])
    year = parse_year(row["year"])

    kind, fmt = coarse_type(row["type"], genres)
    visibility = "active" if kind else "pending_review"
    if not kind:
        kind, fmt = "film", "movie"  # заглушка, чтобы не падать; помечено pending_review

    rating_kp = row["rating_kp"] if isinstance(row["rating_kp"], (int, float)) else None
    rating_imdb = row["rating_imdb"] if isinstance(row["rating_imdb"], (int, float)) else None
    rating_tmdb = row["rating_tmdb"] if isinstance(row["rating_tmdb"], (int, float)) else None
    primary_rating = rating_kp or rating_imdb or rating_tmdb

    wide = []
    if row["cover"]:
        wide.append(row["cover"])

    try:
        sources = json.loads(row["sources"]) if row["sources"] else {}
    except (json.JSONDecodeError, TypeError):
        sources = {}

    updated_at = datetime.fromtimestamp(row["updated_at"], tz=timezone.utc) \
        if isinstance(row["updated_at"], (int, float)) else None

    title = Title(
        slug=canonical_id,  # старый ключ сохраняется один-в-один
        kind=kind,
        name_ru=title_ru,
        name_orig=row["original_title"] or None,
        alt_names=[a for a in alt_names if a and a != title_ru][:10],
        description=row["description"] or None,
        year=year,
        release_status="done",
        rating=primary_rating,
        poster_url=row["poster"] or None,
        wide_urls=wide,
        extra={
            "legacy": True,
            "format": fmt,
            "ratings": {"kp": rating_kp, "imdb": rating_imdb, "tmdb": rating_tmdb},
            "short_description": row["short_description"] or None,
            "sources": sources,
        },
        popularity=0,
        created_at=updated_at,
        updated_at=updated_at,
    )
    if visibility != "active":
        # visibility в v0.1 выражаем через extra (отдельной колонки нет)
        title.extra["visibility"] = visibility
    db.add(title)
    await db.flush()

    # внешние ID
    ext = []
    if row["kinopoisk_id"]:
        ext.append(("kinopoisk", str(row["kinopoisk_id"])))
    if row["imdb_id"]:
        ext.append(("imdb", str(row["imdb_id"])))
    if row["tmdb_id"]:
        ext.append(("tmdb", str(row["tmdb_id"])))
    if row["kodik_id"]:
        ext.append(("kodik", str(row["kodik_id"])))
    if row["anilibria_id"]:
        ext.append(("anilibria", str(row["anilibria_id"])))
    for source, value in ext:
        db.add(ExternalId(title_id=title.id, source=source, value=value))

    # жанры и страны
    for name in genres[:8]:
        genre = await genres_cache.get(name)
        if genre:
            db.add(TitleGenre(title_id=title.id, genre_id=genre.id))
    for name in countries[:5]:
        country = await countries_cache.get(name)
        if country:
            db.add(TitleCountry(title_id=title.id, country_id=country.id))

    # плееры
    if row["kodik_link"]:
        link = row["kodik_link"]
        url = f"https:{link}" if link.startswith("//") else link
        db.add(TitlePlayer(title_id=title.id, source_id="kodik", kind="iframe", url=url))
    anilibria_ref = row["anilibria_alias"] or (
        str(row["anilibria_id"]) if row["anilibria_id"] else None
    )
    if anilibria_ref:
        db.add(TitlePlayer(title_id=title.id, source_id="anilibria", kind="hls",
                           url=anilibria_ref))

    stats["titles"] += 1
    stats["ext_ids"] += len(ext)
    if row["kodik_link"]:
        stats["kodik_links"] += 1
    if anilibria_ref:
        stats["anilibria"] += 1
    if visibility != "active":
        stats["pending_review"] += 1


async def import_staff(db, cache_db_path: str, stats) -> None:
    """Люди и составы из старой cache.db (таблицы kp_staff / kp_title_staff)."""
    conn = sqlite3.connect(f"file:{cache_db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    staff = {str(r["staff_id"]): r for r in conn.execute("SELECT * FROM kp_staff")}
    title_by_kp = {}
    rows = await db.execute(select(ExternalId).where(ExternalId.source == "kinopoisk"))
    for ext in rows.scalars():
        title_by_kp[ext.value] = ext.title_id

    position = 0
    for row in conn.execute("SELECT * FROM kp_title_staff"):
        staff_row = staff.get(str(row["staff_id"]))
        if not staff_row:
            continue
        title_id = title_by_kp.get(str(row["kp_id"]))
        if not title_id:
            continue

        person = await db.scalar(
            select(Person).where(Person.slug == f"kp{row['staff_id']}")
        )
        if person is None:
            person = Person(
                slug=f"kp{row['staff_id']}",
                name_ru=staff_row["name_ru"] or staff_row["name_en"] or "Неизвестно",
                name_orig=staff_row["name_en"],
                kind="people",
                photo_url=staff_row["poster_url"],
            )
            db.add(person)
            await db.flush()
            stats["persons"] += 1
        position += 1
        db.add(Role(
            title_id=title_id, person_id=person.id, is_character=False,
            character_role=PROFESSION_RU.get(row["profession_key"], row["profession_key"]),
            position=position,
        ))
        stats["roles"] += 1
    conn.close()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Импорт старого catalog.db в kuvion-api")
    parser.add_argument("--db", required=True, help="путь к старому catalog.db")
    parser.add_argument("--cache-db", default="", help="путь к старой cache.db (для --with-staff)")
    parser.add_argument("--with-staff", action="store_true", help="перенести людей и составы")
    parser.add_argument("--limit", type=int, default=0, help="импортировать только N записей (тест)")
    parser.add_argument("--batch", type=int, default=500, help="размер батча коммитов")
    parser.add_argument("--dry-run", action="store_true", help="без записи в БД (проверка маппинга)")
    args = parser.parse_args()

    if args.with_staff and not args.cache_db:
        parser.error("--with-staff требует --cache-db")

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"Файл не найден: {db_path}", file=sys.stderr)
        sys.exit(1)

    if not args.dry_run:
        await create_all()

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    total = conn.execute("SELECT COUNT(*) FROM title_catalog").fetchone()[0]
    limit = args.limit or total
    print(f"Старый каталог: {total} записей, импортируем {limit}"
          f"{' (dry-run)' if args.dry_run else ''}")

    stats = {"titles": 0, "ext_ids": 0, "kodik_links": 0, "anilibria": 0,
             "pending_review": 0, "persons": 0, "roles": 0}
    started = datetime.now()

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        genres_cache = GenreCache(db)
        countries_cache = CountryCache(db)
        cursor = conn.execute("SELECT * FROM title_catalog")
        batch_no = 0
        for row in cursor:
            if stats["titles"] >= limit:
                break
            try:
                await import_title(db, row, genres_cache, countries_cache, stats)
            except Exception as ex:  # noqa: BLE001 — одна битая запись не роняет импорт
                print(f"  ! {row['canonical_id']}: {ex}", file=sys.stderr)
                await db.rollback()
                continue
            if stats["titles"] % args.batch == 0:
                if args.dry_run:
                    await db.rollback()
                else:
                    await db.commit()
                batch_no += 1
                done = stats["titles"]
                rate = done / max((datetime.now() - started).total_seconds(), 1)
                print(f"  {done} / {limit} ({rate:.0f} зап/сек, экстерьер: "
                      f"{stats['ext_ids']} ext, {stats['pending_review']} на проверку)")
        if args.dry_run:
            await db.rollback()
        else:
            await db.commit()

        if args.with_staff and not args.dry_run:
            print("Перенос людей и составов…")
            await import_staff(db, args.cache_db, stats)
            await db.commit()

    conn.close()
    elapsed = (datetime.now() - started).total_seconds()
    print("\n=== Итог импорта ===")
    for key, value in stats.items():
        print(f"  {key:16} {value}")
    print(f"  время            {elapsed:.1f} c")
    if args.dry_run:
        print("  (dry-run: в базу ничего не записано)")
    else:
        print("  Проверка: python -m uvicorn app.main:app → /api/v1/titles?limit=5")


if __name__ == "__main__":
    asyncio.run(main())
