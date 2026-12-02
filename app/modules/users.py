"""Модуль users (ядро): профиль, настройки, уведомления."""
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbDep
from app.core.errors import ApiError
from app.models.users import Notification, User, UserSettings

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
    avatar_url: str | None = Field(default=None, max_length=2048)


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
        s.card_size = data.card_size if data.cardSize else data.cardSize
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
        "body": n.body, "url": n.url, "read": n.is_read,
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
    return {"items": [notif_public(n) for n in rows]}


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
