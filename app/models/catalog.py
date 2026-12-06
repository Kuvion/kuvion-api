"""Каталог: тайтлы, внешние ID, жанры, страны, франшизы, сезоны, серии, персоны.

ID-политика:
  • titles.id — внутренний числовой ID, публичный идентификатор API;
  • titles.slug — канонический ключ-строка: "kp:301" (если есть ID Кинопоиска)
    либо "title:Name:Year:Kind" (если нет) — как в старой версии сайта;
  • external_ids — все внешние ID источников (kinopoisk, shikimori, imdb, ...).
"""
from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.core.db import Base, BigIntPK

# JSONB на PostgreSQL, JSON на SQLite (smoke-тесты)
Json = JSONB().with_variant(JSON(), "sqlite")

KINDS = ("film", "serial", "anime", "cartoon")
KIND_RU = {"film": "Фильм", "serial": "Сериал", "anime": "Аниме", "cartoon": "Мультфильм"}
RELEASE_STATUS = ("ongoing", "done", "announced")


class Title(Base):
    __tablename__ = "titles"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)  # film|serial|anime|cartoon
    name_ru: Mapped[str] = mapped_column(String(255), index=True)
    name_orig: Mapped[str | None] = mapped_column(String(255))
    alt_names: Mapped[list] = mapped_column(Json, default=list)  # альтернативные названия (поиск)
    # нормализованные (нижний регистр, без пунктуации) все названия одним блобом —
    # поиск по нему не зависит от локали БД (см. services/normalize.py::build_search_blob)
    search_blob: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    year: Mapped[int | None] = mapped_column(Integer, index=True)
    end_year: Mapped[int | None] = mapped_column(Integer)
    release_status: Mapped[str] = mapped_column(String(16), default="done", index=True)  # ongoing|done|announced
    age_rating: Mapped[str | None] = mapped_column(String(8))
    duration_min: Mapped[int | None] = mapped_column(Integer)
    rating: Mapped[float | None] = mapped_column(default=None, index=True)  # primary-рейтинг (денормализован)
    is_new: Mapped[bool] = mapped_column(Boolean, default=False)
    popularity: Mapped[int] = mapped_column(Integer, default=0, index=True)  # «pop»
    # голоса TMDB (как vote_count_tmdb в старом каталоге) — драйвер сортировки
    # «по популярности» и рядов главной. У kodik-минималок (индийские сериалы
    # и старые записи без моста в TMDB) голосов нет — 0, и по COALESCE-сортировке
    # они уходят в самый конец каталога, как в старой версии
    vote_count: Mapped[int] = mapped_column(Integer, default=0, index=True)
    poster_url: Mapped[str | None] = mapped_column(Text)
    wide_urls: Mapped[list] = mapped_column(Json, default=list)  # [wide, wide2, ...]
    stills: Mapped[list] = mapped_column(Json, default=list)     # кадры
    trailer_url: Mapped[str | None] = mapped_column(Text)        # YouTube
    extra: Mapped[dict] = mapped_column(Json, default=dict)       # прочее (рейтинги источников и т.п.)

    # аниме: «одна карточка на сезон» + место во франшизе (таймлайн)
    franchise_id: Mapped[int | None] = mapped_column(
        ForeignKey("franchises.id", ondelete="SET NULL"), index=True
    )
    season_number: Mapped[int | None] = mapped_column(Integer)
    timeline_kind: Mapped[str | None] = mapped_column(String(32))  # «Сезон 1», «OVA», «Фильм» ...
    timeline_position: Mapped[int | None] = mapped_column(Integer)  # порядок в хронологии

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    external: Mapped[list["ExternalId"]] = relationship(
        back_populates="title", cascade="all, delete-orphan", lazy="selectin"
    )
    genres: Mapped[list["Genre"]] = relationship(secondary="title_genres", lazy="selectin")
    countries: Mapped[list["Country"]] = relationship(secondary="title_countries", lazy="selectin")
    seasons: Mapped[list["Season"]] = relationship(
        back_populates="title", cascade="all, delete-orphan", order_by="Season.number"
    )
    roles: Mapped[list["Role"]] = relationship(back_populates="title", cascade="all, delete-orphan")


class ExternalId(Base):
    """Все внешние ID: kinopoisk, shikimori, imdb, tmdb, mal, anilist,
    anilibria, kodik, alloha, collaps, videoseed... value — строка.

    Один и тот же kp/imdb/tmdb может быть у нескольких сезонов одного сериала,
    поэтому глобальная уникальность — только для «эксклюзивных» источников
    (shikimori, mal, anilibria): одна карточка = один такой ID.
    """
    __tablename__ = "external_ids"
    __table_args__ = (
        UniqueConstraint("title_id", "source", "value", name="uq_external_title_source_value"),
        Index(
            "uq_external_exclusive", "source", "value", unique=True,
            sqlite_where=text("source IN ('shikimori', 'mal', 'anilibria')"),
            postgresql_where=text("source IN ('shikimori', 'mal', 'anilibria')"),
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    value: Mapped[str] = mapped_column(String(128), index=True)

    title: Mapped[Title] = relationship(back_populates="external")


class Genre(Base):
    __tablename__ = "genres"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name_ru: Mapped[str] = mapped_column(String(64))
    name_orig: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16), default="title")  # title | manga


class TitleGenre(Base):
    __tablename__ = "title_genres"
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), primary_key=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"), primary_key=True)


class Country(Base):
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name_ru: Mapped[str] = mapped_column(String(64), unique=True)


class TitleCountry(Base):
    __tablename__ = "title_countries"
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), primary_key=True)
    country_id: Mapped[int] = mapped_column(ForeignKey("countries.id", ondelete="CASCADE"), primary_key=True)


class Franchise(Base):
    """Вселенная/франшиза для хронологии («Атака титанов»: сезоны + OVA + фильмы)."""
    __tablename__ = "franchises"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    name_ru: Mapped[str] = mapped_column(String(255))
    name_orig: Mapped[str | None] = mapped_column(String(255))
    shikimori_url: Mapped[str | None] = mapped_column(String(255))  # shikimori.one/animes/...
    description: Mapped[str | None] = mapped_column(Text)

    titles: Mapped[list[Title]] = relationship(
        back_populates=None, order_by="Title.timeline_position"
    )


class Season(Base):
    __tablename__ = "seasons"
    __table_args__ = (UniqueConstraint("title_id", "number", name="uq_season_title_number"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    year: Mapped[int | None] = mapped_column(Integer)
    tag: Mapped[str | None] = mapped_column(String(32))  # «Финальный» ...
    episode_count: Mapped[int] = mapped_column(Integer, default=0)

    title: Mapped[Title] = relationship(back_populates="seasons")
    episodes: Mapped[list["Episode"]] = relationship(
        back_populates="season", cascade="all, delete-orphan", order_by="Episode.number"
    )


class Episode(Base):
    __tablename__ = "episodes"
    __table_args__ = (UniqueConstraint("season_id", "number", name="uq_episode_season_number"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    name_ru: Mapped[str | None] = mapped_column(String(255))
    air_date: Mapped[date | None] = mapped_column(Date)

    season: Mapped[Season] = relationship(back_populates="episodes")


class Person(Base):
    """Персона: сэйю (kind=seiyuu) и актёры/люди (kind=people)."""
    __tablename__ = "persons"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(128), unique=True)
    name_ru: Mapped[str] = mapped_column(String(255))
    name_orig: Mapped[str | None] = mapped_column(String(255))
    search_blob: Mapped[str | None] = mapped_column(Text)  # как у Title — для поиска
    kind: Mapped[str] = mapped_column(String(16), default="people")  # seiyuu | people
    photo_url: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict] = mapped_column(Json, default=dict)

    roles: Mapped[list["Role"]] = relationship(back_populates="person", cascade="all, delete-orphan")


class Role(Base):
    """Роль персоны в тайтле. Для персонажей аниме: character_* поля + сэйю."""
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"))
    character_name: Mapped[str | None] = mapped_column(String(255))  # «Эрен Йегер» / «Пол Атрейдес»
    character_role: Mapped[str | None] = mapped_column(String(255))  # «Главный герой»
    character_photo: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)
    is_character: Mapped[bool] = mapped_column(Boolean, default=False)  # персонаж (с сейю) или актёр

    title: Mapped[Title] = relationship(back_populates="roles")
    person: Mapped[Person | None] = relationship(back_populates="person")


class SimilarTitle(Base):
    """«Похожее» — редактируемый список (потом можно считать по жанрам)."""
    __tablename__ = "similar_titles"

    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), primary_key=True)
    similar_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class ScheduleSlot(Base):
    """Расписание выхода серий: день недели (1=Пн..7=Вс), время, номер серии."""
    __tablename__ = "schedule_slots"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), index=True)
    weekday: Mapped[int] = mapped_column(Integer, index=True)  # 1..7
    time: Mapped[str | None] = mapped_column(String(5))        # «22:30» или NULL — время неизвестно
    episode: Mapped[int | None] = mapped_column(Integer)       # номер выходящей серии
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------- автозаполнение search_blob при вставке/изменении ----------
# считается в Python — не зависит от локали БД (см. build_search_blob)

from sqlalchemy import event  # noqa: E402

from app.services.normalize import build_search_blob  # noqa: E402


@event.listens_for(Title, "before_insert")
@event.listens_for(Title, "before_update")
def _title_search_blob(mapper, connection, target):  # noqa: ANN001
    target.search_blob = build_search_blob(
        target.name_ru, target.name_orig, alt=target.alt_names,
    )


@event.listens_for(Person, "before_insert")
@event.listens_for(Person, "before_update")
def _person_search_blob(mapper, connection, target):  # noqa: ANN001
    target.search_blob = build_search_blob(target.name_ru, target.name_orig)
