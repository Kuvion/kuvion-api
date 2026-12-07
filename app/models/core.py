"""Служебные таблицы: кэш готовых сборок (главная, расписание)."""
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BigIntPK
from app.models.catalog import Json


class CacheEntry(Base):
    """Кэш тяжёлых сборок в БД — как таблица cache в старой версии.

    Главная собирается раз в сутки и раздаётся из «сохранённого пула»
    (экономия квот внешних API и запросов к БД), расписание AniLiberty —
    раз в полчаса. payload — готовый JSON ответа.
    """
    __tablename__ = "cache_entries"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(unique=True, index=True)
    payload: Mapped[dict] = mapped_column(Json, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
