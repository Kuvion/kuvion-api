"""Модуль users (ядро): профиль, настройки, уведомления."""
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbDep
from app.core.errors import ApiError
from app.models.users import Notification, RefreshToken, User, UserSettings

router = APIRouter(tags=["users"])

HANDLE_RE_SRC = __import__("re").compile(r"^[a-z0-9_]{2,20}$")


def settings_public(s: UserSettings | None) -> dict:
    return {
        "appearance": (s.appearance if s else {}) or {},
        "cardSize": (s.card_size if s else "m"),
        "anim": (s.anim if s else {}) or {},
        "notify": (s.notify if s else {}) or {},
    }


@router.get("/users/me")
async def me(user: CurrentUser, db: DbDep):
    s = await db.get(UserSettings, user.id)
    from app.modules.auth import user_public

    return {**user_public(user), "settings": settings_public(s)}


class ProfileIn(BaseModel):
    handle: str | None = Field(default=None, min_length=2, max_length=20)
    display_name: str | None = Field(default=None, max_length=64)
    # data-URL тоже валиден: аватар загружается файлом и живёт в колонке Text
    avatar_url: str | None = Field(default=None, max_length=400_000)


@router.patch("/users/me")
async def update_me(data: ProfileIn, user: CurrentUser, db: DbDep):
    if data.handle is not None:
        handle = data.handle.lower()
        if not HANDLE_RE_SRC.match(handle):
            raise ApiError("bad_handle", "Ник: 2-20 символов, латиница, цифры и _", 422)
        taken = await db.scalar(select(User).where(User.handle == handle, User.id != user.id))
        if taken:
            raise ApiError("handle_taken", "Этот ник уже занят", 409)
        user.handle = handle
    if data.display_name is not None:
        user.display_name = data.display_name
    if data.avatar_url is not None:
        user.avatar_url = data.avatar_url
    await db.commit()
    from app.modules.auth import user_public

    return user_public(user)


class PasswordIn(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=128)


@router.put("/users/me/password")
async def change_password(data: PasswordIn, user: CurrentUser, db: DbDep):
    """Смена пароля: проверяем текущий (bcrypt или унаследованный хэш
    старого сайта), затем выписываем свежие токены — сессии на других
    устройствах завершаются (token_version поднимается)."""
    from app.core.security import hash_password, verify_legacy_password, verify_password

    ok = (user.password_hash and verify_password(data.current, user.password_hash)) or (
        user.legacy_hash and verify_legacy_password(data.current, user.legacy_hash, user.legacy_salt)
    )
    if not ok:
        raise ApiError("bad_password", "Текущий пароль неверен", 403)
    if not (any(c.isupper() for c in data.new) and any(c.islower() for c in data.new)
            and any(c.isdigit() for c in data.new)):
        raise ApiError("weak_password",
                       "Новый пароль: минимум 8 символов, заглавная и строчная буквы, цифра", 422)
    user.password_hash = hash_password(data.new)
    user.legacy_hash = None
    user.legacy_salt = None
    user.token_version = (user.token_version or 0) + 1
    for rt in await db.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id)):
        await db.delete(rt)
    from app.modules.auth import issue_tokens

    tokens = issue_tokens(db, user)
    await db.commit()
    return tokens


class LogoutAllIn(BaseModel):
    pass


@router.put("/users/me/logout-all")
async def logout_all(user: CurrentUser, db: DbDep):
    """«Выйти со всех устройств»: поднимаем версию сессий и стираем
    refresh-токены; текущему устройству сразу выписываем свежую пару."""
    user.token_version = (user.token_version or 0) + 1
    for rt in await db.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id)):
        await db.delete(rt)
    from app.modules.auth import issue_tokens

    tokens = issue_tokens(db, user)
    await db.commit()
    return tokens


class DeleteIn(BaseModel):
    password: str | None = None   # обязателен, если у аккаунта есть пароль


@router.delete("/users/me")
async def delete_me(data: DeleteIn, user: CurrentUser, db: DbDep):
    """Удаление аккаунта: безвозвратно, каскадом уносит список, историю,
    прогресс и уведомления. Если вход только через Google — пароль не нужен."""
    if user.password_hash or user.legacy_hash:
        from app.core.security import verify_legacy_password, verify_password

        ok = (user.password_hash and verify_password(data.password or "", user.password_hash)) or (
            user.legacy_hash and verify_legacy_password(
                data.password or "", user.legacy_hash, user.legacy_salt)
        )
        if not ok:
            raise ApiError("bad_password", "Введите пароль для подтверждения", 403)
    await db.delete(user)
    await db.commit()
    return {"ok": True}


class SettingsIn(BaseModel):
    appearance: dict | None = None
    cardSize: str | None = None
    anim: dict | None = None
    notify: dict | None = None


@router.put("/users/me/settings")
async def update_settings(data: SettingsIn, user: CurrentUser, db: DbDep):
    s = await db.get(UserSettings, user.id)
    if s is None:
        s = UserSettings(user_id=user.id)
        db.add(s)
    if data.appearance is not None:
        s.appearance = data.appearance
    if data.cardSize is not None:
        s.card_size = data.cardSize or "m"
    if data.anim is not None:
        s.anim = data.anim
    if data.notify is not None:
        s.notify = data.notify
    await db.commit()
    return settings_public(s)


# ---------- Уведомления ----------

def notif_public(n: Notification) -> dict:
    return {
        "id": n.id, "kind": n.kind, "title": n.title,
        "body": n.body, "url": n.url, "read": n.is_read, "isRead": n.is_read,
        "createdAt": n.created_at.isoformat() if n.created_at else None,
    }


@router.get("/users/me/notifications")
async def notifications(user: CurrentUser, db: DbDep, page: int = 1, limit: int = 30):
    rows = await db.scalars(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .offset((page - 1) * limit).limit(limit)
    )
    unread = await db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id, Notification.is_read.is_(False))
    )
    return {"items": [notif_public(n) for n in rows], "unread": unread or 0, "page": page}


@router.post("/users/me/notifications/read")
async def read_notifications(user: CurrentUser, db: DbDep, ids: list[int] | None = None):
    rows = await db.scalars(
        select(Notification).where(
            Notification.user_id == user.id,
            Notification.is_read.is_(False),
        )
    )
    now_read = 0
    for n in rows:
        if ids is None or n.id in ids:
            n.is_read = True
            now_read += 1
    await db.commit()
    return {"ok": True, "marked": now_read}
