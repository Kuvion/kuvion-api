"""Плееры: реестр источников, озвучки (переводы), ссылки на тайтлы, прогресс просмотра.

Реестр источников повторяет SRC_ALL фронта:
  alloha   — native (наш плеер), fallback на их iframe, приоритет 1
  kodik    — native (поток позже), пока iframe, приоритет 2
  anilibria— native, прямой HLS
  veoveo / turbo / collaps / gencit / videoseed — внешние iframe (caps: сезоны/серии/озвучка)
"""
from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.core.db import Base, BigIntPK


class PlayerSource(Base):
    __tablename__ = "player_sources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # alloha, kodik, ...
    name: Mapped[str] = mapped_column(String(64))
    native: Mapped[bool] = mapped_column(Boolean, default=False)   # играем в нашем плеере
    kind: Mapped[str] = mapped_column(String(16), default="iframe")  # iframe | hls | api
    has_fallback: Mapped[bool] = mapped_column(Boolean, default=False)  # iframe-фолбэк (Alloha/Kodik)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    hue: Mapped[str | None] = mapped_column(String(16))
    caps: Mapped[dict] = mapped_column(JSON, default=dict)  # {"seasons":bool,"eps":bool,"voice":bool}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Translation(Base):
    """Озвучка/перевод внутри источника (AniLibria, JAM CLUB, SHIZA Project, субтитры...)."""
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("source_id", "ext_id", name="uq_translation_source_ext"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("player_sources.id", ondelete="CASCADE"), index=True)
    ext_id: Mapped[str] = mapped_column(String(64))  # ID перевода у источника
    title: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16), default="voice")  # voice | subs


class TitlePlayer(Base):
    """Доступность тайтла в источнике: ссылка на сезон/серию/озвучку.

    kind=iframe: url — адрес для <iframe src=...>
    kind=hls:    url — .m3u8 (наш плеер, напр. Anilibria)
    kind=api:    url пуст, поток собирает провайдер (Alloha/Kodik — позже)
    """
    __tablename__ = "title_players"
    __table_args__ = (
        UniqueConstraint(
            "title_id", "source_id", "season", "episode", "translation_id",
            name="uq_title_player_slot",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("player_sources.id", ondelete="CASCADE"), index=True)
    season: Mapped[int | None] = mapped_column(Integer)      # NULL для фильмов
    episode: Mapped[int | None] = mapped_column(Integer)     # NULL = вся ссылка целиком
    translation_id: Mapped[int | None] = mapped_column(ForeignKey("translations.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16), default="iframe")
    url: Mapped[str | None] = mapped_column(Text)
    quality: Mapped[str | None] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    translation: Mapped[Translation | None] = relationship()


class WatchProgress(Base):
    """«Вы остановились»: источник+сезон+серия+позиция (пользователь ↔ тайтл).

    time/duration — позиция и длительность в СЕКУНДАХ: их сообщает сам
    плеер (наш <video> или postMessage-события alloha). По ним страница
    тайтла возобновляет просмотр с места остановки (currentTime/seek),
    а карта «Продолжить просмотр» рисует полосу. position_pct остаётся
    драйвером полосы, time/duration — источник точного возобновления."""
    __tablename__ = "watch_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("titles.id", ondelete="CASCADE"), primary_key=True)
    source_id: Mapped[str | None] = mapped_column(String(32))
    season: Mapped[int | None] = mapped_column(Integer)
    episode: Mapped[int | None] = mapped_column(Integer)
    voice: Mapped[str | None] = mapped_column(String(128))   # выбранная озвучка (имя)
    position_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    time: Mapped[float | None] = mapped_column(Float)   # сек — где остановились
    duration: Mapped[float | None] = mapped_column(Float)  # сек — длительность серии/фильма
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
