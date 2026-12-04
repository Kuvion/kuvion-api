"""Интеграционный тест импортёра: синтетический catalog.db старой схемы
(строки — реальные образцы из отчёта по старой базе) → новая база.

Импортёр запускается подпроцессом с отдельной SQLite-базой назначения,
затем база проверяется напрямую.
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

OLD_COLUMNS = (
    "canonical_id, kinopoisk_id, imdb_id, tmdb_id, kodik_id, kodik_link, "
    "anilibria_id, anilibria_alias, title, original_title, alternative_titles, "
    "year, type, genres, countries, poster, cover, description, "
    "short_description, rating_kp, rating_imdb, rating_tmdb, vote_count_tmdb, "
    "sources, updated_at, title_norm, search_blob"
)


def make_old_db(path: Path) -> None:
    """Три записи как в реальной старой базе: kp-фильм, kp-аниме с Kodik+
    Anilibria, и «титульный» ключ без внешних ID."""
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE title_catalog ({OLD_COLUMNS})")
    rows = [
        # Менталист — сериал, но в старой базе тип «Фильм» (переносим как есть)
        ("kp:412344", "412344", "tt1196946", "5920", "", "", "", "",
         "Менталист", "The Mentalist", json.dumps(["Менталист", "The Mentalist"]),
         "2008", "Фильм", json.dumps(["триллер", "драма", "криминал"]),
         json.dumps(["США"]), "https://p/412344.jpg", "https://c/cover.jpg",
         "Патрик Джейн - детектив", "Одинокий гений дедукции", 8.1, 8.2, 8.4, 5043,
         json.dumps({"kinopoisk": {"id": "412344"}}), 1795526647.0, "менталист",
         "менталистthementalist"),
        # Блич — аниме с kodik_link и anilibria (реальная строка из отчёта)
        ("kp:258621", "258621", "tt0434665", "30984", "",
         "//kodikplayer.com/serial/5310/17f3fceceed7bd5d644e9d236522d7ee/720p",
         "8452", "bleach", "Блич", "Bleach",
         json.dumps(["Блич", "Bleach", "Блич [ТВ-1]"]),
         "2004", "Аниме", json.dumps(["аниме", "боевик", "фэнтези"]),
         json.dumps(["Япония"]), "https://p/258621.jpg", "https://c/bleach.jpg",
         "Ичиго Куросаки - 15-тилетний подросток.", "", 8.0, 8.2, 8.3, 2328,
         json.dumps({"kodik": {"link": "//kodikplayer.com/serial/5310/x/720p"}}),
         1793511466.0, "блич", "бличbleach"),
        # запись без внешних ID: title-ключ, год null, нераспознанный тип
        ("title:западня:1950", "", "", "", "", "", "", "",
         "Западня", "", json.dumps(["Западня"]), "1950", "Советское кино",
         json.dumps(["драма"]), json.dumps(["Россия"]), "", "", "Старый фильм", "",
         None, None, None, 0, "{}", 1787466745.0, "западня", "западня"),
    ]
    conn.executemany(
        f"INSERT INTO title_catalog ({OLD_COLUMNS}) VALUES ({','.join('?' * 27)})", rows
    )
    conn.commit()
    conn.close()


def make_old_cache_db(path: Path, kp_ids: list[str]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE kp_staff (staff_id TEXT PRIMARY KEY, name_ru TEXT, name_en TEXT, "
        "poster_url TEXT, profession TEXT, birth_date TEXT, death_date TEXT, "
        "facts_json TEXT, updated_at REAL, films_synced INTEGER)"
    )
    conn.execute(
        "CREATE TABLE kp_title_staff (kp_id TEXT, staff_id TEXT, profession_key TEXT, "
        "title TEXT, poster TEXT, year TEXT, type TEXT, rating_kp REAL, role TEXT, "
        "PRIMARY KEY (kp_id, staff_id, profession_key))"
    )
    conn.execute("INSERT INTO kp_staff VALUES ('71427','Франсуа Клюзе','François Cluzet',"
                 "'https://photo.jpg','Актеры',NULL,NULL,'{}',0,0)")
    for kp in kp_ids:
        conn.execute(
            "INSERT INTO kp_title_staff VALUES (?,?, 'ACTOR','Менталист','', '2008','',8.1,'')",
            (kp, "71427"),
        )
    conn.commit()
    conn.close()


def test_import_legacy(tmp_path):
    old_db = tmp_path / "catalog.db"
    old_cache = tmp_path / "cache.db"
    target_db = tmp_path / "new.db"
    make_old_db(old_db)
    make_old_cache_db(old_cache, ["412344"])

    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite+aiosqlite:///{target_db}",
        "SECRET_KEY": "import-test",
        "MODULES": "none",
        # вывод дочернего процесса всегда UTF-8: иначе на Windows родитель
        # декодирует его как cp1251 и падает с UnicodeDecodeError
        "PYTHONIOENCODING": "utf-8",
    }
    result = subprocess.run(
        [sys.executable, "-m", "scripts.import_legacy",
         "--db", str(old_db), "--cache-db", str(old_cache), "--with-staff"],
        cwd=ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    assert result.returncode == 0, result.stderr + result.stdout

    # проверяем итоги (формат вывода: «  <ключ>           <число>»)
    import re

    def stat_line(key: str) -> str:
        m = re.search(rf"^\s+{key}\s+(\d+)\s*$", result.stdout, re.MULTILINE)
        assert m, f"нет строки «{key}» в выводе:\n{result.stdout}"
        return m.group(1)

    assert stat_line("titles") == "3"
    assert stat_line("ext_ids") == "7"
    assert stat_line("kodik_links") == "1"
    assert stat_line("anilibria") == "1"
    assert stat_line("pending_review") == "1"
    assert stat_line("persons") == "1"
    assert stat_line("roles") == "1"

    import asyncio

    from sqlalchemy import select

    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{target_db}"
    # отдельный процесс уже записал базу; читаем свежим движком
    from app.core.config import get_settings

    get_settings.cache_clear()
    import app.core.db as core_db

    core_db._engine = None
    core_db._sessionmaker = None

    from app.models.catalog import ExternalId, Genre, Person, Role, Title, TitleGenre
    from app.models.players import TitlePlayer

    async def verify():
        async with core_db.get_sessionmaker()() as db:
            titles = {t.slug: t for t in (await db.scalars(select(Title)))}
            assert set(titles) == {"kp:412344", "kp:258621", "title:западня:1950"}

            m = titles["kp:412344"]
            assert m.kind == "film" and m.name_ru == "Менталист"
            assert m.rating == 8.1

            bleach = titles["kp:258621"]
            assert bleach.kind == "anime"
            assert bleach.alt_names == ["Bleach", "Блич [ТВ-1]"]

            zap = titles["title:западня:1950"]
            # нераспознанный тип → pending_review + заглушка film
            assert zap.extra.get("visibility") == "pending_review"

            ext = {(e.source, e.value): e.title_id for e in (await db.scalars(select(ExternalId)))}
            assert ("kinopoisk", "258621") in ext
            assert ("imdb", "tt0434665") in ext
            assert ("anilibria", "8452") in ext
            assert ("tmdb", "5920") in ext

            players = list(await db.scalars(select(TitlePlayer)))
            kodik = [p for p in players if p.source_id == "kodik"]
            assert len(kodik) == 1 and kodik[0].url.startswith("https://kodikplayer.com")
            anilibria = [p for p in players if p.source_id == "anilibria"]
            assert anilibria[0].kind == "hls" and anilibria[0].url == "bleach"

            genres = list(await db.scalars(select(Genre)))
            assert any(g.name_ru == "аниме" for g in genres)

            roles = list(await db.scalars(select(Role)))
            assert len(roles) == 1 and roles[0].person_id is not None
            persons = list(await db.scalars(select(Person)))
            assert persons[0].name_ru == "Франсуа Клюзе"

    asyncio.run(verify())

    # чистим глобальное состояние для остальных тестов
    get_settings.cache_clear()
    core_db._engine = None
    core_db._sessionmaker = None
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
    get_settings.cache_clear()
