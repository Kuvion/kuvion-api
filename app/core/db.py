"""Асинхронная БД: engine, сессии, Base, авто-создание таблиц."""
from collections.abc import AsyncIterator

from sqlalchemy import BigInteger, Integer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

# BigInteger PK на PostgreSQL, обычный Integer на SQLite (иначе autoincrement не работает)
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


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
