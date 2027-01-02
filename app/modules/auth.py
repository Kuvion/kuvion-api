"""Модуль auth (ядро): регистрация (ник → пароль, email не обязателен),
вход, JWT, Google OAuth."""
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

import httpx
import jwt
from fastapi import APIRouter
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_, select

from app.api.deps import DbDep
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.security import (
    decode_token, hash_password, make_access_token, make_refresh_token,
    verify_legacy_password, verify_password,
)
from app.models.users import RefreshToken, User

router = APIRouter(prefix="/auth", tags=["auth"])

HANDLE_RE = re.compile(r"^[a-z0-9_]{2,20}$")


class RegisterIn(BaseModel):
    # email не обязателен: письма не отправляем, адрес нужен только как
    # запасной способ входа. Без email аккаунт живёт на «ник + пароль».
    email: EmailStr | None = None
    password: str = Field(min_length=6, max_length=128)
    handle: str = Field(min_length=2, max_length=20)


class LoginIn(BaseModel):
    email: str  # email ИЛИ ник (старый сайт логинился по нику)
    password: str


@router.post("/login")
async def login(data: LoginIn, db: DbDep):
    login_value = data.email.strip()
    user = await db.scalar(
        select(User).where(or_(User.email == login_value.lower(), User.handle == login_value.lower()))
    )
    if not user:
        raise ApiError("bad_credentials", "Неверный логин или пароль", 401)
    ok = verify_password(data.password, user.password_hash)
    if not ok and user.password_hash is None and user.legacy_hash:
        # пароль из старой базы: проверили → сразу переписываем на bcrypt
        if verify_legacy_password(data.password, user.legacy_hash, user.legacy_salt):
            user.password_hash = hash_password(data.password)
            user.legacy_hash = None
            user.legacy_salt = None
            ok = True
    if not ok:
        raise ApiError("bad_credentials", "Неверный логин или пароль", 401)
    if user.is_banned:
        raise ApiError("banned", "Аккаунт заблокирован", 403)
    tokens = issue_tokens(db, user)
    await db.commit()
    return tokens


class RefreshIn(BaseModel):
    refresh_token: str


def user_public(u: User) -> dict:
    # SQLite отдаёт naive-datetime (считаем UTC), Postgres — aware
    plus_until = u.plus_until
    if plus_until and not plus_until.tzinfo:
        plus_until = plus_until.replace(tzinfo=timezone.utc)
    plus = bool(plus_until and plus_until > datetime.now(timezone.utc))
    return {
        "id": u.id, "handle": u.handle, "displayName": u.display_name,
        "avatar": u.avatar_url, "email": u.email, "role": u.role,
        "plus": plus, "plusUntil": u.plus_until.isoformat() if u.plus_until else None,
        "createdAt": u.created_at.isoformat() if u.created_at else None,
    }


def issue_tokens(db, user: User) -> dict:
    ver = user.token_version or 0
    access = make_access_token(user.id, ver)
    refresh = make_refresh_token(user.id, ver)
    payload = decode_token(refresh, expected_kind="refresh")
    db.add(RefreshToken(
        user_id=user.id, jti=payload["jti"],
        expires_at=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
    ))
    return {"accessToken": access, "refreshToken": refresh,
            "tokenType": "Bearer", "user": user_public(user)}


@router.post("/register")
async def register(data: RegisterIn, db: DbDep):
    from app.services.admin_state import registration_open

    allowed, why = await registration_open(db)
    if not allowed:
        raise ApiError("registration_closed", why, 403)
    handle = data.handle.lower()
    if not HANDLE_RE.match(handle):
        raise ApiError("bad_handle", "Ник: 2-20 символов, латиница, цифры и _", 422)
    email = (data.email or "").strip().lower() or None
    if email and await db.scalar(select(User).where(User.email == email)):
        raise ApiError("email_taken", "Этот email уже занят", 409)
    if await db.scalar(select(User).where(User.handle == handle)):
        raise ApiError("handle_taken", "Этот ник уже занят", 409)
    user = User(email=email, password_hash=hash_password(data.password),
                handle=handle, display_name=handle)
    db.add(user)
    await db.flush()
    tokens = issue_tokens(db, user)
    await db.commit()
    return tokens


@router.post("/refresh")
async def refresh(data: RefreshIn, db: DbDep):
    try:
        payload = decode_token(data.refresh_token, expected_kind="refresh")
    except jwt.PyJWTError:
        raise ApiError("bad_token", "Сессия истекла, войдите снова", 401)
    row = await db.scalar(select(RefreshToken).where(RefreshToken.jti == payload.get("jti")))
    if row is None or row.revoked:
        raise ApiError("bad_token", "Сессия отозвана, войдите снова", 401)
    user = await db.get(User, int(payload["sub"]))
    if user is None:
        raise ApiError("bad_token", "Пользователь не найден", 401)
    row.revoked = True  # ротация refresh-токена
    tokens = issue_tokens(db, user)
    await db.commit()
    return tokens


@router.post("/logout")
async def logout(data: RefreshIn, db: DbDep):
    try:
        payload = decode_token(data.refresh_token, expected_kind="refresh")
        row = await db.scalar(select(RefreshToken).where(RefreshToken.jti == payload.get("jti")))
        if row:
            row.revoked = True
            await db.commit()
    except jwt.PyJWTError:
        pass
    return {"ok": True}


# ---------- Google OAuth ----------

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"


@router.get("/google/start")
async def google_start(redirect_to: str = ""):
    cfg = get_settings()
    if not cfg.google_client_id:
        raise ApiError("disabled", "Вход через Google не настроен", 503)
    # state защищает от CSRF; redirect_to — куда вернуться после входа (фронт)
    state = urllib.parse.quote(redirect_to or "/", safe="")
    url = (
        f"{GOOGLE_AUTH_URL}?client_id={urllib.parse.quote(cfg.google_client_id, safe='')}"
        f"&redirect_uri={urllib.parse.quote(_callback_url(), safe='')}"
        "&response_type=code"
        f"&scope=openid%20email%20profile&state={state}"
    )
    return {"url": url}


def _callback_url() -> str:
    """Стабильный redirect_uri — всегда один и тот же, как на старой версии.

    Туннель trycloudflare меняет адрес при каждом запуске — такой URI в
    Google Console не зарегистрируешь. Поэтому колбэк живёт на GitHub
    Pages: https://kuvion.github.io/api/auth/google/callback — 404.html
    там перехватывает путь и пересылает код бэкенду (адрес — из
    api-url.json, как у самого сайта). Этот же URI нужно добавить в
    Google Cloud Console → Credentials → Authorized redirect URIs.
    Переопределяется GOOGLE_REDIRECT_URI в .env (необычные домены)."""
    return get_settings().google_redirect_uri.rstrip("/")


@router.get("/google/callback")
async def google_callback(code: str = "", state: str = "/", db: DbDep = None):
    cfg = get_settings()
    if not code:
        raise ApiError("no_code", "Google не передал код авторизации", 400)
    async with httpx.AsyncClient(timeout=15) as client:
        token_resp = await client.post(GOOGLE_TOKEN_URL, data={
            "code": code,
            "client_id": cfg.google_client_id,
            "client_secret": cfg.google_client_secret,
            "redirect_uri": _callback_url(),
            "grant_type": "authorization_code",
        })
        if token_resp.status_code != 200:
            raise ApiError("google_error", "Google отклонил код", 401)
        access = token_resp.json().get("access_token", "")
        info_resp = await client.get(
            GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access}"}
        )
        info = info_resp.json()
    sub = info.get("sub")
    if not sub:
        raise ApiError("google_error", "Профиль Google не получен", 401)
    user = await db.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        # новый аккаунт: ник из email Google, при коллизии — с суффиксом
        base = (info.get("email", "user").split("@")[0].lower() or "user")[:16]
        base = re.sub(r"[^a-z0-9_]", "", base) or "user"
        handle = base
        n = 0
        while await db.scalar(select(User).where(User.handle == handle)):
            n += 1
            handle = f"{base}{n}"[:20]
        user = User(
            google_sub=sub, email=info.get("email"),
            handle=handle, display_name=info.get("name") or handle,
            avatar_url=info.get("picture"),
        )
        db.add(user)
        await db.flush()
    if user.is_banned:
        raise ApiError("banned", "Аккаунт заблокирован", 403)
    tokens = issue_tokens(db, user)
    await db.commit()
    # Возврат на фронт с токенами (фронт сохранит их и обновит страницу)
    from fastapi.responses import RedirectResponse

    # state — путь на сайте; принимаем только относительные (защита от
    # open-redirect), всё прочее — главная. Starlette уже раскодировал
    # параметр один раз; если после этого он всё ещё закодирован (Google
    # местами кодирует state дважды) — раскодируем ещё раз.
    state = state or "/"
    if not state.startswith("/") and "%" in state:
        state = urllib.parse.unquote(state)
    if not state.startswith("/") or state.startswith("//") or "://" in state:
        state = "/"
    front = next((o for o in cfg.cors_list if o and o != "null"),
                 "https://kuvion.github.io")
    sep = "&" if "?" in state else "?"
    return RedirectResponse(
        f"{front}{state}{sep}accessToken={tokens['accessToken']}&refreshToken={tokens['refreshToken']}"
    )
