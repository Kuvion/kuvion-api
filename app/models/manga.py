"""Манга (расширение): карточки, главы, статусы чтения. Reader-API (страницы глав)
подключим после выбора источника манги — схема уже готова."""
from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.core.db import Base, BigIntPK

Json = JSONB().with_variant(JSON(), "sqlite")

MANGA_KINDS = ("manga", "manhwa", "manhua")
MANGA_KIND_RU = {"manga": "Манга", "manhwa": "Манхва", "manhua": "Маньхуа"}
MANGA_STATUSES = ("watching", "planned", "watched", "onhold", "dropped")
MANGA_STATUS_RU = {
    "watching": "Читаю", "planned": "Буду читать", "watched": "Прочитано",
    "onhold": "Отложено", "dropped": "Бросил",
}


class MangaTitle(Base):
    __tablename__ = "manga_titles"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="manga")  # manga|manhwa|manhua
    name_ru: Mapped[str] = mapped_column(String(255), index=True)
    name_orig: Mapped[str | None] = mapped_column(String(255))
    # нормализованные названия для поиска без локали БД (как у catalog.Title;
    # ensure_search_support добавляет колонку в существующую БД и триграммный индекс)
    search_blob: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    year: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    pub_status: Mapped[str] = mapped_column(String(16), default="ongoing")  # ongoing|done
    chapters: Mapped[int] = mapped_column(Integer, default=0)
    volumes: Mapped[int] = mapped_column(Integer, default=0)
    cadence: Mapped[str | None] = mapped_column(String(16))  # weekly|monthly
    start_date: Mapped[date | None] = mapped_column(Date)
    last_date: Mapped[date | None] = mapped_column(Date)
    author: Mapped[str | None] = mapped_column(String(128))
    publisher: Mapped[str | None] = mapped_column(String(128))
    magazine: Mapped[str | None] = mapped_column(String(128))
    age: Mapped[str | None] = mapped_column(String(8))  # 16+
    rating: Mapped[float | None] = mapped_column(default=None)
    popularity: Mapped[int] = mapped_column(Integer, default=0)
    poster_url: Mapped[str | None] = mapped_column(Text)
    wide_urls: Mapped[list] = mapped_column(Json, default=list)
    extra: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MangaChapter(Base):
    __tablename__ = "manga_chapters"
    __table_args__ = (UniqueConstraint("manga_id", "number", name="uq_manga_chapter"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("manga_titles.id", ondelete="CASCADE"), index=True)
    number: Mapped[float] = mapped_column(default=0)  # 139, 139.5 ...
    name: Mapped[str | None] = mapped_column(String(255))
    pages: Mapped[int] = mapped_column(Integer, default=0)
    volume: Mapped[int | None] = mapped_column(Integer)
    source_url: Mapped[str | None] = mapped_column(Text)  # где взять страницы (источник выберем позже)
    released_at: Mapped[date | None] = mapped_column(Date)


class MangaStatus(Base):
    """Список манги пользователя («Мой список» для чтения)."""
    __tablename__ = "manga_status"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("manga_titles.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    score: Mapped[int | None] = mapped_column(Integer)
    chapters_read: Mapped[int] = mapped_column(Integer, default=0)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# search_blob считается в Python — не зависит от локали БД (см. catalog.Title)
from sqlalchemy import event  # noqa: E402

from app.services.normalize import build_search_blob  # noqa: E402


@event.listens_for(MangaTitle, "before_insert")
@event.listens_for(MangaTitle, "before_update")
def _manga_search_blob(mapper, connection, target):  # noqa: ANN001
    alts = (target.extra or {}).get("alt_names") or []
    target.search_blob = build_search_blob(target.name_ru, target.name_orig, alt=alts)
