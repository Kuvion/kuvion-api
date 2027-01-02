"""Асинхронная БД: engine, сессии, Base, авто-создание таблиц."""
import logging
from collections.abc import AsyncIterator, Sequence

from sqlalchemy import BigInteger, Integer, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

log = logging.getLogger("kuvion")

# BigInteger PK на PostgreSQL, обычный Integer на SQLite (иначе autoincrement не работает)
BigIntPK = BigInteger().with_variant(Integer, "sqlite")

# таблицы с поисковым блобом (titles, persons, manga_titles)
SEARCH_BLOB_TABLES = ("titles", "persons", "manga_titles")


class Base(DeclarativeBase):
    pass


_engine = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine():
    global _engine
    if _engine is None:
        cfg = get_settings()
        kwargs: dict = {"pool_pre_ping": True}
        if cfg.is_postgres:
            kwargs.update(pool_size=10, max_overflow=20)
        _engine = create_async_engine(cfg.database_url, **kwargs)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _sessionmaker


async def session_dep() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


async def create_all() -> None:
    """v0.1: создаём таблицы из метаданных (после стабилизации схемы — Alembic)."""
    # импортируем все модели, чтобы они зарегистрировались в Base.metadata
    import app.models  # noqa: F401

    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_search_support()
    await ensure_catalog_columns()
    await ensure_user_columns()
    await ensure_progress_columns()
    await ensure_kinopoisk_images()


async def ensure_progress_columns() -> None:
    """watch_progress: колонки time/duration (позиция в секундах).

    Позицию в секундах сообщают сами плееры (наш <video> и alloha через
    postMessage) — по ней страница тайтла возобновляет просмотр с места
    остановки. create_all не добавляет колонки к уже созданным таблицам:
    докидываем вручную и для PostgreSQL, и для SQLite."""
    cols = {"time": "DOUBLE PRECISION", "duration": "DOUBLE PRECISION"}
    if get_settings().is_postgres:
        async with get_engine().begin() as conn:
            for name, decl in cols.items():
                await conn.execute(
                    text(f"ALTER TABLE watch_progress ADD COLUMN IF NOT EXISTS {name} {decl}")
                )
        return
    from sqlalchemy import inspect as sa_inspect

    def _sync(conn):  # noqa: ANN001
        insp = sa_inspect(conn)
        if "watch_progress" not in insp.get_table_names():
            return
        have = {c["name"] for c in insp.get_columns("watch_progress")}
        for name, decl in cols.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE watch_progress ADD COLUMN {name} {decl}"))

    async with get_engine().begin() as conn:
        await conn.run_sync(_sync)


async def ensure_kinopoisk_images() -> int:
    """Картинки каталога — только с Кинопоиска (решение владельца).

    Тайтлы, созданные мостом TMDB→КП (services/home_feed → tmdb_seed),
    получали постер и широкий кадр с CDN image.tmdb.org — у части
    посетителей он не загружается, и «Продолжить смотреть»/hero главной
    показывали мёртвые картинки. Идемпотентная разовая замена в данных:
      • poster_url с image.tmdb.org → стабильный постер Кинопоиска
        https://kinopoiskapiunofficial.tech/images/posters/kp/{kp_id}.jpg
        (адрес-редирект самого сервиса, без расхода квоты API);
      • из wide_urls TMDB-ссылки убираются (широкий кадр приходит с
        полной карточкой КП — coverUrl; до этого карточки показывают
        постер, hero собирается из тайтлов с живыми wide);
      • кэш главной (spaces_home_v3) сбрасывается — в нём лежали уже
        собранные карточки со старыми TMDB-ссылками.

    Новые записи TMDB-картинки больше не получают (tmdb_seed), поэтому
    повторный запуск ничего не находит. Возвращает число тайтлов.
    """
    from sqlalchemy import or_, select

    from app.models.catalog import ExternalId, Title
    from app.services.images import drop_tmdb_urls, is_tmdb_url, kp_poster_url

    pat = "%image.tmdb.org%"
    wide_cond = (
        text("wide_urls::text LIKE :p") if get_settings().is_postgres
        else text("wide_urls LIKE :p")   # SQLite хранит JSON как TEXT
    )

    total = 0
    try:
        sm = get_sessionmaker()
        async with sm() as session:
            rows = (await session.execute(
                select(Title.id, Title.poster_url, Title.wide_urls).where(or_(
                    Title.poster_url.like(pat),
                    wide_cond.bindparams(p=pat),
                ))
            )).all()
            if not rows:
                return 0
            ids = [r.id for r in rows]
            kp_rows = (await session.execute(
                select(ExternalId.title_id, ExternalId.value).where(
                    ExternalId.source == "kinopoisk",
                    ExternalId.title_id.in_(ids),
                )
            )).all()
            kp_by_title = {tid: (val or "").strip() for tid, val in kp_rows}

            for r in rows:
                t = await session.get(Title, r.id)
                if t is None:
                    continue
                changed = False
                if is_tmdb_url(t.poster_url):
                    t.poster_url = kp_poster_url(kp_by_title.get(t.id))  # None → без постера
                    changed = True
                wide = drop_tmdb_urls(t.wide_urls)
                if wide != (t.wide_urls or []):
                    t.wide_urls = wide
                    changed = True
                total += changed
            # кэш главной мог хранить старые карточки со ссылками TMDB;
            # заодно вычищаем и осиротевший ключ прошлой версии (v2)
            from app.models.core import CacheEntry

            stale = (await session.execute(
                select(CacheEntry).where(
                    CacheEntry.key.in_(("spaces_home_v3", "spaces_home_v2")))
            )).scalars().all()
            for row in stale:
                await session.delete(row)
            await session.commit()
        if total:
            log.info("картинки каталога: %d тайтлов переведены с TMDB на Кинопоиск", total)
    except Exception as ex:  # noqa: BLE001 — миграция опциональна, старт не роняем
        log.warning("замена TMDB-картинок на Кинопоиск не удалась (%s)", ex)
        return 0
    return total


async def ensure_catalog_columns() -> None:
    """Добор колонок, которых не было в момент первого переноса базы.

    create_all не добавляет колонки к уже созданным таблицам — для БД,
    перенесённой ДО появления колонки, добавляем вручную. vote_count
    (голоса TMDB из старого каталога) — драйвер сортировки «популярные»:
    бэкфилл значений делает scripts/backfill_vote_count.py, здесь —
    только схема (0 = «в конец каталога», как в старой версии).
    """
    if not get_settings().is_postgres:
        return  # SQLite (тесты): колонка уже есть из метаданных
    async with get_engine().begin() as conn:
        await conn.execute(
            text("ALTER TABLE titles ADD COLUMN IF NOT EXISTS vote_count INTEGER NOT NULL DEFAULT 0")
        )
        try:
            await conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_titles_vote_count ON titles (vote_count)")
            )
        except Exception as ex:  # noqa: BLE001 — индекс опционален
            log.warning("индекс vote_count создать не удалось (%s) — сортировка будет медленнее", ex)


async def ensure_user_columns() -> None:
    """Колонки бана для админ-панели (ban_reason/banned_until, role=moderator).

    create_all не меняет существующие таблицы — добавляем вручную и для
    PostgreSQL (ALTER … IF NOT EXISTS), и для SQLite (pragma table_info).
    """
    cols = {
        "ban_reason": "VARCHAR(255)",
        "banned_until": "TIMESTAMP WITH TIME ZONE",
        # «выйти со всех устройств»: токены с ver < token_version отклоняются
        "token_version": "INTEGER NOT NULL DEFAULT 0",
    }
    if get_settings().is_postgres:
        async with get_engine().begin() as conn:
            for name, decl in cols.items():
                await conn.execute(
                    text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {name} {decl}")
                )
        # list_status.status стал необязательным: строка может жить ради
        # избранного/оценки без статуса (create_all это не умеет)
        try:
            await conn.execute(
                text("ALTER TABLE list_status ALTER COLUMN status DROP NOT NULL")
            )
        except Exception as ex:  # noqa: BLE001 — миграция опциональна
            log.warning("list_status.status NOT NULL снять не удалось (%s)", ex)
        return
    # SQLite: колонки из метаданных есть у новых БД; докидываем старым
    from sqlalchemy import inspect as sa_inspect

    def _sync(conn):  # noqa: ANN001
        insp = sa_inspect(conn)
        if "users" not in insp.get_table_names():
            return
        have = {c["name"] for c in insp.get_columns("users")}
        for name, decl in cols.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {decl}"))

    async with get_engine().begin() as conn:
        await conn.run_sync(_sync)


async def ensure_search_support() -> None:
    """search_blob для существующих таблиц + триграммный индекс (PostgreSQL).

    create_all не добавляет колонки к уже созданным таблицам — для БД,
    перенесённой со старой версии, добавляем колонку вручную. pg_trgm
    ускоряет и LIKE по блобу, и нечёткий поиск «%» (опечатки); если
    расширение создать нельзя — поиск работает и без него, просто сканом.
    """
    if not get_settings().is_postgres:
        return  # SQLite (тесты): колонка уже есть из метаданных, LIKE и так работает
    async with get_engine().begin() as conn:
        for table in SEARCH_BLOB_TABLES:
            await conn.execute(
                text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS search_blob TEXT")
            )
        try:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            for table in SEARCH_BLOB_TABLES:
                await conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS ix_{table}_search_trgm "
                    f"ON {table} USING gin (search_blob gin_trgm_ops)"
                ))
        except Exception as ex:  # noqa: BLE001 — расширение опционально
            log.warning("pg_trgm недоступен (%s) — поиск без триграммного индекса", ex)


async def backfill_search_blobs() -> int:
    """Заполнить search_blob (NULL → вычисленный) для уже существующих записей.

    Идемпотентно: слушатели моделей заполняют блоб у новых записей сами,
    здесь добираем только NULL (миграция старой базы). Возвращает число
    обновлённых строк. На ~80k записей занимает десятки секунд.
    """
    from sqlalchemy import select

    from app.models.catalog import Person, Title
    from app.models.manga import MangaTitle
    from app.services.normalize import build_search_blob

    sm = get_sessionmaker()
    total = 0
    async with sm() as session:
        for model in (Title, Person, MangaTitle):
            while True:
                rows = (await session.execute(
                    select(model.id, model.name_ru, model.name_orig)
                    .where(model.search_blob.is_(None))
                    .order_by(model.id)
                    .limit(1000)
                )).all()
                if not rows:
                    break
                if model is Title:
                    alt_rows = (await session.execute(
                        select(Title.id, Title.alt_names)
                        .where(Title.id.in_([r[0] for r in rows]), Title.search_blob.is_(None))
                    )).all()
                    alts = {rid: (alt or []) for rid, alt in alt_rows}
                else:
                    alts = {}
                await session.execute(
                    update(model),
                    [
                        {
                            "id": rid,
                            "search_blob": build_search_blob(
                                name_ru, name_orig,
                                alt=alts.get(rid) if model is Title else None,
                            ),
                        }
                        for rid, name_ru, name_orig in rows
                    ],
                )
                await session.commit()
                total += len(rows)
                if total % 5000 == 0:
                    log.info("backfill search_blob: %d записей…", total)
    if total:
        log.info("backfill search_blob: готово, %d записей", total)
    return total


async def dispose() -> None:
    """Закрыть engine и сбросить кэш соединений.

    На Windows open handle не даёт удалить файл SQLite (WinError 32),
    поэтому тесты вызывают это перед удалением временной базы.
    """
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
