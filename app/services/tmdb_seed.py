"""Наполнение каталога из TMDB — как строилась главная в старой версии.

Сценарий: каталог пуст (первый запуск / чистая база) + задан ключ TMDB
(keys.json → "tmdb" или .env → TMDB_TOKEN). Сеялка за один проход:
  1. забирает ряды главной у TMDB (тренды недели, популярные фильмы,
     топ фильмов, новинки, популярные сериалы, топ сериалов, аниме JP);
  2. IMDb/Kinopoisk-мост через /external_ids — проставленный kinopoisk_id
     сразу включает плеер Kinobox на странице тайтла;
  3. карточки заливаются в titles/external_ids/genres идемпотентно:
     существующие записи (например, после импорта старого каталога)
     не перезаписываются — только дополняются недостающими полями.

Запуск вручную: python -m scripts.seed_tmdb [--limit 20] [--bridge 60]
Автозапуск при пустом каталоге — app/main.py (lifespan, фоновая задача).
"""
import asyncio

from sqlalchemy import select

from app.models.catalog import ExternalId, Genre, Title, TitleGenre
from app.services.identity import build_slug
from app.services.images import kp_poster_url
from app.services.normalize import normalize_title


def _log(msg: str) -> None:
    print(f"[kuvion-tmdb] {msg}", flush=True)


class _GenreCache:
    """Жанры по ключу-слагу («Драма» и «драма» — один жанр)."""

    def __init__(self, db):
        self.db = db
        self.by_key: dict[str, Genre] = {}

    async def get(self, name: str) -> Genre | None:
        name = (name or "").strip()
        if not name:
            return None
        key = normalize_title(name)[:60] or name.lower()
        if key not in self.by_key:
            genre = await self.db.scalar(select(Genre).where(Genre.slug == key))
            if genre is None:
                genre = Genre(slug=key, name_ru=name, kind="title")
                self.db.add(genre)
                await self.db.flush()
            self.by_key[key] = genre
        return self.by_key[key]


async def _find_by_ext(db, source: str, value: str) -> Title | None:
    row = await db.scalar(
        select(ExternalId).where(ExternalId.source == source, ExternalId.value == value)
    )
    if row:
        return await db.get(Title, row.title_id)
    return None


async def _link_ext(db, title: Title, source: str, value: str | None) -> bool:
    """Добавить внешний ID, если его ещё нет (у любой карточки)."""
    value = str(value or "").strip()
    if not value:
        return False
    row = await db.scalar(
        select(ExternalId).where(
            ExternalId.title_id == title.id,
            ExternalId.source == source,
            ExternalId.value == value,
        )
    )
    if row:
        return False
    # «эксклюзивные» источники (anilibria и др.) глобально уникальны;
    # tmdb/imdb/kinopoisk могут встречаться у сезонов — не проверяем
    db.add(ExternalId(title_id=title.id, source=source, value=value))
    return True


async def upsert_title(db, item: dict, genres_cache: _GenreCache,
                       stats: dict, mark_new: bool = False) -> tuple[Title | None, bool]:
    """Карточка TMDB → titles/external_ids/genres. Существующие не трогаем.

    Возвращает (тайтл, создан ли) — главной нужно знать, какие карточки
    только что родились (им фоном добираем полные карточки Кинопоиска)."""
    tmdb_id = item.get("tmdb_id")
    ext = item.get("_ext") or {}
    kp_id = str(ext.get("kinopoisk_id") or "").strip()
    if kp_id and not kp_id.isdigit():
        kp_id = ""
    imdb_id = str(ext.get("imdb_id") or "").strip()

    # поиск существующей карточки: tmdb → kinopoisk → imdb
    title = (await _find_by_ext(db, "tmdb", tmdb_id)) if tmdb_id else None
    if title is None and kp_id:
        title = await _find_by_ext(db, "kinopoisk", kp_id)
    if title is None and imdb_id:
        title = await _find_by_ext(db, "imdb", imdb_id)

    created = title is None
    if created:
        slug = build_slug(kinopoisk=kp_id or None, imdb=imdb_id or None,
                          tmdb=tmdb_id, title=item.get("name_ru"), year=item.get("year"))
        # защита от редкой коллизии slug (карточка есть, а external_ids нет)
        clash = await db.scalar(select(Title).where(Title.slug == slug))
        if clash:
            title = clash
            created = False
        else:
            title = Title(
                slug=slug,
                kind=item.get("kind") or "film",
                name_ru=item.get("name_ru") or "Без названия",
                name_orig=item.get("name_orig"),
                description=item.get("description"),
                year=item.get("year"),
                release_status="done",
                rating=item.get("rating"),
                popularity=item.get("popularity") or 0,
                # голоса TMDB — сортировка «популярные» (без голосов карточка
                # уехала бы в конец каталога, как kodik-минималки)
                vote_count=int(item.get("vote_count") or 0),
                # картинки — только с Кинопоиска (решение владельца):
                # image.tmdb.org части посетителей не грузится, поэтому
                # постер ставим по kp-id (стабильный адрес сервиса КП,
                # без квоты API), а TMDB-фон не пишем вовсе — широкий кадр
                # придёт с полной карточкой КП (coverUrl) при дозаправке
                poster_url=kp_poster_url(kp_id),
                wide_urls=[],
                extra={"format": item.get("format"), "source": "tmdb"},
            )
            db.add(title)
            await db.flush()
            stats["created"] += 1

    # существующие карточки не перезаписываем — только заполняем пробелы;
    # картинки — только с Кинопоиска: TMDB-постер/фонд сюда не пишем
    changed = False
    if not title.poster_url and kp_poster_url(kp_id):
        title.poster_url = kp_poster_url(kp_id)
        changed = True
    if not title.description and item.get("description"):
        title.description = item["description"]
        changed = True
    if title.rating is None and item.get("rating"):
        title.rating = item["rating"]
        changed = True
    if item.get("popularity"):
        title.popularity = max(title.popularity or 0, int(item["popularity"]))
        changed = True
    if mark_new and not title.is_new:
        title.is_new = True
        changed = True
    if changed:
        stats["updated"] += 1

    # внешние ID
    linked = False
    for source, value in (("tmdb", tmdb_id), ("kinopoisk", kp_id), ("imdb", imdb_id)):
        if await _link_ext(db, title, source, value):
            linked = True
    if linked:
        stats["ext_ids"] += 1

    # жанры (без повторов внутри карточки)
    if created:
        existing_genres: set = set()
    else:
        existing_genres = set(await db.scalars(
            select(TitleGenre.genre_id).where(TitleGenre.title_id == title.id)
        ))
    for name in (item.get("genres") or [])[:8]:
        genre = await genres_cache.get(name)
        if genre and genre.id not in existing_genres:
            db.add(TitleGenre(title_id=title.id, genre_id=genre.id))
            existing_genres.add(genre.id)
            stats["genres"] += 1
    return title, created


async def catalog_is_empty(db) -> bool:
    return (await db.scalar(select(Title.id).limit(1))) is None


async def seed_from_tmdb(log=_log, limit: int = 20, bridge: int = 60) -> dict:
    """Залить ряды главной TMDB в каталог. Идемпотентно, безопасно повторять."""
    from app.core.config import get_settings
    from app.core.db import get_sessionmaker
    from app.providers.tmdb import TmdbProvider

    cfg = get_settings()
    if not cfg.tmdb_token:
        log("ключ TMDB не задан (keys.json → \"tmdb\") — наполнение пропущено")
        return {"created": 0, "updated": 0, "ext_ids": 0, "genres": 0}

    stats = {"created": 0, "updated": 0, "ext_ids": 0, "genres": 0, "skipped": 0}
    provider = TmdbProvider()
    try:
        log("забираю списки главной у TMDB…")
        lists = await provider.home_lists(limit=limit)

        # IMDb/Kinopoisk-мост: внешние id для первых bridge карточек —
        # kinopoisk_id включает Kinobox, imdb_id склеивает карточки
        unique: list[dict] = []
        seen: set[str] = set()
        for rows in lists.values():
            for it in rows:
                key = f"{it['tmdb_id']}|{it['kind']}"
                if key not in seen:
                    seen.add(key)
                    unique.append(it)
        bridge_items = unique[:max(0, bridge)]
        log(f"карточек: {len(unique)}, мост external_ids для {len(bridge_items)}…")

        sem = asyncio.Semaphore(6)

        async def fetch_ext(it: dict) -> None:
            try:
                async with sem:
                    it["_ext"] = await provider.external_ids(it["tmdb_id"], it["media_type"])
            except Exception:  # noqa: BLE001 — мост необязателен
                it["_ext"] = {}

        await asyncio.gather(*(fetch_ext(it) for it in bridge_items))

        sessionmaker = get_sessionmaker()
        async with sessionmaker() as db:
            genres_cache = _GenreCache(db)
            for list_name, rows in lists.items():
                for it in rows:
                    try:
                        async with db.begin_nested():
                            await upsert_title(db, it, genres_cache, stats,
                                               mark_new=list_name == "new")
                    except Exception as ex:  # noqa: BLE001 — одна карточка не роняет сеялку
                        log(f"  ! {it.get('name_ru')}: {ex}")
                        stats["skipped"] += 1
                        genres_cache = _GenreCache(db)
                await db.commit()
        log(f"готово: новых {stats['created']}, обновлено {stats['updated']}, "
            f"внешних id {stats['ext_ids']}, пропущено {stats['skipped']}")
    except Exception as ex:  # noqa: BLE001 — сеялка не должна ронять приложение
        log(f"ошибка TMDB: {ex} — каталог остался как был")
    finally:
        await provider.close()
    return stats


async def seed_if_empty(log=_log) -> None:
    """Автозапуск: наполнить каталог из TMDB, если он пуст (первый старт)."""
    from app.core.db import get_sessionmaker

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        if not await catalog_is_empty(db):
            return
    log("каталог пуст — наполняю из TMDB в фоне (главная соберётся сама)…")
    await seed_from_tmdb(log=log)
