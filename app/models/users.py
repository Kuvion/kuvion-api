"""Модели пользователей, настроек, уведомлений (модуль users)."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.core.db import Base, BigIntPK


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    # Хэш/соль из старой базы (algorithm старого сайта): проверяется при входе,
    # после успешной проверки заменяется на bcrypt. См. app.core.security.verify_legacy_password.
    legacy_hash: Mapped[str | None] = mapped_column(String(255))
    legacy_salt: Mapped[str | None] = mapped_column(String(128))
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    handle: Mapped[str] = mapped_column(String(32), unique=True, index=True)  # ник: ^[a-z0-9_]{2,20}$
    display_name: Mapped[str | None] = mapped_column(String(64))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16), default="user")  # user | moderator | admin
    # «выйти со всех устройств»: токены с ver < token_version отклоняются
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    plus_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    # Причина/срок бана — для админ-панели (панель Kuvion/admin, /api/admin/*)
    ban_reason: Mapped[str | None] = mapped_column(String(255))
    banned_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    settings: Mapped["UserSettings | None"] = relationship(back_populates="user", uselist=False)


class UserSettings(Base):
    """Настройки фронта (appearance, cardsize, anim, notify) — хранятся как JSON."""
    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    appearance: Mapped[dict] = mapped_column(JSON, default=dict)  # JSON: тема и пр.
    card_size: Mapped[str] = mapped_column(String(16), default="m")
    anim: Mapped[dict] = mapped_column(JSON, default=dict)
    notify: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[User] = relationship(back_populates="settings")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32), default="info")  # info | episode | system | reply ...
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(500))  # куда ведёт клик
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RefreshToken(Base):
    """Выданные refresh-токены (для отзыва при logout)."""
    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    jti: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# счётчик уведомлений/лайков и т.п. можно расширять здесь
