"""Общие зависимости: сессия БД, текущий пользователь (обязательный/опциональный)."""
from typing import Annotated

import jwt
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import session_dep
from app.core.errors import ApiError
from app.core.security import decode_token
from app.models.users import User

DbDep = Annotated[AsyncSession, Depends(session_dep)]


async def get_user_from_token(db: AsyncSession, request: Request) -> User | None:
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if not token:
        return None
    try:
        payload = decode_token(token, expected_kind="access")
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise ApiError("unauthorized", "Требуется вход", 401)
    user = await db.get(User, user_id)
    if user is None or user.is_banned:
        raise ApiError("unauthorized", "Требуется вход", 401)
    # «выйти со всех устройств»: токены старой версии сессий не действуют
    if int(payload.get("ver", 0) or 0) < (user.token_version or 0):
        raise ApiError("unauthorized", "Сессия завершена — войдите снова", 401)
    return user


async def current_user(db: DbDep, request: Request) -> User:
    user = await get_user_from_token(db, request)
    if user is None:
        raise ApiError("unauthorized", "Требуется вход", 401)
    return user


async def optional_user(db: DbDep, request: Request) -> User | None:
    return await get_user_from_token(db, request)


CurrentUser = Annotated[User, Depends(current_user)]
OptionalUser = Annotated[User | None, Depends(optional_user)]


async def admin_user(user: CurrentUser) -> User:
    if user.role != "admin":
        raise ApiError("forbidden", "Недостаточно прав", 403)
    return user


AdminUser = Annotated[User, Depends(admin_user)]
