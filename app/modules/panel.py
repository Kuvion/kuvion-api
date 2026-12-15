"""Боевой слой API админ-панели Kuvion (репозиторий Kuvion/admin).

Панель — статический сайт на ПК владельца (клон https://github.com/Kuvion/admin,
файл index.html → «Режим подключения» → «Боевой — реальный API»). Этот модуль
реализует её контракт /api/admin/* поверх живой БД kuvion-api: пользователи,
каталог, манга, персоны, подборки, комментарии, жалобы, рассылки, Kuvion+,
расписание, ключи API, сборщик каталога, доступ, настройки, журнал, бэкапы.

Доступ (как у /api/v1/admin/*, но в формате панели):
  • ключ панели: пароль = ADMIN_KEY (keys.json «admin_key» / .env / старый
    api_keys.json «admin → password») — роль owner;
  • сайт-аккаунт: логин+пароль, роль admin → owner, moderator → moderator.
Токен панель шлёт как Authorization: Bearer (после входа или полем «токен»).

Состояние панели (настройки, инвайт/промо-коды, журнал, статус сборщика)
хранится в cache_entries под ключами admin:* (см. services/admin_state.py).
"""
import asyncio
import hmac
import json
import secrets
import string
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import DbDep, get_user_from_token
from app.core.config import ROOT, get_settings
from app.core.errors import ApiError
from app.core.security import hash_password, make_access_token, verify_password
from app.models.catalog import (
    Country, ExternalId, Genre, Person, Role, ScheduleSlot, Title, TitleCountry,
    TitleGenre,
)
from app.models.manga import MangaTitle
from app.models.social import (
    Collection, CollectionItem, Comment, CommentReport, ListStatus,
)
from app.models.users import Notification, RefreshToken, User
from app.services.admin_state import (
    get_admin_state, get_site_settings, set_admin_state,
)
from app.services.cache import cache_set
from app.services.normalize import build_search_blob, normalize_title

router = APIRouter(prefix="/api/admin", tags=["admin-panel"])

SITE_URL = "https://kuvion.github.io"
KIND_TO_TYPE = {"film": "movie", "serial": "series", "anime": "anime", "cartoon": "cartoon"}
TYPE_TO_KIND = {v: k for k, v in KIND_TO_TYPE.items()}


# ---------- мелкие утилиты ----------

def _aware(dt: datetime) -> datetime:
    """SQLite отдаёт naive-datetime — считаем его UTC (Postgres отдаёт aware)."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime | None) -> int:
    """ISO-дата → unix-секунды (None → сейчас)."""
    if dt is None:
        return int(_now().timestamp())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _date_iso(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d") if dt else ""


def _rand(length: int = 8) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _mask(value: str) -> str:
    value = str(value or "")
    if len(value) <= 8:
        return "••••" + value[-2:]
    return value[:4] + "-••••-" + value[-4:]


def _plus_active(u: User) -> bool:
    return bool(u.plus_until and _aware(u.plus_until) > _now())


def _role_out(u: User) -> str:
    return {"admin": "owner", "moderator": "moderator"}.get(u.role, "user")


async def _audit(db: AsyncSession, admin: str, action: str, obj: str, detail: str = "") -> None:
    data = await get_admin_state(db, "admin:audit", {"items": []}) or {"items": []}
    items = data.get("items") or []
    items.insert(0, {"ts": int(_now().timestamp()), "admin": admin or "—",
                     "action": action, "obj": obj, "detail": detail or ""})
    await set_admin_state(db, "admin:audit", {"items": items[:500]})


# ---------- доступ ----------

def _digest_eq(a: str, b: str) -> bool:
    """Сравнение секретов: только ASCII-байты (кириллицу compare_digest не ест)."""
    return hmac.compare_digest(
        a.encode("utf-8", "ignore"), b.encode("utf-8", "ignore"))


async def require_panel(request: Request, db: DbDep) -> dict:
    """Bearer-токен панели: ключ ADMIN_KEY ИЛИ сайт-аккаунт admin/moderator."""
    cfg = get_settings()
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if cfg.admin_key:
        key_hdr = (request.headers.get("x-admin-key") or "").strip()
        if (token and _digest_eq(token, cfg.admin_key)) or \
                (key_hdr and _digest_eq(key_hdr, cfg.admin_key)):
            return {"role": "owner", "admin": "владелец", "via": "key"}
    if token:
        try:
            user = await get_user_from_token(db, request)
        except ApiError:
            user = None
        if user is not None:
            if user.role == "admin":
                return {"role": "owner", "admin": user.handle, "via": "account"}
            if user.role == "moderator":
                return {"role": "moderator", "admin": user.handle, "via": "account"}
            raise ApiError("forbidden", "Нужны права администратора", 403)
    raise ApiError("unauthorized", "Нужен ключ панели или вход администратора", 401)


PanelDep = Annotated[dict, Depends(require_panel)]


async def require_owner(admin: PanelDep) -> dict:
    if admin["role"] != "owner":
        raise ApiError("forbidden", "Действие доступно только владельцу", 403)
    return admin


OwnerDep = Annotated[dict, Depends(require_owner)]


# ---------- вход ----------

class PanelLoginIn(BaseModel):
    login: str = ""
    password: str = ""


@router.post("/login")
async def panel_login(data: PanelLoginIn, db: DbDep):
    cfg = get_settings()
    login = (data.login or "").strip().lower()
    password = data.password or ""
    # 1) пароль = ключ панели → владелец (логин любой, например «admin»)
    if cfg.admin_key and password and _digest_eq(password, cfg.admin_key):
        await _audit(db, "владелец", "Вход в админку", login or "по ключу панели", "ключ")
        return {"token": cfg.admin_key, "admin": "владелец",
                "role": "owner", "name": "Владелец"}
    # 2) сайт-аккаунт администратора (логин = email или ник)
    user = await db.scalar(select(User).where(or_(
        User.handle == login, User.email == login)))
    if user is None or not verify_password(password, user.password_hash):
        raise ApiError("bad_credentials", "неверный логин или пароль", 401)
    if user.is_banned:
        raise ApiError("banned", "Аккаунт заблокирован", 403)
    if user.role not in ("admin", "moderator"):
        raise ApiError("forbidden", "Нужны права администратора", 403)
    await _audit(db, user.handle, "Вход в админку", user.handle,
                 "владелец" if user.role == "admin" else "модератор")
    return {"token": make_access_token(user.id), "admin": user.handle,
            "role": "owner" if user.role == "admin" else "moderator",
            "name": user.display_name or user.handle}


@router.post("/logout")
async def panel_logout(_admin: PanelDep):
    return {"ok": True}


# ---------- сводка (Обзор) ----------

@router.get("/overview")
async def panel_overview(db: DbDep, admin: PanelDep):
    now = _now()

    async def count(model, *conds) -> int:
        return int(await db.scalar(
            select(func.count()).select_from(model).where(*conds)) or 0)

    users_n = await count(User)
    new_week = await count(User, User.created_at >= now - timedelta(days=7))
    banned_n = await count(User, User.is_banned.is_(True))
    online = int(await db.scalar(
        select(func.count(func.distinct(RefreshToken.user_id))).where(
            RefreshToken.created_at >= now - timedelta(hours=1),
            RefreshToken.revoked.is_(False))) or 0)
    titles_n = await count(Title)
    manga_n = await count(MangaTitle)
    people_n = await count(Person)
    colls_n = await count(Collection)
    comments_n = await count(Comment, Comment.is_deleted.is_not(True))

    plus_users = (await db.scalars(
        select(User).where(User.plus_until > now).order_by(User.plus_until))).all()
    expiring = sum(1 for u in plus_users
                   if (_aware(u.plus_until) - now).days <= 5)

    # жалобы: открытые = все записи comment_reports по видимым комментариям
    reports_rows = (await db.execute(
        select(CommentReport.id, Comment.is_deleted)
        .join(Comment, Comment.id == CommentReport.comment_id))).all()
    open_reports = sum(1 for _cid, deleted in reports_rows if not deleted)
    rep_comments = len({cid for cid, deleted in reports_rows if not deleted})

    # график регистраций: 14 дней
    reg_rows = (await db.execute(
        select(func.date(User.created_at), func.count())
        .where(User.created_at >= now - timedelta(days=14))
        .group_by(func.date(User.created_at)))).all()
    by_day = {str(d): int(n) for d, n in reg_rows}
    reg_series = []
    for i in range(13, -1, -1):
        reg_series.append(by_day.get((now - timedelta(days=i)).strftime("%Y-%m-%d"), 0))

    promo = await get_admin_state(db, "admin:plus_codes", {"items": []}) or {"items": []}
    settings = await get_site_settings(db)
    audit = (await get_admin_state(db, "admin:audit", {"items": []}) or {"items": []}).get("items") or []
    builder = await _builder_read(db)

    attention = []
    if open_reports:
        attention.append({"icon": "alert", "tone": "bad",
                          "t": f"Открытых жалоб: {open_reports}",
                          "s": "Раздел «Жалобы»", "tab": "reports"})
    if rep_comments:
        attention.append({"icon": "message", "tone": "warn",
                          "t": f"Комментариев с жалобами: {rep_comments}",
                          "s": "Модерация — раздел «Комментарии»", "tab": "comments"})
    if expiring:
        attention.append({"icon": "card", "tone": "plus",
                          "t": f"Подписок истекает в ближайшие 5 дней: {expiring}",
                          "s": "Kuvion+ — раздел «Подписки»", "tab": "plus"})
    if builder.get("state") == "quota":
        attention.append({"icon": "ban", "tone": "bad", "t": "Сборщик: лимит API исчерпан",
                          "s": "Продолжи вручную (сброс дня) или жди 00:00 МСК",
                          "tab": "builder"})

    return {
        "users": users_n, "online": online, "newWeek": new_week,
        "titles": titles_n, "manga": manga_n, "people": people_n,
        "colls": colls_n, "comments": comments_n,
        "openReports": open_reports, "repComments": rep_comments, "banned": banned_n,
        "plus": {
            "active": len(plus_users), "revenue": 0,
            "newWeekPlus": new_week,
            "promo": sum(1 for c in (promo.get("items") or []) if c.get("status") == "active"),
            "expiring": expiring,
        },
        "regSeries": reg_series,
        "maintenance": settings.get("maintenance") or {"on": False, "msg": ""},
        "builder": {k: builder.get(k, 0 if k in ("pages_done", "items_added",
                                                "queue_total", "queue_left") else "")
                    for k in ("state", "phase_text", "current", "pages_done",
                              "items_added", "queue_total", "queue_left", "auto_resume")},
        "usage": _keys_usage_bars(),
        "attention": attention,
        "feed": audit[:10],
    }


# ---------- пользователи ----------

def _user_brief(u: User, stats: dict | None = None, last_seen: int | None = None) -> dict:
    stats = stats or {}
    plus = None
    if _plus_active(u):
        plus = {"plan": "manual", "until": _date_iso(u.plus_until),
                "auto": False, "canceled": False}
    return {
        "id": str(u.id), "nick": u.handle, "email": u.email or "",
        "name": u.display_name or "", "role": _role_out(u),
        "status": "banned" if u.is_banned else "active",
        "banReason": u.ban_reason or "", "bannedUntil": _date_iso(u.banned_until) or 0,
        "reg": _ts(u.created_at), "lastSeen": last_seen or _ts(u.created_at),
        "plus": plus, "friends": 0,
        "stats": {
            "fav": stats.get("fav", 0), "watching": stats.get("watching", 0),
            "planned": stats.get("planned", 0), "watched": stats.get("watched", 0),
            "colls": stats.get("colls", 0), "comments": stats.get("comments", 0),
        },
    }


async def _users_page_stats(db: AsyncSession, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    out = {i: {"fav": 0, "watching": 0, "planned": 0, "watched": 0,
               "colls": 0, "comments": 0} for i in ids}

    def _fill(rows, key, status=None):
        for uid, n in rows:
            if status:
                out[uid][status] = int(n)

    ls = (await db.execute(
        select(ListStatus.user_id, ListStatus.status, func.count())
        .where(ListStatus.user_id.in_(ids)).group_by(ListStatus.user_id, ListStatus.status))).all()
    for uid, status, n in ls:
        if status in out.get(uid, {}):
            out[uid][status] = int(n)
    fav = (await db.execute(
        select(ListStatus.user_id, func.count()).where(
            ListStatus.user_id.in_(ids), ListStatus.favorite.is_(True))
        .group_by(ListStatus.user_id))).all()
    for uid, n in fav:
        out[uid]["fav"] = int(n)
    colls = (await db.execute(
        select(Collection.user_id, func.count()).where(Collection.user_id.in_(ids))
        .group_by(Collection.user_id))).all()
    for uid, n in colls:
        out[uid]["colls"] = int(n)
    comments = (await db.execute(
        select(Comment.user_id, func.count()).where(
            Comment.user_id.in_(ids), Comment.is_deleted.is_not(True))
        .group_by(Comment.user_id))).all()
    for uid, n in comments:
        out[uid]["comments"] = int(n)
    return out


async def _users_last_seen(db: AsyncSession, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = (await db.execute(
        select(RefreshToken.user_id, func.max(RefreshToken.created_at))
        .where(RefreshToken.user_id.in_(ids), RefreshToken.revoked.is_(False))
        .group_by(RefreshToken.user_id))).all()
    return {uid: _ts(last) for uid, last in rows}


@router.get("/users")
async def panel_users(
    db: DbDep, _admin: PanelDep,
    query: str = "", role: str = "", status: str = "",
    plus: str = "", page: int = 1, page_size: int = 20,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    q = query.strip().lower()
    if q:
        conds.append(or_(User.handle.ilike(f"%{q}%"), User.email.ilike(f"%{q}%"),
                         User.display_name.ilike(f"%{q}%")))
    if role == "owner":
        conds.append(User.role == "admin")
    elif role == "moderator":
        conds.append(User.role == "moderator")
    elif role == "user":
        conds.append(User.role.notin_(("admin", "moderator")))
    if status == "banned":
        conds.append(User.is_banned.is_(True))
    elif status:
        conds.append(User.is_banned.is_(False))
    if plus == "1":
        conds.append(User.plus_until > _now())
    base = select(User).where(*conds)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(
        base.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    ids = [u.id for u in rows]
    stats = await _users_page_stats(db, ids)
    seen = await _users_last_seen(db, ids)
    return {
        "items": [_user_brief(u, stats.get(u.id), seen.get(u.id)) for u in rows],
        "total": total, "page": page, "pages": max(1, -(-total // page_size)),
    }


async def _panel_user(db: AsyncSession, user_id: str | int) -> User:
    try:
        uid = int(str(user_id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "пользователь не найден", 404)
    u = await db.get(User, uid)
    if u is None:
        raise ApiError("not_found", "пользователь не найден", 404)
    return u


@router.get("/users/{user_id}")
async def panel_user_get(user_id: str, db: DbDep, _admin: PanelDep):
    u = await _panel_user(db, user_id)
    stats = (await _users_page_stats(db, [u.id])).get(u.id, {})
    seen = (await _users_last_seen(db, [u.id])).get(u.id)
    sessions = (await db.scalars(
        select(RefreshToken).where(RefreshToken.user_id == u.id,
                                   RefreshToken.revoked.is_(False))
        .order_by(RefreshToken.created_at.desc()).limit(10))).all()
    return {
        "user": _user_brief(u, stats, seen),
        "sessions": [{"id": f"{s.id}", "ip": "—", "ua": "kuvion-api",
                      "last": _ts(s.created_at)} for s in sessions],
    }


class BanIn(BaseModel):
    reason: str = ""
    days: int | str = 0


@router.post("/users/{user_id}/ban")
async def panel_user_ban(user_id: str, data: BanIn, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    if u.role == "admin":
        raise ApiError("forbidden", "владельца забанить нельзя", 403)
    u.is_banned = True
    u.ban_reason = (data.reason or "").strip() or "нарушение правил"
    try:
        days = int(data.days or 0)
    except (TypeError, ValueError):
        days = 0
    u.banned_until = _now() + timedelta(days=days) if days else None
    await db.commit()
    await _audit(db, admin["admin"], "Бан пользователя", f"{u.id} {u.handle}", u.ban_reason)
    return {"ok": True}


@router.post("/users/{user_id}/unban")
async def panel_user_unban(user_id: str, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    u.is_banned = False
    u.ban_reason = None
    u.banned_until = None
    await db.commit()
    await _audit(db, admin["admin"], "Разбан пользователя", f"{u.id} {u.handle}", "")
    return {"ok": True}


class RoleIn(BaseModel):
    role: str


@router.post("/users/{user_id}/role")
async def panel_user_role(user_id: str, data: RoleIn, db: DbDep, admin: OwnerDep):
    if data.role not in ("user", "moderator", "owner"):
        raise ApiError("validation", "неизвестная роль", 422)
    u = await _panel_user(db, user_id)
    new_role = {"owner": "admin"}.get(data.role, data.role)
    if u.role == "admin" and new_role != "admin":
        owners = int(await db.scalar(
            select(func.count()).select_from(User).where(User.role == "admin")) or 0)
        if owners <= 1:
            raise ApiError("forbidden", "нельзя разжаловать последнего владельца", 403)
    u.role = new_role
    await db.commit()
    await _audit(db, admin["admin"], "Смена роли", f"{u.id} {u.handle}",
                 f"{u.role} → {new_role}")
    return {"ok": True}


@router.post("/users/{user_id}/logout-all")
async def panel_user_logout_all(user_id: str, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    killed = int(await db.scalar(select(func.count()).select_from(RefreshToken)
                                 .where(RefreshToken.user_id == u.id,
                                        RefreshToken.revoked.is_(False))) or 0)
    await db.execute(update(RefreshToken).where(
        RefreshToken.user_id == u.id).values(revoked=True))
    await db.commit()
    await _audit(db, admin["admin"], "Сессии завершены", f"{u.id} {u.handle}", f"{killed} шт.")
    return {"killed": killed}


@router.post("/users/{user_id}/reset-password")
async def panel_user_reset_password(user_id: str, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    pwd = "Kv-" + _rand(8)
    u.password_hash = hash_password(pwd)
    await db.commit()
    await _audit(db, admin["admin"], "Сброс пароля", f"{u.id} {u.handle}", "временный пароль выдан")
    return {"temp_password": pwd}


class PlusIn(BaseModel):
    plan: str = "month"
    months: int | str = 0


def _plus_months(plan: str) -> int:
    return {"year": 12, "q": 3}.get(plan, 1)


@router.post("/users/{user_id}/plus")
async def panel_user_plus(user_id: str, data: PlusIn, db: DbDep, admin: OwnerDep):
    u = await _panel_user(db, user_id)
    try:
        months = int(data.months or 0) or _plus_months(data.plan or "month")
    except (TypeError, ValueError):
        months = _plus_months(data.plan or "month")
    base = u.plus_until if (_plus_active(u)) else _now()
    u.plus_until = base + timedelta(days=31 * months)
    await _save_plus_meta(db, str(u.id), plan=data.plan or "month", auto=False, canceled=False)
    await db.commit()
    await _audit(db, admin["admin"], "Выдан Kuvion+", f"{u.id} {u.handle}",
                 f"{data.plan} до {_date_iso(u.plus_until)}")
    return {"ok": True, "until": _date_iso(u.plus_until)}


@router.post("/users/{user_id}/plus/off")
async def panel_user_plus_off(user_id: str, db: DbDep, admin: OwnerDep):
    u = await _panel_user(db, user_id)
    u.plus_until = None
    await _save_plus_meta(db, str(u.id), canceled=True)
    await db.commit()
    await _audit(db, admin["admin"], "Отключён Kuvion+", f"{u.id} {u.handle}", "")
    return {"ok": True}


@router.post("/users/{user_id}/clear-history")
async def panel_user_clear_history(user_id: str, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    await db.execute(delete(ListStatus).where(
        ListStatus.user_id == u.id, ListStatus.status == "watched"))
    await db.commit()
    await _audit(db, admin["admin"], "История очищена", f"{u.id} {u.handle}", "")
    return {"ok": True}


@router.get("/users/{user_id}/export")
async def panel_user_export(user_id: str, db: DbDep, admin: PanelDep):
    u = await _panel_user(db, user_id)
    stats = (await _users_page_stats(db, [u.id])).get(u.id, {})
    comment_ids = (await db.scalars(
        select(Comment.id).where(Comment.user_id == u.id))).all()
    await _audit(db, admin["admin"], "Экспорт данных пользователя", f"{u.id} {u.handle}", "GDPR-выгрузка")
    return {"user": _user_brief(u, stats, (await _users_last_seen(db, [u.id])).get(u.id)),
            "comments": [str(i) for i in comment_ids]}


@router.delete("/users/{user_id}")
async def panel_user_delete(user_id: str, db: DbDep, admin: OwnerDep):
    u = await _panel_user(db, user_id)
    if admin.get("via") == "account" and u.handle == admin["admin"]:
        raise ApiError("forbidden", "нельзя удалить собственный аккаунт", 403)
    if u.role == "admin":
        owners = int(await db.scalar(
            select(func.count()).select_from(User).where(User.role == "admin")) or 0)
        if owners <= 1:
            raise ApiError("forbidden", "нельзя удалить последнего владельца", 403)
    await db.delete(u)
    await db.commit()
    await _audit(db, admin["admin"], "Удалён аккаунт", f"{u.id} {u.handle}", "данные удалены")
    return {"ok": True}


# ---------- каталог ----------

def _title_ext(t: Title) -> dict[str, str]:
    out = {}
    for e in t.external or []:
        if e.value:
            out[e.source] = e.value.strip()
    return out


def _title_item(t: Title, genres: list[str] | None = None,
                cast: list[str] | None = None) -> dict:
    ext = _title_ext(t)
    if genres is None:
        genres = [g.name_ru for g in t.genres] if t.genres else []
    return {
        "id": str(t.id), "title": t.name_ru, "orig": t.name_orig or "",
        "year": t.year or 0, "type": KIND_TO_TYPE.get(t.kind, "movie"),
        "genres": genres, "rating": t.rating or 0,
        "poster": t.poster_url or "",
        "kpId": ext.get("kinopoisk", ""), "imdbId": ext.get("imdb", ""),
        "tmdbId": ext.get("tmdb", ""), "kodikId": ext.get("kodik", ""),
        "desc": t.description or "-", "added": _date_iso(t.created_at),
        "views": t.popularity or 0,
        # состав «В ролях» — только для /catalog/item (списку он не нужен,
        # выгрузка ролей сразу для 10 000 карточек — лишний JOIN)
        "castIds": cast or [],
    }


@router.get("/catalog/list")
async def panel_catalog_list(
    db: DbDep, _admin: PanelDep,
    query: str = "", type: str = "", year_from: str = "", year_to: str = "",
    no_poster: str = "", no_desc: str = "", no_kp: str = "",
    page: int = 1, page_size: int = 50,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    q = query.strip()
    if q:
        raw = f"%{q}%"
        nq = f"%{normalize_title(q)}%"
        conds.append(or_(Title.search_blob.like(nq), Title.name_ru.ilike(raw),
                         Title.name_orig.ilike(raw), Title.slug.ilike(raw)))
    kind = TYPE_TO_KIND.get(type)
    if kind:
        conds.append(Title.kind == kind)
    if year_from.isdigit():
        conds.append(Title.year >= int(year_from))
    if year_to.isdigit():
        conds.append(Title.year <= int(year_to))

    def _keep(t: Title) -> bool:
        if no_poster and t.poster_url:
            return False
        if no_desc and (t.description or "").strip():
            return False
        if no_kp and _title_ext(t).get("kinopoisk"):
            return False
        return True

    # фильтры «без постера/описания/kp» считаем в Python (условия по JSON/связям)
    special = bool(no_poster or no_desc or no_kp)
    base = select(Title).options(
        selectinload(Title.genres), selectinload(Title.external)).where(*conds)
    if special:
        all_rows = (await db.scalars(base.order_by(Title.id.desc()))).all()
        kept = [t for t in all_rows if _keep(t)]
        total = len(kept)
        rows = kept[(page - 1) * page_size: page * page_size]
    else:
        total = int(await db.scalar(
            select(func.count()).select_from(base.subquery())) or 0)
        rows = (await db.scalars(
            base.order_by(Title.id.desc())
            .offset((page - 1) * page_size).limit(page_size))).all()
    return {
        "items": [_title_item(t) for t in rows],
        "total": total, "page": page,
        "pages": max(1, -(-total // page_size)),
    }


@router.get("/catalog/item")
async def panel_catalog_item(id: str, db: DbDep, _admin: PanelDep):
    """Один тайтл по id / kp-id / slug.

    Редактор панели раньше качал весь каталог (page_size=10000) и искал
    карточку на клиенте: при каталоге больше 10 000 тайтлов часть карточек
    в первую страницу не попадала («тайтл не найден»), а сама выгрузка по
    туннелю открывала редактор десятки секунд. Теперь — один точечный
    запрос; id/поля совпадают с элементом /catalog/list + castIds."""
    t = await _title_by_any(db, id)
    roles = (await db.scalars(
        select(Role).where(Role.title_id == t.id, Role.is_character.is_(False))
        .order_by(Role.position))).all()
    return _title_item(t, cast=[str(r.person_id) for r in roles
                                if r.person_id])


async def _title_by_any(db: AsyncSession, ref: str) -> Title:
    """Тайтл по id, kp-id или slug — панель шлёт id как строку."""
    ref = str(ref).strip()
    t = None
    if ref.isdigit():
        t = await db.scalar(select(Title).where(Title.id == int(ref)).options(
            selectinload(Title.genres), selectinload(Title.external)))
    if t is None:
        t = await db.scalar(select(Title).where(
            or_(Title.slug == ref, Title.slug == f"kp:{ref}")).options(
            selectinload(Title.genres), selectinload(Title.external)))
    if t is None:
        ext = await db.scalar(select(ExternalId).where(
            ExternalId.source == "kinopoisk", ExternalId.value == ref))
        if ext is not None:
            t = await db.get(Title, ext.title_id)
    if t is None:
        raise ApiError("not_found", "тайтл не найден", 404)
    return t


class CatalogCreateIn(BaseModel):
    title: str
    year: int | None = None
    type: str = "movie"
    kpId: str | None = None
    imdbId: str | None = None
    tmdbId: str | None = None
    kodikId: str | None = None
    desc: str | None = None
    poster: str | None = None


@router.post("/catalog/create")
async def panel_catalog_create(data: CatalogCreateIn, db: DbDep, admin: PanelDep):
    if not (data.title or "").strip():
        raise ApiError("validation", "укажи название", 422)
    kp = (data.kpId or "").strip()
    slug = f"kp:{kp}" if kp else None
    if slug is None:
        slug = f"title:{normalize_title(data.title)[:60]}:{data.year or ''}"
        n = 1
        while await db.scalar(select(Title).where(Title.slug == slug)):
            n += 1
            slug = f"title:{normalize_title(data.title)[:60]}:{data.year or ''}:{n}"
    t = Title(
        slug=slug, kind=TYPE_TO_KIND.get(data.type, "film"),
        name_ru=data.title.strip(), year=data.year,
        description=(data.desc or "").strip() or None,
        poster_url=(data.poster or "").strip() or None,
        search_blob=build_search_blob(data.title), genres=[],
        external=[ExternalId(source=s, value=v) for s, v in (
            ("kinopoisk", kp), ("imdb", (data.imdbId or "").strip()),
            ("tmdb", (data.tmdbId or "").strip()),
            ("kodik", (data.kodikId or "").strip())) if v],
    )
    db.add(t)
    await db.commit()
    await _audit(db, admin["admin"], "Создан тайтл", str(t.id),
                 f"{t.name_ru} · {t.kind} · {t.year or '—'}")
    return {"id": str(t.id)}


class CatalogUpdateIn(BaseModel):
    id: str
    fields: dict = {}


async def _get_genre(db: AsyncSession, name: str) -> Genre:
    name = name.strip()
    key = normalize_title(name)[:60] or name.lower()
    g = await db.scalar(select(Genre).where(Genre.slug == key))
    if g is None:
        g = Genre(slug=key, name_ru=name, kind="title")
        db.add(g)
        await db.flush()
    return g


@router.post("/catalog/update")
async def panel_catalog_update(data: CatalogUpdateIn, db: DbDep, admin: PanelDep):
    t = await _title_by_any(db, data.id)
    f = data.fields or {}
    col = {
        "title": "name_ru", "orig": "name_orig", "year": "year",
        "desc": "description", "poster": "poster_url", "rating": "rating",
    }
    names_changed = False
    for k, attr in col.items():
        if k in f and f[k] is not None:
            setattr(t, attr, f[k])
            if k in ("title", "orig"):
                names_changed = True
    if "type" in f and f["type"]:
        if f["type"] not in TYPE_TO_KIND:
            raise ApiError("validation", "type: movie|series|anime|cartoon", 422)
        t.kind = TYPE_TO_KIND[f["type"]]
    if names_changed:
        t.search_blob = build_search_blob(t.name_ru, t.name_orig, alt=t.alt_names)
    if isinstance(f.get("genres"), list):
        await db.execute(delete(TitleGenre).where(TitleGenre.title_id == t.id))
        seen: set[int] = set()
        for name in [g for g in f["genres"] if str(g).strip()][:20]:
            g = await _get_genre(db, str(name))
            if g.id not in seen:
                seen.add(g.id)
                db.add(TitleGenre(title_id=t.id, genre_id=g.id))
    for field, source in (("kpId", "kinopoisk"), ("imdbId", "imdb"),
                          ("tmdbId", "tmdb"), ("kodikId", "kodik")):
        if field in f:
            value = str(f.get(field) or "").strip()
            existing = next((e for e in (t.external or []) if e.source == source), None)
            if value:
                if existing:
                    existing.value = value
                else:
                    db.add(ExternalId(title_id=t.id, source=source, value=value))
            elif existing:
                await db.delete(existing)
    if isinstance(f.get("castIds"), list):
        # состав «В ролях» — актёры/сэйю (is_character=False). Персонажей
        # аниме (роль + сэйю) не трогаем — они приходят из источников;
        # порядок чипов = position
        await db.execute(delete(Role).where(
            Role.title_id == t.id, Role.is_character.is_(False)))
        for i, pid_raw in enumerate(f["castIds"][:30]):
            try:
                pid = int(str(pid_raw).split("-")[0])
            except (TypeError, ValueError):
                continue
            if await db.get(Person, pid) is not None:
                db.add(Role(title_id=t.id, person_id=pid,
                            position=i, is_character=False))
    await db.commit()
    await _audit(db, admin["admin"], "Изменён тайтл", str(t.id),
                 ", ".join(list((f or {}).keys())[:8]))
    return {"ok": True}


class IdsIn(BaseModel):
    ids: list[str] = []
    query: str = ""


@router.post("/catalog/delete")
async def panel_catalog_delete(data: IdsIn, db: DbDep, admin: OwnerDep):
    ids = data.ids or []
    if data.query:
        raw = f"%{data.query}%"
        nq = f"%{normalize_title(data.query)}%"
        found = (await db.scalars(select(Title.id).where(or_(
            Title.search_blob.like(nq), Title.name_ru.ilike(raw),
            Title.name_orig.ilike(raw))))).all()
        ids += [str(i) for i in found]
    numeric = [int(i) for i in ids if str(i).isdigit()]
    deleted = 0
    for tid in numeric:
        t = await db.get(Title, tid)
        if t is not None:
            await db.delete(t)
            deleted += 1
    await db.commit()
    await _audit(db, admin["admin"], "Удалены тайтлы", f"{deleted} шт.", "")
    return {"deleted": deleted}


class RecheckIn(BaseModel):
    id: str


@router.post("/catalog/recheck")
async def panel_catalog_recheck(data: RecheckIn, db: DbDep, admin: PanelDep):
    t = await _title_by_any(db, data.id)
    from app.services.kinopoisk_extras import ensure_title_extras_bg

    ensure_title_extras_bg(t.id)
    await _audit(db, admin["admin"], "Пересканирован тайтл", str(t.id), t.name_ru)
    return {"ok": True}


# ---------- манга ----------

def _manga_item(m: MangaTitle) -> dict:
    extra = m.extra or {}
    return {
        "id": str(m.id), "title": m.name_ru, "orig": m.name_orig or "",
        "author": m.author or "", "chapters": m.chapters or 0,
        "volumes": m.volumes or 0,
        "status": {"done": "completed"}.get(m.pub_status, "ongoing"),
        "tags": extra.get("tags") or [], "poster": m.poster_url or "",
        "year": m.year or 0, "rating": m.rating or 0,
        "plusEarly": bool(extra.get("plus_early")),
        "desc": m.description or "-", "added": _date_iso(m.created_at),
    }


@router.get("/manga/list")
async def panel_manga_list(
    db: DbDep, _admin: PanelDep,
    query: str = "", status: str = "", plus: str = "",
    page: int = 1, page_size: int = 50,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    q = query.strip()
    if q:
        raw = f"%{q}%"
        nq = f"%{normalize_title(q)}%"
        conds.append(or_(MangaTitle.search_blob.like(nq), MangaTitle.name_ru.ilike(raw),
                         MangaTitle.author.ilike(raw)))
    if status == "ongoing":
        conds.append(MangaTitle.pub_status == "ongoing")
    elif status == "completed":
        conds.append(MangaTitle.pub_status == "done")
    base = select(MangaTitle).where(*conds)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(
        base.order_by(MangaTitle.id.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()
    items = [_manga_item(m) for m in rows]
    if plus == "1":
        items = [i for i in items if i["plusEarly"]]
    return {"items": items, "total": total, "page": page,
            "pages": max(1, -(-total // page_size))}


@router.get("/manga/item")
async def panel_manga_item(id: str, db: DbDep, _admin: PanelDep):
    """Одна манга по id — редактор не тянет весь список (см. /catalog/item)."""
    try:
        mid = int(str(id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "манга не найдена", 404)
    m = await db.get(MangaTitle, mid)
    if m is None:
        raise ApiError("not_found", "манга не найдена", 404)
    return _manga_item(m)


class MangaCreateIn(BaseModel):
    title: str
    orig: str = ""
    author: str = ""
    chapters: int = 0
    volumes: int = 0
    status: str = "ongoing"
    tags: list[str] = []
    poster: str = ""
    year: int | None = None
    rating: float | None = None
    plusEarly: bool = False
    desc: str = ""


@router.post("/manga/create")
async def panel_manga_create(data: MangaCreateIn, db: DbDep, admin: PanelDep):
    if not (data.title or "").strip():
        raise ApiError("validation", "укажи название", 422)
    slug = f"manga:{normalize_title(data.title)[:60]}"
    n = 1
    while await db.scalar(select(MangaTitle).where(MangaTitle.slug == slug)):
        n += 1
        slug = f"manga:{normalize_title(data.title)[:60]}:{n}"
    m = MangaTitle(
        slug=slug, name_ru=data.title.strip(), name_orig=data.orig or None,
        author=data.author or None, chapters=data.chapters or 0,
        volumes=data.volumes or 0,
        pub_status={"completed": "done"}.get(data.status, "ongoing"),
        year=data.year, rating=data.rating, poster_url=data.poster or None,
        description=data.desc or None,
        extra={"tags": data.tags or [], "plus_early": bool(data.plusEarly)},
    )
    db.add(m)
    await db.commit()
    await _audit(db, admin["admin"], "Добавлена манга", str(m.id), f"{m.name_ru} · {m.author}")
    return {"id": str(m.id)}


class MangaUpdateIn(BaseModel):
    id: str
    fields: dict = {}


@router.post("/manga/update")
async def panel_manga_update(data: MangaUpdateIn, db: DbDep, admin: PanelDep):
    try:
        mid = int(str(data.id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "манга не найдена", 404)
    m = await db.get(MangaTitle, mid)
    if m is None:
        raise ApiError("not_found", "манга не найдена", 404)
    f = data.fields or {}
    col = {"title": "name_ru", "orig": "name_orig", "author": "author",
           "chapters": "chapters", "volumes": "volumes", "year": "year",
           "rating": "rating", "poster": "poster_url", "desc": "description"}
    for k, attr in col.items():
        if k in f and f[k] is not None:
            setattr(m, attr, f[k])
    if "status" in f and f["status"]:
        m.pub_status = {"completed": "done"}.get(f["status"], "ongoing")
    if "tags" in f or "plusEarly" in f:
        extra = m.extra or {}
        if isinstance(f.get("tags"), list):
            extra["tags"] = f["tags"]
        if "plusEarly" in f:
            extra["plus_early"] = bool(f.get("plusEarly"))
        m.extra = extra
    await db.commit()
    await _audit(db, admin["admin"], "Изменена манга", str(m.id), m.name_ru)
    return {"ok": True}


class MangaDeleteIn(BaseModel):
    ids: list[str] = []


@router.post("/manga/delete")
async def panel_manga_delete(data: MangaDeleteIn, db: DbDep, admin: OwnerDep):
    deleted = 0
    for mid in data.ids or []:
        try:
            m = await db.get(MangaTitle, int(str(mid).split("-")[0]))
        except (TypeError, ValueError):
            continue
        if m is not None:
            await db.delete(m)
            deleted += 1
    await db.commit()
    await _audit(db, admin["admin"], "Удалена манга", f"{deleted} шт.", "")
    return {"deleted": deleted}


# ---------- персоны ----------

def _person_item(p: Person) -> dict:
    extra = p.extra or {}
    return {
        "id": str(p.id), "name": p.name_ru, "orig": p.name_orig or "",
        "role": {"people": "actor"}.get(p.kind, p.kind),
        "country": extra.get("country") or "", "born": extra.get("born") or "",
        "knownFor": [], "photo": p.photo_url or "",
        "realName": extra.get("real_name") or "", "note": extra.get("note") or "",
    }


@router.get("/people/list")
async def panel_people_list(
    db: DbDep, _admin: PanelDep,
    query: str = "", role: str = "", page: int = 1, page_size: int = 50,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    q = query.strip()
    if q:
        raw = f"%{q}%"
        nq = f"%{normalize_title(q)}%"
        conds.append(or_(Person.search_blob.like(nq), Person.name_ru.ilike(raw),
                         Person.name_orig.ilike(raw)))
    if role == "seiyuu":
        conds.append(Person.kind == "seiyuu")
    elif role in ("actor", "director"):
        conds.append(Person.kind == "people")
    base = select(Person).where(*conds)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(
        base.order_by(Person.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [_person_item(p) for p in rows], "total": total,
            "page": page, "pages": max(1, -(-total // page_size))}


@router.get("/people/item")
async def panel_people_item(id: str, db: DbDep, _admin: PanelDep):
    """Одна персона по id — редактор не тянет весь список (см. /catalog/item)."""
    try:
        pid = int(str(id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "персона не найдена", 404)
    p = await db.get(Person, pid)
    if p is None:
        raise ApiError("not_found", "персона не найдена", 404)
    item = _person_item(p)
    # «Известна по»: тайтлы, где персона в составе (актёр или сэйю персонажа)
    rows = (await db.scalars(
        select(Role.title_id).where(Role.person_id == p.id)
        .order_by(Role.position))).all()
    item["knownFor"] = [str(r) for r in rows]
    return item


class PeopleCreateIn(BaseModel):
    name: str
    orig: str = ""
    role: str = "actor"
    country: str = ""
    born: str = ""
    realName: str = ""
    note: str = ""
    photo: str = ""


@router.post("/people/create")
async def panel_people_create(data: PeopleCreateIn, db: DbDep, admin: PanelDep):
    if not (data.name or "").strip():
        raise ApiError("validation", "укажи имя", 422)
    kind = {"seiyuu": "seiyuu"}.get(data.role, "people")
    slug = f"person:{normalize_title(data.name)[:50]}:{_rand(4).lower()}"
    p = Person(slug=slug, name_ru=data.name.strip(), name_orig=data.orig or None,
               kind=kind, photo_url=(data.photo or "").strip() or None,
               extra={"country": data.country, "born": data.born,
                      "real_name": data.realName, "note": data.note})
    db.add(p)
    await db.commit()
    await _audit(db, admin["admin"], "Создана персона", str(p.id), f"{p.name_ru} · {kind}")
    return {"id": str(p.id)}


class PeopleUpdateIn(BaseModel):
    id: str
    fields: dict = {}


@router.post("/people/update")
async def panel_people_update(data: PeopleUpdateIn, db: DbDep, admin: PanelDep):
    try:
        pid = int(str(data.id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "персона не найдена", 404)
    p = await db.get(Person, pid)
    if p is None:
        raise ApiError("not_found", "персона не найдена", 404)
    f = data.fields or {}
    if f.get("name"):
        p.name_ru = f["name"]
    if "orig" in f:
        p.name_orig = f.get("orig") or None
    if f.get("role"):
        p.kind = {"seiyuu": "seiyuu"}.get(f["role"], "people")
    p.search_blob = build_search_blob(p.name_ru, p.name_orig)
    if "photo" in f:
        p.photo_url = str(f.get("photo") or "").strip() or None
    if isinstance(f.get("knownFor"), list):
        # «Известна по»: роли персоны в тайтлах. Персонажей аниме (роль
        # + сэйю) не трогаем — только «человеческие» участия
        await db.execute(delete(Role).where(
            Role.person_id == p.id, Role.is_character.is_(False)))
        for i, tid_raw in enumerate(f["knownFor"][:50]):
            try:
                tid = int(str(tid_raw).split("-")[0])
            except (TypeError, ValueError):
                continue
            if await db.get(Title, tid) is not None:
                db.add(Role(title_id=tid, person_id=p.id,
                            position=i, is_character=False))
    extra = p.extra or {}
    for k in ("country", "born", "realName", "note"):
        if k in f:
            extra[{"realName": "real_name"}.get(k, k)] = f.get(k) or ""
    p.extra = extra
    await db.commit()
    await _audit(db, admin["admin"], "Изменена персона", str(p.id), p.name_ru)
    return {"ok": True}


class PeopleDeleteIn(BaseModel):
    id: str


@router.post("/people/delete")
async def panel_people_delete(data: PeopleDeleteIn, db: DbDep, admin: OwnerDep):
    try:
        pid = int(str(data.id).split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "персона не найдена", 404)
    p = await db.get(Person, pid)
    if p is None:
        raise ApiError("not_found", "персона не найдена", 404)
    name = p.name_ru
    await db.delete(p)
    await db.commit()
    await _audit(db, admin["admin"], "Удалена персона", str(pid), name)
    return {"deleted": 1}


# ---------- подборки ----------

async def _pinned_collections(db: AsyncSession) -> set[int]:
    data = await get_admin_state(db, "admin:pinned_collections", {"ids": []}) or {"ids": []}
    return {int(i) for i in (data.get("ids") or []) if str(i).isdigit()}


def _coll_item(c: Collection, author_nick: str, count: int, status: str) -> dict:
    return {
        "id": str(c.id), "title": c.title, "authorId": str(c.user_id),
        "authorNick": author_nick, "count": count, "status": status,
        "updated": _date_iso(c.updated_at or c.created_at),
        "desc": c.description or "", "titleIds": [],
    }


@router.get("/collections/list")
async def panel_collections_list(
    db: DbDep, _admin: PanelDep,
    query: str = "", status: str = "", page: int = 1, page_size: int = 50,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    if query.strip():
        conds.append(Collection.title.ilike(f"%{query.strip()}%"))
    base = select(Collection).outerjoin(User, User.id == Collection.user_id).where(*conds)
    total = int(await db.scalar(
        select(func.count()).select_from(
            select(Collection).where(*conds).subquery())) or 0)
    rows = (await db.execute(
        base.add_columns(User.handle, Collection.id)
        .order_by(Collection.updated_at.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()
    pinned = await _pinned_collections(db)
    items = []
    for c, handle in rows:
        if status == "pinned":
            if c.id not in pinned:
                continue
        elif status == "hidden":
            if c.is_public:
                continue
        elif status == "active" and (not c.is_public or c.id in pinned):
            continue
        items.append(_coll_item(
            c, handle or f"#{c.user_id}", len(c.items or []),
            "pinned" if c.id in pinned else ("hidden" if not c.is_public else "active")))
    return {"items": items, "total": total, "page": page,
            "pages": max(1, -(-total // page_size))}


@router.get("/collections/{coll_id}")
async def panel_collection_get(coll_id: str, db: DbDep, _admin: PanelDep):
    """Полная подборка для просмотра из панели (карточки тайтлов)."""
    try:
        cid = int(coll_id)
    except ValueError:
        raise ApiError("not_found", "подборка не найдена", 404)
    c = await db.scalar(select(Collection).where(
        Collection.id == cid).options(selectinload(Collection.items)))
    if c is None:
        raise ApiError("not_found", "подборка не найдена", 404)
    author = await db.get(User, c.user_id)
    pinned = await _pinned_collections(db)
    item_ids = [str(i.title_id) for i in (c.items or [])]
    titles = []
    if item_ids:
        rows = (await db.scalars(select(Title).where(
            Title.id.in_([int(i) for i in item_ids])))).all()
        titles = [{"id": str(t.id), "title": t.name_ru, "poster": t.poster_url or ""}
                  for t in rows]
    item = _coll_item(
        c, (author.handle if author else f"#{c.user_id}"), len(c.items or []),
        "pinned" if c.id in pinned else ("hidden" if not c.is_public else "active"))
    item["titleIds"] = item_ids
    return {"collection": item, "titles": titles}


async def _coll_by_id(db: AsyncSession, coll_id: str) -> Collection:
    try:
        cid = int(coll_id)
    except ValueError:
        raise ApiError("not_found", "подборка не найдена", 404)
    c = await db.get(Collection, cid)
    if c is None:
        raise ApiError("not_found", "подборка не найдена", 404)
    return c


@router.post("/collections/{coll_id}/pin")
async def panel_coll_pin(coll_id: str, db: DbDep, admin: PanelDep):
    c = await _coll_by_id(db, coll_id)
    pinned = await _pinned_collections(db)
    pinned.add(c.id)
    await set_admin_state(db, "admin:pinned_collections", {"ids": sorted(pinned)})
    await _audit(db, admin["admin"], "Закреплена подборка", f"{c.id} «{c.title}»", "")
    return {"ok": True}


@router.post("/collections/{coll_id}/unpin")
async def panel_coll_unpin(coll_id: str, db: DbDep, admin: PanelDep):
    c = await _coll_by_id(db, coll_id)
    pinned = await _pinned_collections(db)
    pinned.discard(c.id)
    await set_admin_state(db, "admin:pinned_collections", {"ids": sorted(pinned)})
    await _audit(db, admin["admin"], "Снято закрепление", f"{c.id} «{c.title}»", "")
    return {"ok": True}


@router.post("/collections/{coll_id}/hide")
async def panel_coll_hide(coll_id: str, db: DbDep, admin: PanelDep):
    c = await _coll_by_id(db, coll_id)
    c.is_public = False
    await db.commit()
    await _audit(db, admin["admin"], "Скрыта подборка", f"{c.id} «{c.title}»", "")
    return {"ok": True}


@router.post("/collections/{coll_id}/unhide")
async def panel_coll_unhide(coll_id: str, db: DbDep, admin: PanelDep):
    c = await _coll_by_id(db, coll_id)
    c.is_public = True
    await db.commit()
    await _audit(db, admin["admin"], "Возвращена подборка", f"{c.id} «{c.title}»", "")
    return {"ok": True}


@router.post("/collections/{coll_id}/delete")
async def panel_coll_delete(coll_id: str, db: DbDep, admin: OwnerDep):
    c = await _coll_by_id(db, coll_id)
    await db.delete(c)
    await db.commit()
    await _audit(db, admin["admin"], "Удалена подборка", f"{c.id} «{c.title}»", "")
    return {"ok": True}


# ---------- комментарии ----------

_KIND_WHERE = {"title": "titles", "manga": "manga_titles"}


async def _comment_where(db: AsyncSession, c: Comment) -> str:
    if c.target_kind == "title":
        t = await db.get(Title, int(c.target_id))
        return t.name_ru if t else f"тайтл ?{c.target_id}"
    if c.target_kind == "manga":
        m = await db.get(MangaTitle, int(c.target_id))
        return m.name_ru if m else f"манга ?{c.target_id}"
    if c.target_kind == "collection":
        col = await db.get(Collection, int(c.target_id))
        return f"подборка «{col.title}»" if col else "подборка"
    if c.target_kind == "person":
        p = await db.get(Person, int(c.target_id))
        return p.name_ru if p else "персона"
    return "сайт"


@router.get("/comments/list")
async def panel_comments_list(
    db: DbDep, _admin: PanelDep,
    query: str = "", filter: str = "", target: str = "",
    page: int = 1, page_size: int = 15,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = []
    if filter == "deleted":
        conds.append(Comment.is_deleted.is_(True))
    elif filter == "reported":
        conds.append(Comment.is_deleted.is_not(True),
                    Comment.id.in_(select(CommentReport.comment_id)))
    else:
        conds.append(Comment.is_deleted.is_not(True))
    if target:
        conds.append(Comment.target_kind == target)
    base = select(Comment).outerjoin(User, User.id == Comment.user_id).where(*conds)
    total = int(await db.scalar(select(func.count()).select_from(
        select(Comment).where(*conds).subquery())) or 0)
    rows = (await db.execute(
        base.add_columns(User.handle, User.role, User.is_banned)
        .order_by(Comment.id.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()
    q = query.strip().lower()
    items = []
    for c, handle, role, is_banned in rows:
        if q and q not in (c.body or "").lower() and q not in (handle or "").lower():
            continue
        reports = int(await db.scalar(
            select(func.count()).select_from(CommentReport)
            .where(CommentReport.comment_id == c.id)) or 0)
        items.append({
            "id": str(c.id), "authorId": str(c.user_id),
            "targetType": c.target_kind, "targetId": str(c.target_id),
            "text": c.body, "ts": _ts(c.created_at),
            "likes": c.likes or 0,
            "status": "deleted" if c.is_deleted else "visible",
            "reports": reports,
            "where": await _comment_where(db, c),
            "authorNick": handle or f"#{c.user_id}",
            "authorStatus": "banned" if is_banned else "active",
            "authorRole": {"admin": "owner"}.get(role, role or "user"),
        })
    return {"items": items, "total": total, "page": page,
            "pages": max(1, -(-total // page_size))}


async def _comment_by_id(db: AsyncSession, comment_id: str) -> Comment:
    try:
        cid = int(comment_id)
    except (TypeError, ValueError):
        raise ApiError("not_found", "комментарий не найден", 404)
    c = await db.get(Comment, cid)
    if c is None:
        raise ApiError("not_found", "комментарий не найден", 404)
    return c


@router.post("/comments/{comment_id}/delete")
async def panel_comment_delete(comment_id: str, db: DbDep, admin: PanelDep):
    c = await _comment_by_id(db, comment_id)
    c.is_deleted = True
    await db.commit()
    await _audit(db, admin["admin"], "Скрыт комментарий", str(c.id), "")
    return {"ok": True}


@router.post("/comments/{comment_id}/restore")
async def panel_comment_restore(comment_id: str, db: DbDep, admin: PanelDep):
    c = await _comment_by_id(db, comment_id)
    c.is_deleted = False
    await db.execute(delete(CommentReport).where(CommentReport.comment_id == c.id))
    await db.commit()
    await _audit(db, admin["admin"], "Восстановлен комментарий", str(c.id), "")
    return {"ok": True}


class BanAuthorIn(BaseModel):
    reason: str = ""


@router.post("/comments/{comment_id}/ban-author")
async def panel_comment_ban_author(comment_id: str, data: BanAuthorIn, db: DbDep, admin: PanelDep):
    c = await _comment_by_id(db, comment_id)
    u = await db.get(User, c.user_id)
    if u is None:
        raise ApiError("not_found", "автор уже удалён", 404)
    if u.role == "admin":
        raise ApiError("forbidden", "владельца забанить нельзя", 403)
    u.is_banned = True
    u.ban_reason = (data.reason or "").strip() or "нарушение в комментариях"
    # все комментарии автора уходит в скрытые (как на сайте)
    await db.execute(update(Comment).where(
        Comment.user_id == u.id).values(is_deleted=True))
    await db.commit()
    await _audit(db, admin["admin"], "Бан автора комментария", f"{u.id} {u.handle}", u.ban_reason)
    return {"ok": True}


# ---------- жалобы ----------

_KIND_MAP = {"spam": "spam", "abuse": "content", "spoiler": "content", "other": "other"}


@router.get("/reports")
async def panel_reports(db: DbDep, _admin: PanelDep, status: str = "open"):
    if status != "open":
        return {"items": [], "open": await _open_reports(db)}
    rows = (await db.execute(
        select(CommentReport, User.handle, Comment.body, Comment.is_deleted)
        .outerjoin(User, User.id == CommentReport.user_id)
        .outerjoin(Comment, Comment.id == CommentReport.comment_id)
        .order_by(CommentReport.id.desc()).limit(200))).all()
    items = []
    for r, handle, body, deleted in rows:
        if deleted:
            continue  # комментарий уже скрыт — жалоба закрыта
        items.append({
            "id": str(r.id), "kind": _KIND_MAP.get(r.reason, "other"),
            "fromId": str(r.user_id), "fromNick": handle or f"#{r.user_id}",
            "targetType": "comment", "targetId": str(r.comment_id),
            "text": f"{r.reason}: {r.note or ''}".strip(" :"),
            "ts": _ts(r.created_at), "status": "open",
            "where": f"комментарий «{(body or '')[:40]}…»",
        })
    return {"items": items, "open": len(items)}


async def _open_reports(db: AsyncSession) -> int:
    return int(await db.scalar(
        select(func.count()).select_from(CommentReport)
        .join(Comment, Comment.id == CommentReport.comment_id)
        .where(Comment.is_deleted.is_not(True))) or 0)


async def _report_by_id(db: AsyncSession, report_id: str) -> CommentReport:
    try:
        rid = int(report_id)
    except (TypeError, ValueError):
        raise ApiError("not_found", "жалоба не найдена", 404)
    r = await db.get(CommentReport, rid)
    if r is None:
        raise ApiError("not_found", "жалоба не найдена", 404)
    return r


@router.post("/reports/{report_id}/fix")
async def panel_report_fix(report_id: str, db: DbDep, admin: PanelDep):
    r = await _report_by_id(db, report_id)
    await db.delete(r)
    await db.commit()
    await _audit(db, admin["admin"], "Жалоба исправлена", str(r.id), "")
    return {"ok": True}


@router.post("/reports/{report_id}/dismiss")
async def panel_report_dismiss(report_id: str, db: DbDep, admin: PanelDep):
    r = await _report_by_id(db, report_id)
    await db.delete(r)
    await db.commit()
    await _audit(db, admin["admin"], "Жалоба отклонена", str(r.id), "")
    return {"ok": True}


class ReportsBulkIn(BaseModel):
    action: str = "dismiss"


@router.post("/reports/bulk")
async def panel_reports_bulk(data: ReportsBulkIn, db: DbDep, admin: OwnerDep):
    open_ids = (await db.scalars(
        select(CommentReport.id).join(
            Comment, Comment.id == CommentReport.comment_id)
        .where(Comment.is_deleted.is_not(True)))).all()
    for rid in open_ids:
        r = await db.get(CommentReport, rid)
        if r is not None:
            await db.delete(r)
    await db.commit()
    await _audit(db, admin["admin"], "Жалобы массово",
                 "удалены" if data.action == "delete" else "отклонены",
                 f"{len(open_ids)} шт.")
    return {"done": len(open_ids)}


# ---------- рассылки ----------

@router.get("/notifications/history")
async def panel_notifs_history(db: DbDep, _admin: OwnerDep):
    data = await get_admin_state(db, "admin:notifs_history", {"items": []}) or {"items": []}
    settings = await get_site_settings(db)
    return {"items": data.get("items") or [], "auto": settings.get("auto") or {}}


class NotifSendIn(BaseModel):
    title: str
    text: str = ""
    audience: str = "all"   # all | plus | free
    kind: str = "info"     # info | new | system


@router.post("/notifications/send")
async def panel_notifs_send(data: NotifSendIn, db: DbDep, admin: OwnerDep):
    if not (data.title or "").strip():
        raise ApiError("validation", "укажи заголовок", 422)
    now = _now()
    conds = []
    if data.audience == "plus":
        conds.append(User.plus_until > now)
    elif data.audience == "free":
        conds.append(or_(User.plus_until.is_(None), User.plus_until <= now))
    users = (await db.scalars(select(User).where(*conds))).all()
    for u in users:
        db.add(Notification(
            user_id=u.id, kind=data.kind or "info",
            title=data.title.strip(), body=(data.text or "").strip() or None,
            url="/notifications/",
        ))
    await db.commit()
    # запись в историю рассылок
    hist = await get_admin_state(db, "admin:notifs_history", {"items": []}) or {"items": []}
    items = hist.get("items") or []
    items.insert(0, {
        "id": f"n{len(items) + 1}", "title": data.title.strip(),
        "text": data.text or "", "audience": data.audience,
        "kind": data.kind or "info", "sentAt": int(now.timestamp()),
        "delivered": len(users), "read": 0,
    })
    await set_admin_state(db, "admin:notifs_history", {"items": items[:100]})
    await _audit(db, admin["admin"], "Рассылка", f"«{data.title.strip()}»",
                 f"аудитория: {data.audience}, доставка {len(users)}")
    return {"delivered": len(users)}


class NotifAutoIn(BaseModel):
    auto_series: bool | None = None
    auto_reply: bool | None = None
    auto_plus: bool | None = None


@router.post("/notifications/auto")
async def panel_notifs_auto(data: NotifAutoIn, db: DbDep, admin: OwnerDep):
    settings = await get_site_settings(db)
    auto = settings.get("auto") or {}
    for k in ("auto_series", "auto_reply", "auto_plus"):
        if getattr(data, k) is not None:
            auto[k] = bool(getattr(data, k))
    settings["auto"] = auto
    await set_admin_state(db, "admin:settings", settings)
    await _audit(db, admin["admin"], "Авто-уведомления", "настройки", json.dumps(auto))
    return {"ok": True}


# ---------- Kuvion+ ----------

async def _save_plus_meta(db: AsyncSession, user_id: str, **kw) -> None:
    meta = await get_admin_state(db, "admin:plus_meta", {"users": {}}) or {"users": {}}
    users = meta.setdefault("users", {})
    row = users.get(user_id) or {}
    row.update(kw)
    users[user_id] = row
    await set_admin_state(db, "admin:plus_meta", meta)


async def _plus_meta(db: AsyncSession, user_id: str) -> dict:
    meta = await get_admin_state(db, "admin:plus_meta", {"users": {}}) or {"users": {}}
    return (meta.get("users") or {}).get(str(user_id)) or {}


@router.get("/plus/subscriptions")
async def panel_plus_subscriptions(
    db: DbDep, _admin: OwnerDep, query: str = "", page: int = 1, page_size: int = 50,
):
    page_size = max(1, min(page_size, 10000))
    page = max(1, page)
    conds = [User.plus_until > _now()]
    if query.strip():
        conds.append(User.handle.ilike(f"%{query.strip()}%"))
    base = select(User).where(*conds).order_by(User.plus_until.desc())
    total = int(await db.scalar(
        select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.offset((page - 1) * page_size).limit(page_size))).all()
    items = []
    for u in rows:
        m = await _plus_meta(db, str(u.id))
        items.append({
            "id": f"sub-{u.id}", "userId": str(u.id), "nick": u.handle,
            "plan": m.get("plan", "month"), "until": _date_iso(u.plus_until),
            "auto": bool(m.get("auto")), "canceled": bool(m.get("canceled")),
        })
    return {"items": items, "total": total, "page": page,
            "pages": max(1, -(-total // page_size))}


@router.get("/plus/codes")
async def panel_plus_codes_list(db: DbDep, _admin: OwnerDep):
    data = await get_admin_state(db, "admin:plus_codes", {"items": []}) or {"items": []}
    return {"items": data.get("items") or []}


class PlansIn(BaseModel):
    month: int | None = None
    q: int | None = None
    year: int | None = None


@router.post("/plus/plans")
async def panel_plus_plans(data: PlansIn, db: DbDep, admin: OwnerDep):
    plans = await get_admin_state(db, "admin:plus_plans", {}) or {}
    for k in ("month", "q", "year"):
        if getattr(data, k) is not None:
            plans[k] = int(getattr(data, k))
    await set_admin_state(db, "admin:plus_plans", plans)
    await _audit(db, admin["admin"], "Тарифы Kuvion+", json.dumps(plans), "")
    return {"ok": True}


class CodeCreateIn(BaseModel):
    plan: str = "month"
    uses: int = 1
    note: str = ""


@router.post("/plus/codes")
async def panel_plus_code_create(data: CodeCreateIn, db: DbDep, admin: OwnerDep):
    code = f"KUVION-{_rand(4)}-{_rand(4)}"
    store = await get_admin_state(db, "admin:plus_codes", {"items": []}) or {"items": []}
    items = store.setdefault("items", [])
    items.insert(0, {
        "id": f"pc{len(items) + 1}", "masked": f"KUVION-••••-{code[-4:]}",
        "code": code, "plan": data.plan or "month", "uses": data.uses or 1,
        "used": 0, "note": data.note or "", "status": "active",
        "created": date.today().isoformat(),
    })
    await set_admin_state(db, "admin:plus_codes", {"items": items[:100]})
    await _audit(db, admin["admin"], "Выпущен промо-код", items[0]["id"],
                 f"план {data.plan}, активаций {data.uses}")
    return {"code": code}


class RevokeIn(BaseModel):
    id: str


@router.post("/plus/codes/{code_id}/revoke")
async def panel_plus_code_revoke(code_id: str, db: DbDep, admin: OwnerDep):
    store = await get_admin_state(db, "admin:plus_codes", {"items": []}) or {"items": []}
    for c in store.get("items") or []:
        if c.get("id") == code_id:
            c["status"] = "revoked"
            break
    else:
        raise ApiError("not_found", "код не найден", 404)
    await set_admin_state(db, "admin:plus_codes", {"items": store.get("items") or []})
    await _audit(db, admin["admin"], "Отозван промо-код", code_id, "")
    return {"ok": True}


@router.get("/plus/transactions")
async def panel_plus_transactions(db: DbDep, _admin: OwnerDep):
    plans = await get_admin_state(db, "admin:plus_plans", {}) or {}
    plans = {**{"month": 299, "q": 807, "year": 2388}, **plans}
    return {"items": [], "plans": plans}


class ExtendIn(BaseModel):
    months: int = 1


@router.post("/plus/subscriptions/{sub_id}/extend")
async def panel_plus_extend(sub_id: str, data: ExtendIn, db: DbDep, admin: OwnerDep):
    uid = str(sub_id).replace("sub-", "")
    u = await _panel_user(db, uid)
    if not _plus_active(u):
        raise ApiError("not_found", "подписка не найдена", 404)
    u.plus_until = u.plus_until + timedelta(days=31 * max(1, data.months))
    await db.commit()
    await _audit(db, admin["admin"], "Продлена подписка", f"{u.id} {u.handle}",
                 f"до {_date_iso(u.plus_until)}")
    return {"ok": True, "until": _date_iso(u.plus_until)}


@router.post("/plus/subscriptions/{sub_id}/cancel")
async def panel_plus_cancel(sub_id: str, db: DbDep, admin: OwnerDep):
    uid = str(sub_id).replace("sub-", "")
    u = await _panel_user(db, uid)
    if not _plus_active(u):
        raise ApiError("not_found", "подписка не найдена", 404)
    await _save_plus_meta(db, uid, canceled=True, auto=False)
    await db.commit()
    await _audit(db, admin["admin"], "Отменено продление", f"{u.id} {u.handle}",
                 f"активна до {_date_iso(u.plus_until)}")
    return {"ok": True}


# ---------- расписание ----------

@router.get("/schedule")
async def panel_schedule(db: DbDep, _admin: PanelDep):
    rows = (await db.execute(
        select(ScheduleSlot, Title, Title.season_number)
        .join(Title, Title.id == ScheduleSlot.title_id)
        .order_by(ScheduleSlot.weekday, ScheduleSlot.time))).all()
    items = [{
        "id": str(s.id), "titleId": str(t.id),
        "season": t.season_number or 1, "episode": s.episode or 1,
        "dow": s.weekday % 7,   # сайт: 1=Пн..7=Вс → панель: 0=Вс..6=Сб
        "time": s.time or "00:00",
    } for s, t, _sn in rows]
    titles = (await db.scalars(
        select(Title).order_by(Title.popularity.desc()).limit(300))).all()
    return {
        "items": items,
        "titles": [{"id": str(t.id), "title": t.name_ru, "orig": t.name_orig or "",
                    "type": KIND_TO_TYPE.get(t.kind, "movie")} for t in titles],
    }


class SchedCreateIn(BaseModel):
    title_id: str
    season: int = 1
    episode: int = 1
    dow: int = 1   # 0=вс..6=сб (как в панели)
    time: str = "19:00"


@router.post("/schedule/create")
async def panel_schedule_create(data: SchedCreateIn, db: DbDep, admin: PanelDep):
    t = await _title_by_any(db, data.title_id)
    s = ScheduleSlot(
        title_id=t.id, weekday=(data.dow or 1) % 7 or 7,  # 0=вс → 7
        time=(data.time or "19:00")[:5], episode=data.episode or 1,
    )
    db.add(s)
    await db.commit()
    await _audit(db, admin["admin"], "Добавлен выпуск", str(s.id),
                 f"{t.name_ru} · S{data.season}E{data.episode}")
    return {"id": str(s.id)}


@router.post("/schedule/{slot_id}/delete")
async def panel_schedule_delete(slot_id: str, db: DbDep, admin: PanelDep):
    try:
        sid = int(slot_id.split("-")[0])
    except (TypeError, ValueError):
        raise ApiError("not_found", "запись не найдена", 404)
    s = await db.get(ScheduleSlot, sid)
    if s is None:
        raise ApiError("not_found", "запись не найдена", 404)
    await db.delete(s)
    await db.commit()
    await _audit(db, admin["admin"], "Удалён выпуск", slot_id, "")
    return {"ok": True}


# ---------- доступ ----------

@router.get("/access/data")
async def panel_access_data(db: DbDep, _admin: OwnerDep):
    access = await get_admin_state(db, "admin:access", {}) or {}
    codes = access.get("codes") or []
    for c in codes:  # ник получателя — живой lookup
        c["issuedNick"] = None
        if c.get("issuedTo"):
            u = await _panel_user(db, str(c["issuedTo"]))
            c["issuedNick"] = u.handle
    # последние входы = свежие refresh-токены (сайт не хранит IP/браузер)
    rows = (await db.execute(
        select(RefreshToken, User.handle).join(User, User.id == RefreshToken.user_id)
        .order_by(RefreshToken.id.desc()).limit(20))).all()
    logins = [{"ts": _ts(rt.created_at), "userId": str(rt.user_id), "nick": handle,
               "ip": "—", "ua": "kuvion-api", "ok": True} for rt, handle in rows]
    return {"mode": access.get("mode", "open"), "codes": codes, "logins": logins}


class AccessPolicyIn(BaseModel):
    mode: str


@router.post("/access/policy")
async def panel_access_policy(data: AccessPolicyIn, db: DbDep, admin: OwnerDep):
    if data.mode not in ("open", "codes", "closed"):
        raise ApiError("validation", "неизвестный режим", 422)
    access = await get_admin_state(db, "admin:access", {}) or {}
    access["mode"] = data.mode
    await set_admin_state(db, "admin:access", access)
    await _audit(db, admin["admin"], "Режим регистрации", data.mode, "")
    return {"ok": True}


class AccessCodeIn(BaseModel):
    label: str = ""
    custom: str = ""


@router.post("/access/codes")
async def panel_access_code_create(data: AccessCodeIn, db: DbDep, admin: OwnerDep):
    code = (data.custom or "").strip() or f"KUV-{_rand(4)}-{_rand(4)}"
    access = await get_admin_state(db, "admin:access", {}) or {}
    codes = access.setdefault("codes", [])
    codes.insert(0, {
        "id": f"ic{len(codes) + 1}",
        "masked": f"{code[:4]}-••••-{code[-4:]}", "code": code,
        "label": data.label or "", "issuedTo": None, "usedAt": None,
        "status": "active", "created": date.today().isoformat(),
    })
    await set_admin_state(db, "admin:access", access)
    await _audit(db, admin["admin"], "Выдан инвайт", codes[0]["id"], data.label or "")
    return {"code": code}


@router.post("/access/codes/{code_id}/revoke")
async def panel_access_code_revoke(code_id: str, db: DbDep, admin: OwnerDep):
    access = await get_admin_state(db, "admin:access", {}) or {}
    for c in access.get("codes") or []:
        if c.get("id") == code_id:
            c["status"] = "revoked"
            break
    else:
        raise ApiError("not_found", "код не найден", 404)
    await set_admin_state(db, "admin:access", access)
    await _audit(db, admin["admin"], "Отозван инвайт", code_id, "")
    return {"ok": True}


# ---------- настройки ----------

@router.get("/settings")
async def panel_settings_get(db: DbDep, _admin: OwnerDep):
    settings = await get_site_settings(db)
    cfg = get_settings()
    settings["integrations"] = [
        {"key": "kodik", "name": "Kodik (плеер)",
         "masked": _mask(cfg.kodik_token) if cfg.kodik_token else "— не задан",
         "ok": bool(cfg.kodik_token)},
        {"key": "tmdb", "name": "TMDB",
         "masked": _mask(cfg.tmdb_token) if cfg.tmdb_token else "— не задан",
         "ok": bool(cfg.tmdb_token)},
        {"key": "anilibria", "name": "AniLiberty (расписание)", "masked": "публичный API", "ok": True},
        {"key": "shikimori", "name": "Shikimori (манга)",
         "masked": cfg.shikimori_app_name or "— не задан", "ok": True},
        {"key": "kinopoisk", "name": "Кинопоиск (поиск/сборка)",
         "masked": _mask(cfg.kinopoisk_token) if cfg.kinopoisk_token else "— не задан",
         "ok": bool(cfg.kinopoisk_token)},
    ]
    return settings


class SettingsIn(BaseModel):
    site: dict | None = None
    maintenance: dict | None = None
    flags: dict | None = None


@router.post("/settings")
async def panel_settings_save(data: SettingsIn, db: DbDep, admin: OwnerDep):
    settings = await get_site_settings(db)
    for section in ("site", "maintenance", "flags"):
        incoming = getattr(data, section)
        if isinstance(incoming, dict):
            settings[section].update(incoming)
    await set_admin_state(db, "admin:settings", settings)
    await _audit(db, admin["admin"], "Настройки сохранены", "site",
                 ", ".join([k for k in ("site", "maintenance", "flags")
                            if getattr(data, k)]))
    return {"ok": True}


# ---------- журнал ----------

@router.get("/audit")
async def panel_audit(db: DbDep, _admin: PanelDep, limit: int = 100, query: str = ""):
    limit = max(1, min(limit, 500))
    data = await get_admin_state(db, "admin:audit", {"items": []}) or {"items": []}
    items = data.get("items") or []
    q = query.strip().lower()
    if q:
        items = [a for a in items if q in f"{a.get('action','')} {a.get('obj','')} "
                 f"{a.get('detail','')}".lower()]
    return {"items": items[:limit]}


# ---------- бэкапы ----------

def _backups_dir() -> Path:
    path = ROOT / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _backup_list() -> list[dict]:
    out = []
    for f in sorted(_backups_dir().glob("backup-*.json"), reverse=True)[:20]:
        stat = f.stat()
        out.append({
            "id": f.stem, "name": f.name, "ts": int(stat.st_mtime),
            "size": f"{stat.st_size / 1024:.1f} КБ",
            "contents": "users, titles, manga, persons, comments, collections",
        })
    return out


async def _make_backup() -> dict:
    """JSON-снимок всех таблиц в backups/ (без внешних секретов)."""
    from app.core.db import get_sessionmaker

    sm = get_sessionmaker()
    payload: dict[str, Any] = {"created": _now().isoformat(), "tables": {}}
    async with sm() as session:
        for name, model in (
            ("users", User), ("refresh_tokens", RefreshToken),
            ("titles", Title), ("persons", Person),
            ("manga", MangaTitle), ("comments", Comment),
            ("collections", Collection), ("collection_items", CollectionItem),
            ("list_status", ListStatus), ("schedule_slots", ScheduleSlot),
        ):
            order_col = getattr(model, "id", None)
            if order_col is None:  # составной PK (CollectionItem и т.п.)
                order_col = model.__table__.primary_key.columns[0]
            rows = (await session.scalars(select(model).order_by(order_col))).all()
            payload["tables"][name] = [
                {c.name: str(getattr(r, c.name)) for c in model.__table__.columns}
                for r in rows
            ]
    name = f"backup-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.json"
    path = _backups_dir() / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {"name": name, "size": f"{path.stat().st_size / 1024:.1f} КБ"}


@router.get("/backups")
async def panel_backups_list(db: DbDep, _admin: OwnerDep):
    policy = await get_admin_state(db, "admin:backups_policy", {"auto": "off"}) or {"auto": "off"}
    return {"items": _backup_list(), "auto": policy.get("auto", "off")}


@router.post("/backups/create")
async def panel_backups_create(db: DbDep, admin: OwnerDep):
    out = await _make_backup()
    await _audit(db, admin["admin"], "Бэкап создан", out["name"], out["size"])
    return out


@router.post("/backups/{backup_id}/restore")
async def panel_backups_restore(backup_id: str, db: DbDep, _admin: OwnerDep):
    # честно: автоматическое восстановление не реализовано — файл JSON
    # лежит в backups/ и восстанавливается вручную при необходимости
    raise ApiError("not_supported",
                   "Автовосстановление не реализовано: бэкап — JSON-файл в папке backups/", 400)


class BackupsPolicyIn(BaseModel):
    auto: str = "off"


@router.post("/backups/policy")
async def panel_backups_policy(data: BackupsPolicyIn, db: DbDep, admin: OwnerDep):
    if data.auto not in ("off", "daily", "weekly"):
        raise ApiError("validation", "auto: off | daily | weekly", 422)
    await set_admin_state(db, "admin:backups_policy", {"auto": data.auto})
    await _audit(db, admin["admin"], "Политика бэкапов", data.auto, "")
    return {"ok": True}


async def backups_auto_loop() -> None:  # pragma: no cover — фоновый цикл
    """Автобэкап (панель: политика daily/weekly) — проверка раз в час."""
    while True:
        try:
            await asyncio.sleep(3600)
            from app.core.db import get_sessionmaker

            sm = get_sessionmaker()
            async with sm() as session:
                policy = await get_admin_state(
                    session, "admin:backups_policy", {"auto": "off"}) or {"auto": "off"}
                auto = policy.get("auto", "off")
                if auto == "off":
                    continue
                days = 1 if auto == "daily" else 7
                existing = _backup_list()
                fresh = any((datetime.now().timestamp() - b["ts"]) < days * 86400
                           for b in existing)
                if not fresh:
                    await _make_backup()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — фоновый цикл не должен падать
            continue


# ---------- ключи API ----------

def _keys_pools() -> dict:
    """Пулы ключей из настроек: api1=Кинопоиск, api2=PoiskKino."""
    cfg = get_settings()
    return {
        "api1": {
            "site": cfg.kinopoisk_keys,
            "builder": cfg.kinopoisk_builder_keys,
        },
        "api2": {
            "site": [k for k in (cfg.poiskkino_token or "").split(",") if k.strip()],
            "builder": [k for k in (cfg.poiskkino_builder_token or "").split(",") if k.strip()],
        },
        "tmdb": cfg.tmdb_token or "",
    }


def _keys_usage_bars() -> dict:
    from app.providers import kinopoisk as kp

    out: dict[str, dict] = {}
    for api in ("api1", "api2"):
        out[api] = {}
        for pool in ("site", "builder"):
            tokens = _keys_pools()[api][pool]
            limit = 500 if api == "api1" else 200
            total_remaining = sum(max(0, limit - kp.key_usage(t)) for t in tokens)
            out[api][pool] = {
                "configured": bool(tokens),
                "total_limit": limit * len(tokens),
                "total_remaining": total_remaining,
            }
    return out


@router.get("/keys/status")
async def panel_keys_status(db: DbDep, _admin: OwnerDep):
    from app.providers import kinopoisk as kp

    pools = _keys_pools()
    out: dict[str, Any] = {}
    for api in ("api1", "api2"):
        out[api] = {}
        for pool in ("site", "builder"):
            tokens = pools[api][pool]
            limit = 500 if api == "api1" else 200
            keys = []
            for i, token in enumerate(tokens):
                used = kp.key_usage(token)
                keys.append({"index": i, "masked": _mask(token), "used": used,
                             "limit": limit, "exhausted": used >= limit})
            out[api][pool] = {
                "configured": bool(tokens), "keys": keys,
                "total_limit": limit * len(tokens),
                "total_remaining": sum(max(0, limit - k["used"]) for k in keys),
            }
    out["tmdb_masked"] = _mask(pools["tmdb"]) if pools["tmdb"] else ""
    # историю расхода (в памяти процесса) сохраняем в кэш — переживёт рестарт
    history = await get_admin_state(db, "admin:keys_history", {"rows": []}) or {"rows": []}
    rows = {f"{r.get('day')}|{r.get('api')}|{r.get('pool')}": r
            for r in (history.get("rows") or [])}
    for (day, api, pool), count in kp.KEY_HISTORY.items():
        key = f"{day}|{api}|{pool}"
        row = rows.get(key) or {"day": day, "api": api, "pool": pool, "count": 0}
        if day == date.today().isoformat():
            row["count"] = count  # сегодня — живое значение
        rows[key] = row
    merged = sorted(rows.values(), key=lambda r: r["day"], reverse=True)[:240]
    await set_admin_state(db, "admin:keys_history", {"rows": merged})
    return out


@router.get("/keys/history")
async def panel_keys_history(db: DbDep, _admin: OwnerDep, days: int = 14):
    days = max(1, min(days, 60))
    history = await get_admin_state(db, "admin:keys_history", {"rows": []}) or {"rows": []}
    rows = sorted((history.get("rows") or []),
                  key=lambda r: r.get("day", ""), reverse=True)[: days * 4]
    return {"rows": rows}


class KeysSaveIn(BaseModel):
    kinopoisk_unofficial: dict = {}
    poiskkino: dict = {}
    tmdb: str = ""


async def _save_keys_json(updates: dict) -> int:
    """Дописать ключи в keys.json (пулами) и перезагрузить настройки."""
    from app.core.config import _keys_file, get_settings

    path = _keys_file()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except ValueError:
            data = {}

    def _pool(entry: dict, pool: str) -> list:
        val = entry.get(pool)
        return list(val) if isinstance(val, list) else []

    def _poolify(key: str, add_site: list, add_builder: list) -> int:
        entry = data.get(key)
        if not isinstance(entry, dict):
            entry = {"site": [], "builder": []}
            if isinstance(entry, list):  # плоский список → site-пул
                entry = {"site": list(entry), "builder": []}
            elif isinstance(data.get(key), str):
                entry = {"site": [data[key]], "builder": []}
        if not isinstance(entry, dict) or not isinstance(entry.get("site"), list):
            old = entry.get("site") if isinstance(entry, dict) else None
            entry = {"site": list(old) if isinstance(old, list) else [], "builder": []}
            if isinstance(entry.get("builder"), list) is False:
                entry["builder"] = []
        have = set(entry.get("site") or []) | set(entry.get("builder") or [])
        added = 0
        for k in add_site:
            if k not in have:
                entry.setdefault("site", []).append(k)
                have.add(k)
                added += 1
        for k in add_builder:
            if k not in have:
                entry.setdefault("builder", []).append(k)
                have.add(k)
                added += 1
        data[key] = entry
        return added

    ku = updates.get("kinopoisk_unofficial") or {}
    pk = updates.get("poiskkino") or {}
    added = _poolify("kinopoisk", list(ku.get("site") or []), list(ku.get("builder") or []))
    added += _poolify("poiskkino", list(pk.get("site") or []), list(pk.get("builder") or []))
    if (updates.get("tmdb") or "").strip():
        data["tmdb"] = updates["tmdb"].strip()
        added += 1

    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    # настройки перекэшировать и провайдер пересоздать с новыми пулами
    get_settings.cache_clear()
    from app.services import kinopoisk_search

    await kinopoisk_search.close_provider()
    return added


@router.post("/keys/save")
async def panel_keys_save(data: KeysSaveIn, db: DbDep, admin: OwnerDep):
    added = await _save_keys_json({
        "kinopoisk_unofficial": data.kinopoisk_unofficial or {},
        "poiskkino": data.poiskkino or {},
        "tmdb": (data.tmdb or "").strip(),
    })
    await _audit(db, admin["admin"], "Ключи API", f"добавлено {added}", "")
    return {"added": added}


class KeyRefIn(BaseModel):
    api: str
    pool: str
    index: int


@router.post("/keys/test")
async def panel_keys_test(data: KeyRefIn, db: DbDep, admin: OwnerDep):
    from app.providers import kinopoisk as kp
    from app.providers.kinopoisk import BASE as KP_BASE

    if data.api not in ("api1", "api2"):
        raise ApiError("validation", "неизвестный API", 422)
    tokens = _keys_pools()[data.api].get(data.pool) or []
    if not (0 <= data.index < len(tokens)):
        raise ApiError("not_found", "ключ не найден", 404)
    token = tokens[data.index]
    started = _now().timestamp()
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                f"{KP_BASE}/v2.1/films/search-by-keyword",
                params={"keyword": "тест", "page": 1},
                headers={"X-API-KEY": token},
            )
    except Exception as ex:  # noqa: BLE001 — сеть
        raise ApiError("provider_unavailable", f"нет связи: {ex}", 502)
    latency = int((_now().timestamp() - started) * 1000)
    if r.status_code in (402, 429):
        kp._bump_key_usage(token, data.pool, data.api, 1)
        raise ApiError("rate_limited",
                       f"{r.status_code} — дневной лимит ключа исчерпан", r.status_code)
    kp._bump_key_usage(token, data.pool, data.api, 1)
    await _audit(db, admin["admin"], "Тест ключа", f"{data.api}/{data.pool} #{data.index + 1}",
                 f"{r.status_code} · {latency} мс")
    return {"ok": r.status_code == 200,
            "message": f"{r.status_code} OK · источник отвечает",
            "status": r.status_code, "latency_ms": latency}


@router.post("/keys/reset-day")
async def panel_keys_reset_day(data: KeyRefIn, db: DbDep, admin: OwnerDep):
    from app.providers import kinopoisk as kp

    tokens = _keys_pools()[data.api].get(data.pool) or []
    if not (0 <= data.index < len(tokens)):
        raise ApiError("not_found", "ключ не найден", 404)
    token = tokens[data.index]
    kp.reset_key_usage([token])
    # у живого провайдера снять отметку «исчерпан до завтра»
    try:
        from app.services.kinopoisk_search import get_provider

        provider = get_provider()
        if provider is not None:
            for pool in (provider._site, provider._builder):
                for st in pool or []:
                    if st.token == token:
                        st.exhausted_until = None
    except Exception:  # noqa: BLE001
        pass
    await _audit(db, admin["admin"], "Сброс дня ключа",
                 f"{data.api}/{data.pool} #{data.index + 1}", "")
    return {"ok": True}


@router.post("/keys/reset-day-all")
async def panel_keys_reset_day_all(db: DbDep, admin: OwnerDep):
    from app.providers import kinopoisk as kp

    n = kp.reset_key_usage()
    try:
        from app.services.kinopoisk_search import get_provider

        provider = get_provider()
        if provider is not None:
            for pool in (provider._site, provider._builder):
                for st in pool or []:
                    st.exhausted_until = None
    except Exception:  # noqa: BLE001
        pass
    await _audit(db, admin["admin"], "Сброс дня всех ключей", f"{n} шт.", "")
    return {"reset": n}


@router.post("/keys/remove")
async def panel_keys_remove(data: KeyRefIn, db: DbDep, admin: OwnerDep):
    from app.core.config import _keys_file, get_settings

    tokens = _keys_pools()[data.api].get(data.pool) or []
    if not (0 <= data.index < len(tokens)):
        raise ApiError("not_found", "ключ не найден", 404)
    token = tokens[data.index]
    api_key = "kinopoisk" if data.api == "api1" else "poiskkino"

    path = _keys_file()
    data_json: dict = {}
    if path.exists():
        try:
            data_json = json.loads(path.read_text(encoding="utf-8")) or {}
        except ValueError:
            data_json = {}
    entry = data_json.get(api_key)
    if isinstance(entry, dict):
        for pool in ("site", "builder"):
            if isinstance(entry.get(pool), list) and token in entry[pool]:
                entry[pool].remove(token)
    elif isinstance(entry, list) and token in entry:
        entry.remove(token)
    elif entry == token:
        data_json.pop(api_key, None)
    path.write_text(json.dumps(data_json, ensure_ascii=False, indent=2), encoding="utf-8")
    get_settings.cache_clear()
    from app.services import kinopoisk_search

    await kinopoisk_search.close_provider()
    await _audit(db, admin["admin"], "Удалён ключ", f"{data.api}/{data.pool}",
                 _mask(token))
    return {"removed": _mask(token), "left": max(0, len(tokens) - 1)}


# ---------- сборщик каталога ----------

BUILDER_SOURCES = {
    "top250_films": {"ru": "Топ-250 лучших фильмов", "api": "api1",
                     "path": "/v2.2/films/top", "type": "TOP_250_BEST_FILMS", "pages": 5},
    "top100_popular": {"ru": "Топ-100 популярных фильмов", "api": "api1",
                       "path": "/v2.2/films/top", "type": "TOP_100_POPULAR_FILMS", "pages": 2},
    "top250_series": {"ru": "Топ-250 сериалов", "api": "api1",
                      "path": "/v2.2/films/top", "type": "TOP_250_TV_SERIES", "pages": 5},
    "premieres": {"ru": "Кинопремьеры по месяцам", "api": "api1",
                  "path": "/v2.2/films/premieres", "type": None, "pages": 12},
    "releases": {"ru": "Цифровые релизы по месяцам", "api": "api1",
                 "path": "/v2.2/films/releases", "type": None, "pages": 12},
    "years": {"ru": "По годам, по популярности", "api": "api1",
              "path": "/v2.2/films", "type": None, "pages": 10},
    "urls": {"ru": "Ссылки / ID Кинопоиска", "api": "api1",
             "path": "/v2.2/films/{id}", "type": None, "pages": 0},
}

_builder_state_cache: dict | None = None
_builder_task: asyncio.Task | None = None


async def _builder_read(db: AsyncSession) -> dict:
    global _builder_state_cache
    if _builder_state_cache is None:
        _builder_state_cache = await get_admin_state(db, "admin:builder", {
            "state": "idle", "source": "", "phase_text": "", "current": "—",
            "pages_done": 0, "items_added": 0, "queue_total": 0, "queue_left": 0,
            "auto_resume": False, "api_used": "api1", "urls": [], "logs": [],
        }) or {}
    return _builder_state_cache


async def _builder_save(db: AsyncSession) -> None:
    if _builder_state_cache is not None:
        await cache_set(db, "admin:builder", _builder_state_cache)


def _builder_log(line: str) -> None:
    if _builder_state_cache is None:
        return
    t = _now().strftime("%H:%M:%S")
    logs = _builder_state_cache.setdefault("logs", [])
    logs.append(f"{t}  {line}")
    del logs[:-250]


def _builder_work_plan(source: str, params: dict) -> list[tuple[str, dict]]:
    """Список «страниц работы»: (path, params) для провайдера."""
    spec = BUILDER_SOURCES[source]
    plan: list[tuple[str, dict]] = []
    # панель шлёт from_year/to_year (год сбора = to_year, как на старой версии)
    try:
        year = int(params.get("to_year") or params.get("year") or _now().year)
    except (TypeError, ValueError):
        year = _now().year
    if source == "urls":
        raw = str(params.get("urls") or "")
        ids = [x.strip().rstrip("/").split("/")[-1]
               for x in raw.replace("\n", ",").split(",") if x.strip()]
        ids = [i for i in ids if i.isdigit()][:500]
        return [(f"/v2.2/films/{i}", {}) for i in ids]
    if source in ("premieres", "releases"):
        for month in range(1, 13):
            plan.append((spec["path"], {"year": year, "month": month}))
        return plan
    if source == "years":
        from_ = int(params.get("from_year") or 1990)
        to = int(params.get("to_year") or _now().year)
        pages = max(1, min(int(params.get("pages") or spec["pages"]), 20))
        for page in range(1, pages + 1):
            plan.append((spec["path"], {
                "order": "RATING", "yearFrom": from_, "yearTo": to, "page": page}))
        return plan
    # top250 / top100
    for page in range(1, spec["pages"] + 1):
        plan.append((spec["path"], {"type": spec["type"], "page": page}))
    return plan


async def _builder_loop(source: str, params: dict) -> None:  # pragma: no cover
    """Фоновый прогон сборщика: страницы → upsert карточек в каталог."""
    from app.core.db import get_sessionmaker
    from app.providers.kinopoisk import KinopoiskProvider
    from app.services.kinopoisk_search import schedule_enrich, upsert_search_titles

    b = _builder_state_cache
    spec = BUILDER_SOURCES[source]
    work = _builder_work_plan(source, params)
    b.update(queue_total=len(work), queue_left=len(work), api_used=spec["api"],
             phase_text="Подготовка…")
    _builder_log(f"▸ старт: {spec['ru']} ({spec['api'].upper()})")
    _builder_log(f"в очереди: {len(work)} позиций · ключи: {spec['api']}/builder+site")
    sm = get_sessionmaker()
    async with sm() as db:
        await _builder_save(db)
        try:
            provider = KinopoiskProvider()
        except Exception as ex:  # noqa: BLE001
            b.update(state="idle", phase_text="")
            _builder_log(f"ключей нет — сбор невозможен: {ex}")
            await _builder_save(db)
            return
        idx = 0
        while idx < len(work):
            state = b.get("state")
            if state in ("idle", "quota"):
                break
            if state == "paused":
                await asyncio.sleep(1.5)
                continue
            path, qp = work[idx]
            try:
                data = await provider._request(path, qp)
            except ApiError as ex:
                if ex.code == "rate_limited":
                    b["state"] = "quota"
                    _builder_log("все ключи исчерпаны — сбор остановлен (лимит на сегодня)")
                    if b.get("auto_resume"):
                        _builder_log("автопродолжение включено: продолжится после сброса лимита")
                    break
                _builder_log(f"ошибка: {ex.message}")
                break
            except Exception as ex:  # noqa: BLE001
                _builder_log(f"сеть: {ex}")
                await asyncio.sleep(2)
                continue
            idx += 1
            rows = data.get("films") or data.get("items") or data.get("releases") \
                or ([data] if data.get("kinopoiskId") or data.get("filmId") else [])
            cards = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                card = KinopoiskProvider.normalize_film(row)
                if card.get("kinopoisk_id"):
                    cards.append(card)
            if cards:
                try:
                    _, created, new_cards = await upsert_search_titles(db, cards)
                    b["items_added"] += created
                    b["current"] = cards[0].get("name_ru") or "—"
                    _builder_log(f"страница {idx}: +{created} новых "
                                 f"({len(cards)} карточек)")
                    if new_cards:
                        schedule_enrich(new_cards)
                except Exception as ex:  # noqa: BLE001
                    _builder_log(f"БД: {ex}")
            else:
                _builder_log(f"страница {idx}: пусто")
            b["pages_done"] += 1
            b["queue_left"] = max(0, len(work) - idx)
            b["phase_text"] = f"Страница {idx} · {spec['ru']}"
            await _builder_save(db)
            await asyncio.sleep(1.2)  # бережём квоту
        if b.get("state") == "running":
            b.update(state="idle", phase_text="")
            _builder_log(f"прогон завершён: +{b['items_added']} тайтлов "
                         f"за {b['pages_done']} страниц")
        await _builder_save(db)


class BuilderStartIn(BaseModel):
    source: str
    params: dict = {}


@router.post("/builder/start")
async def panel_builder_start(data: BuilderStartIn, db: DbDep, admin: OwnerDep):
    global _builder_task
    if data.source not in BUILDER_SOURCES:
        raise ApiError("validation",
                       "источник не поддерживается (доступны: "
                       + ", ".join(BUILDER_SOURCES) + ")", 422)
    b = await _builder_read(db)
    if b.get("state") == "running":
        raise ApiError("conflict", "сборщик уже запущен", 409)
    b.update(state="running", source=data.source, pages_done=0, items_added=0,
             current="—", phase_text="Подготовка…", auto_resume=b.get("auto_resume", False))
    if data.params.get("auto_resume") is not None:
        b["auto_resume"] = bool(data.params.get("auto_resume"))
    b["logs"] = []
    await _builder_save(db)
    await _audit(db, admin["admin"], "Сборщик запущен",
                 BUILDER_SOURCES[data.source]["ru"], "")
    _builder_task = asyncio.create_task(_builder_loop(data.source, data.params or {}))
    return await _builder_status(db)


async def _builder_status(db: AsyncSession) -> dict:
    b = await _builder_read(db)
    return {k: b.get(k, "" if k not in ("pages_done", "items_added",
                                        "queue_total", "queue_left") else 0)
            for k in ("state", "source", "phase_text", "current", "pages_done",
                      "items_added", "queue_total", "queue_left", "auto_resume")} | {
        "source_ru": BUILDER_SOURCES.get(b.get("source") or "", {}).get("ru", b.get("source", "")),
        "logs": b.get("logs") or [],
        "titles": int(await db.scalar(select(func.count()).select_from(Title)) or 0),
    }


@router.get("/builder/status")
async def panel_builder_status(db: DbDep, _admin: OwnerDep):
    return await _builder_status(db)


@router.post("/builder/pause")
async def panel_builder_pause(db: DbDep, admin: OwnerDep):
    b = await _builder_read(db)
    if b.get("state") != "running":
        raise ApiError("conflict", "сборщик не запущен", 409)
    b["state"] = "paused"
    _builder_log("пауза — прогресс сохранён, продолжи кнопкой «Продолжить»")
    await _builder_save(db)
    await _audit(db, admin["admin"], "Сборщик: пауза", "", "")
    return await _builder_status(db)


@router.post("/builder/resume")
async def panel_builder_resume(db: DbDep, admin: OwnerDep):
    global _builder_task
    b = await _builder_read(db)
    if b.get("state") not in ("paused", "quota"):
        raise ApiError("conflict", "нечего продолжать", 409)
    if b.get("state") == "quota":
        from app.providers import kinopoisk as kp

        kp.reset_key_usage()
        _builder_log("ручное продолжение: дневные счётчики сброшены")
    b["state"] = "running"
    _builder_log("продолжаю сбор")
    await _builder_save(db)
    await _audit(db, admin["admin"], "Сборщик: продолжение", "", "")
    if _builder_task is None or _builder_task.done():
        _builder_task = asyncio.create_task(
            _builder_loop(b.get("source") or "top250_films", {}))
    return await _builder_status(db)


@router.post("/builder/stop")
async def panel_builder_stop(db: DbDep, admin: OwnerDep):
    b = await _builder_read(db)
    b.update(state="idle", phase_text="", current="—", queue_total=0, queue_left=0)
    _builder_log("стоп — прогон завершён вручную, очередь сброшена")
    await _builder_save(db)
    await _audit(db, admin["admin"], "Сборщик: стоп", "",
                 f"+{b['items_added']} тайтлов")
    return await _builder_status(db)


class BuilderAutoIn(BaseModel):
    enabled: bool


@router.post("/builder/auto-resume")
async def panel_builder_auto(data: BuilderAutoIn, db: DbDep, admin: OwnerDep):
    b = await _builder_read(db)
    b["auto_resume"] = bool(data.enabled)
    _builder_log("автопродолжение при сбросе лимита: ВКЛ" if data.enabled
                 else "автопродолжение при сбросе лимита: ВЫКЛ")
    await _builder_save(db)
    await _audit(db, admin["admin"], "Сборщик: автопродолжение",
                 "вкл" if data.enabled else "выкл", "")
    return await _builder_status(db)


# ---------- админы (staff) ----------

@router.get("/staff")
async def panel_staff(db: DbDep, _admin: OwnerDep):
    rows = (await db.scalars(
        select(User).where(User.role.in_(("admin", "moderator")))
        .order_by(User.id))).all()
    return {"items": [{
        "login": u.handle, "name": u.display_name or u.handle,
        "role": "owner" if u.role == "admin" else "moderator",
        "created": _date_iso(u.created_at),
        "pwd_masked": "•••• задан" if u.password_hash else "— не задан",
    } for u in rows]}


class StaffCreateIn(BaseModel):
    login: str
    name: str = ""
    role: str = "moderator"
    password: str = ""


@router.post("/staff")
async def panel_staff_create(data: StaffCreateIn, db: DbDep, admin: OwnerDep):
    login = (data.login or "").strip().lower()
    if not 3 <= len(login) <= 20 or not all(
            ch.isalnum() or ch in "_." for ch in login):
        raise ApiError("validation", "логин: 3–24 символа, латиница/цифры/._-", 422)
    if not login[0].isalpha():
        raise ApiError("validation", "логин должен начинаться с буквы", 422)
    if data.role not in ("owner", "moderator"):
        raise ApiError("validation", "роль: owner или moderator", 422)
    if await db.scalar(select(User).where(User.handle == login)):
        raise ApiError("conflict", "такой логин уже есть", 409)
    generated = not data.password
    pwd = data.password or f"Kv-{_rand(8)}"
    u = User(handle=login, display_name=(data.name or "").strip() or login,
             password_hash=hash_password(pwd),
             role="admin" if data.role == "owner" else "moderator",
             email=None)
    db.add(u)
    await db.commit()
    await _audit(db, admin["admin"], "Создан админ", login,
                 "владелец" if data.role == "owner" else "модератор")
    out = {"login": login}
    if generated:
        out["temp_password"] = pwd
    return out


class StaffUpdateIn(BaseModel):
    name: str | None = None
    role: str | None = None


@router.post("/staff/{login}/update")
async def panel_staff_update(login: str, data: StaffUpdateIn, db: DbDep, admin: OwnerDep):
    u = await db.scalar(select(User).where(User.handle == login.lower()))
    if u is None:
        raise ApiError("not_found", "админ не найден", 404)
    if data.role:
        if data.role not in ("owner", "moderator"):
            raise ApiError("validation", "роль: owner или moderator", 422)
        if u.role == "admin" and data.role != "owner":
            owners = int(await db.scalar(
                select(func.count()).select_from(User).where(User.role == "admin")) or 0)
            if owners <= 1:
                raise ApiError("forbidden", "нельзя разжаловать последнего владельца", 403)
        u.role = "admin" if data.role == "owner" else "moderator"
    if data.name:
        u.display_name = data.name.strip()
    await db.commit()
    await _audit(db, admin["admin"], "Изменён админ", u.handle,
                 f"роль → {u.role}" if data.role else "профиль")
    return {"ok": True}


@router.post("/staff/{login}/reset-password")
async def panel_staff_reset(login: str, db: DbDep, admin: OwnerDep):
    u = await db.scalar(select(User).where(User.handle == login.lower()))
    if u is None:
        raise ApiError("not_found", "админ не найден", 404)
    pwd = f"Kv-{_rand(8)}"
    u.password_hash = hash_password(pwd)
    await db.commit()
    await _audit(db, admin["admin"], "Сброшен пароль админа", u.handle,
                 "одноразовый пароль выдан")
    return {"temp_password": pwd}


@router.post("/staff/{login}/remove")
async def panel_staff_remove(login: str, db: DbDep, admin: OwnerDep):
    u = await db.scalar(select(User).where(User.handle == login.lower()))
    if u is None:
        raise ApiError("not_found", "админ не найден", 404)
    if admin.get("via") == "account" and u.handle == admin["admin"]:
        raise ApiError("forbidden", "нельзя удалить собственный аккаунт", 403)
    if u.role == "admin":
        owners = int(await db.scalar(
            select(func.count()).select_from(User).where(User.role == "admin")) or 0)
        if owners <= 1:
            raise ApiError("forbidden", "нельзя удалить последнего владельца", 403)
    await db.delete(u)
    await db.commit()
    await _audit(db, admin["admin"], "Удалён админ", login, "")
    return {"ok": True}
