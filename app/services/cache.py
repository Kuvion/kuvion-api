"""Кэш готовых сборок в БД (главная, расписание) — таблица cache_entries.

Схема как у старой версии (SQLite-таблица cache: key/value/timestamp):
тяжёлая сборка делается редко (главная — раз в сутки), а раздаётся из
сохранённого пула — экономия квот внешних API и запросов к БД.

Три состояния ключа (как get_cache_kp в старом main.py):
  • свежий  (age <= ttl)      — отдаём сразу;
  • протухший (age <= stale)  — отдаём старое, пересборку запускаем в фоне
                                (stale-while-revalidate);
  • отсутствует/совсем старый — собираем сейчас (первый запуск).
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.core import CacheEntry

log = logging.getLogger("kuvion")


def _age_seconds(updated_at: datetime | None) -> float:
    """Возраст записи в секундах (None — записи нет)."""
    if updated_at is None:
        return float("inf")
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - updated_at).total_seconds())


async def cache_get(db: AsyncSession, key: str, max_age: float) -> dict | None:
    """Кэш по ключу, если он не старше max_age секунд.

    Возвращает payload или None; словарь десериализуется из JSONB заново —
    безопасно менять (накладывать пользовательские статусы).
    """
    row = (await db.execute(
        select(CacheEntry).where(CacheEntry.key == key)
    )).scalar_one_or_none()
    if row is None:
        return None
    if _age_seconds(row.updated_at) > max_age:
        return None
    return row.payload if isinstance(row.payload, dict) else None


async def cache_age(db: AsyncSession, key: str) -> float:
    """Возраст ключа в секундах (inf — ключа нет)."""
    row = (await db.execute(
        select(CacheEntry.updated_at).where(CacheEntry.key == key)
    )).scalar_one_or_none()
    return _age_seconds(row)


async def cache_set(db: AsyncSession, key: str, payload: dict) -> None:
    """Записать сборку в кэш (merge существующей записи по ключу)."""
    row = (await db.execute(
        select(CacheEntry).where(CacheEntry.key == key)
    )).scalar_one_or_none()
    if row is None:
        db.add(CacheEntry(key=key, payload=payload))
    else:
        row.payload = payload
        row.updated_at = datetime.now(timezone.utc)
    await db.commit()
