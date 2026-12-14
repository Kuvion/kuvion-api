"""Админ-панель: управление внутренними данными kuvion-api.

Панель открывается по адресу /admin (одностраничный файл app/admin/index.html),
данные ходят в /api/v1/admin/* — всё в этом модуле.

Доступ (любой из двух способов):
  • ключ панели — заголовок X-Admin-Key: значение настройки admin_key
    (ADMIN_KEY в .env или "admin_key" в keys.json);
  • сайт-аккаунт с ролью admin — обычный Bearer-токен после входа
    (как у всех API сайта).

Если admin_key не задан, панель пускает только админ-аккаунтов сайта;
сделать аккаунт админом можно из самой панели после входа по ключу.

Что умеет: сводка (счётчики, кэш, провайдеры), тайтлы (поиск, правка всех
полей карточки, кадры/жанры/страны, ручная досборка Кинопоиска, удаление),
персоны, пользователи (роль/бан/plus), комментарии, подборки, кэш главной.
"""
import hmac
import json
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import DbDep, get_user_from_token
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.catalog import Country, ExternalId, Genre, Person, Title, TitleCountry, TitleGenre
from app.models.core import CacheEntry
from app.models.social import Collection, Comment
from app.models.users import Notification, User
from app.services.normalize import build_search_blob, normalize_title

router = APIRouter(prefix="/admin", tags=["admin"])

SITE_URL = "https://kuvion.github.io"


# ---------- доступ ----------

async def require_admin(request: Request, db: DbDep) -> dict:
    """Ключ панели (X-Admin-Key) ИЛИ Bearer-токен аккаунта с ролью admin."""
    cfg = get_settings()
    key = (request.headers.get("x-admin-key") or "").strip()
    if cfg.admin_key and key and hmac.compare_digest(
            key.encode("utf-8", "ignore"), cfg.admin_key.encode("utf-8", "ignore")):
        return {"via": "key"}
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        try:
            user = await get_user_from_token(db, request)
        except ApiError:
            user = None
        if user is not None and user.role == "admin":
            return {"via": "account", "user": user.handle}
    raise ApiError("unauthorized", "Нужен ключ админ-панели (X-Admin-Key) "
                                   "или вход аккаунтом с ролью admin", 401)


AdminDep = Annotated[dict, Depends(require_admin)]


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)) \
        .astimezone(timezone.utc).isoformat(timespec="seconds")


def _age_sec(dt: datetime | None) -> float | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())


# ---------- сводка ----------

@router.get("/stats")
async def admin_stats(db: DbDep, _admin: AdminDep):
    cfg = get_settings()
    counts: dict[str, int] = {}
    for name, model in (
        ("titles", Title), ("persons", Person), ("users", User),
        ("comments", Comment), ("collections", Collection),
        ("notifications", Notification),
    ):
        counts[name] = int(await db.scalar(
            select(func.count()).select_from(model)) or 0)

    entries = []
    for row in await db.scalars(select(CacheEntry)):
        payload = row.payload or {}
        try:
            size = len(json.dumps(payload, ensure_ascii=False))
        except (TypeError, ValueError):
            size = 0
        entries.append({
            "key": row.key,
            "ageSec": _age_sec(row.updated_at),
            "sizeKb": round(size / 1024, 1),
            "updated": _iso(row.updated_at),
        })
    entries.sort(key=lambda e: e["key"])

    return {
        "counts": counts,
        "cache": entries,
        "providers": {
            "kinopoisk": bool(cfg.kinopoisk_token),
            "kinopoiskBuilder": bool(cfg.kinopoisk_builder_token),
            "tmdb": bool(cfg.tmdb_token),
            "kodik": bool(cfg.kodik_token),
        },
        "kpExtras": {
            "enabled": cfg.kp_extras_enabled,
            "pageBudget": cfg.kp_extras_page_budget,
        },
        "modules": cfg.module_list,
        "siteUrl": SITE_URL,
        "adminKeySet": bool(cfg.admin_key),
    }


# ---------- тайтлы ----------

def _kp_of(t: Title) -> str | None:
    for e in (t.external or []):
        if e.source == "kinopoisk" and (e.value or "").strip():
            return e.value.strip()
    slug = (t.slug or "")
    if slug.startswith("kp:"):
        return slug.split(":", 1)[1]
    return None


def _title_row(t: Title) -> dict:
    return {
        "id": t.id, "slug": t.slug, "nameRu": t.name_ru, "nameOrig": t.name_orig,
        "year": t.year, "kind": t.kind, "rating": t.rating,
        "voteCount": t.vote_count, "popularity": t.popularity,
        "poster": t.poster_url, "isNew": t.is_new,
        "releaseStatus": t.release_status,
        "kp": _kp_of(t),
        "genres": [g.name_ru for g in t.genres],
    }


@router.get("/titles")
async def admin_titles(
    db: DbDep, _admin: AdminDep,
    q: str = "", kind: str = "", page: int = 1, limit: int = 40,
):
    limit = max(1, min(limit, 100))
    page = max(1, page)
    conds = []
    if q.strip():
        raw = f"%{q.strip()}%"
        # основной путь — поисковый блоб (нормализуется в Python, работает
        # с кириллицей на любой локали БД); ilike — фолбэк «как ввёл»
        nq = f"%{normalize_title(q.strip())}%"
        conds.append(or_(
            Title.search_blob.like(nq),
            Title.name_ru.ilike(raw),
            Title.name_orig.ilike(raw),
            Title.slug.ilike(raw),
        ))
    if kind in ("film", "serial", "anime", "cartoon"):
        conds.append(Title.kind == kind)
    base = select(Title).options(
        selectinload(Title.genres), selectinload(Title.external),
    ).where(*conds)
    total = int(await db.scalar(
        select(func.count()).select_from(base.subquery())) or 0)
    rows = await db.scalars(
        base.order_by(Title.id.desc()).offset((page - 1) * limit).limit(limit))
    return {
        "total": total, "page": page, "pages": max(1, -(-total // limit)),
        "items": [_title_row(t) for t in rows],
    }


@router.get("/titles/{title_id}")
async def admin_title_get(title_id: int, db: DbDep, _admin: AdminDep):
    t = await db.scalar(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries),
                 selectinload(Title.external), selectinload(Title.seasons),
                 selectinload(Title.roles))
        .where(Title.id == title_id))
    if t is None:
        raise ApiError("not_found", "Тайтл не найден", 404)
    extra = t.extra or {}
    return {
        **_title_row(t),
        "endYear": t.end_year, "description": t.description,
        "posterUrl": t.poster_url, "trailerUrl": t.trailer_url,
        "ageRating": t.age_rating, "durationMin": t.duration_min,
        "franchiseId": t.franchise_id,
        "seasonNumber": t.season_number,
        "timelineKind": t.timeline_kind,
        "wideUrls": t.wide_urls or [],
        "stills": t.stills or [],
        "countries": [c.name_ru for c in t.countries],
        "externalIds": [{"source": e.source, "value": e.value} for e in t.external],
        "seasonsCount": len(t.seasons or []),
        "rolesCount": len(t.roles or []),
        "kpExtras": extra.get("kp_extras") or {},
        "kpChronology": extra.get("kp_chronology") or [],
        "kpSimilars": extra.get("kp_similars") or [],
        "facts": extra.get("facts") or {},
        "siteUrl": f"{SITE_URL}/title/?id={t.id}",
    }


class TitlePatch(BaseModel):
    nameRu: str | None = None
    nameOrig: str | None = None
    year: int | None = None
    endYear: int | None = None
    kind: str | None = None
    releaseStatus: str | None = None
    ageRating: str | None = None
    durationMin: int | None = None
    rating: float | None = Field(default=None, ge=0, le=10)
    voteCount: int | None = Field(default=None, ge=0)
    popularity: int | None = Field(default=None, ge=0)
    isNew: bool | None = None
    description: str | None = None
    posterUrl: str | None = None
    trailerUrl: str | None = None
    wideUrls: list[str] | None = None
    stills: list[str] | None = None
    genres: list[str] | None = None
    countries: list[str] | None = None


async def _get_or_create_genre(db: AsyncSession, name: str) -> Genre:
    name = name.strip()
    key = normalize_title(name)[:60] or name.lower()
    g = await db.scalar(select(Genre).where(Genre.slug == key))
    if g is None:
        g = Genre(slug=key, name_ru=name, kind="title")
        db.add(g)
        await db.flush()
    return g


async def _get_or_create_country(db: AsyncSession, name: str) -> Country:
    name = name.strip()
    c = await db.scalar(select(Country).where(or_(
        Country.name_ru == name, func.lower(Country.name_ru) == name.lower())))
    if c is None:
        c = Country(name_ru=name)
        db.add(c)
        await db.flush()
    return c


@router.patch("/titles/{title_id}")
async def admin_title_patch(
    title_id: int, data: TitlePatch, db: DbDep, _admin: AdminDep,
):
    t = await db.scalar(select(Title).where(Title.id == title_id))
    if t is None:
        raise ApiError("not_found", "Тайтл не найден", 404)

    if data.kind is not None and data.kind not in ("film", "serial", "anime", "cartoon"):
        raise ApiError("validation", "kind: film | serial | anime | cartoon", 422)
    if data.releaseStatus is not None and data.releaseStatus not in ("ongoing", "done", "announced"):
        raise ApiError("validation", "releaseStatus: ongoing | done | announced", 422)

    names_changed = False
    fields = {
        "nameRu": "name_ru", "nameOrig": "name_orig", "year": "year",
        "endYear": "end_year", "kind": "kind", "releaseStatus": "release_status",
        "ageRating": "age_rating", "durationMin": "duration_min",
        "rating": "rating", "voteCount": "vote_count", "popularity": "popularity",
        "isNew": "is_new", "description": "description",
        "posterUrl": "poster_url", "trailerUrl": "trailer_url",
        "wideUrls": "wide_urls", "stills": "stills",
    }
    for api_name, column in fields.items():
        value = getattr(data, api_name)
        if value is None:
            continue
        setattr(t, column, value)
        if api_name in ("nameRu", "nameOrig"):
            names_changed = True
    if names_changed:
        t.search_blob = build_search_blob(t.name_ru, t.name_orig, alt=t.alt_names)

    if data.genres is not None:
        await db.execute(delete(TitleGenre).where(TitleGenre.title_id == t.id))
        seen_g: set[int] = set()
        for name in [g for g in data.genres if g.strip()][:20]:
            g = await _get_or_create_genre(db, name)
            if g.id not in seen_g:
                seen_g.add(g.id)
                db.add(TitleGenre(title_id=t.id, genre_id=g.id))
    if data.countries is not None:
        await db.execute(delete(TitleCountry).where(TitleCountry.title_id == t.id))
        seen_c: set[int] = set()
        for name in [c for c in data.countries if c.strip()][:20]:
            c = await _get_or_create_country(db, name)
            if c.id not in seen_c:
                seen_c.add(c.id)
                db.add(TitleCountry(title_id=t.id, country_id=c.id))

    await db.commit()
    return {"ok": True, "title": _title_row(t)}


@router.delete("/titles/{title_id}")
async def admin_title_delete(title_id: int, db: DbDep, _admin: AdminDep):
    t = await db.scalar(select(Title).where(Title.id == title_id))
    if t is None:
        raise ApiError("not_found", "Тайтл не найден", 404)
    await db.delete(t)
    await db.commit()
    return {"ok": True}


@router.post("/titles/{title_id}/enrich")
async def admin_title_enrich(title_id: int, db: DbDep, _admin: AdminDep):
    """Ручная досборка Кинопоиска (кадры/актёры/хронология/похожее) в фоне."""
    t = await db.scalar(select(Title).where(Title.id == title_id))
    if t is None:
        raise ApiError("not_found", "Тайтл не найден", 404)
    from app.services.kinopoisk_extras import ensure_title_extras_bg

    ensure_title_extras_bg(t.id)
    return {"ok": True, "started": True}


class TitleCreate(BaseModel):
    nameRu: str
    kind: str = "film"
    year: int | None = None
    kpId: str | None = None
    description: str | None = None
    posterUrl: str | None = None


@router.post("/titles")
async def admin_title_create(data: TitleCreate, db: DbDep, _admin: AdminDep):
    if not data.nameRu.strip():
        raise ApiError("validation", "nameRu обязателен", 422)
    if data.kind not in ("film", "serial", "anime", "cartoon"):
        raise ApiError("validation", "kind: film | serial | anime | cartoon", 422)
    kp = (data.kpId or "").strip()
    slug = f"kp:{kp}" if kp else None
    if slug is None:
        base = f"title:{normalize_title(data.nameRu)[:60]}:{data.year or ''}"
        slug = base
        n = 1
        while await db.scalar(select(Title).where(Title.slug == slug)):
            n += 1
            slug = f"{base}:{n}"
    # коллекции задаём явно: доступ к неинициализированному relationship
    # свежесозданного объекта уронит async-сессию (lazy load в sync-контексте)
    t = Title(
        slug=slug, kind=data.kind, name_ru=data.nameRu.strip(),
        year=data.year, description=data.description,
        poster_url=data.posterUrl,
        search_blob=build_search_blob(data.nameRu),
        external=[ExternalId(source="kinopoisk", value=kp)] if kp else [],
        genres=[],
    )
    db.add(t)
    await db.commit()
    return {"ok": True, "id": t.id, "title": _title_row(t)}


# ---------- персоны ----------

@router.get("/persons")
async def admin_persons(
    db: DbDep, _admin: AdminDep,
    q: str = "", page: int = 1, limit: int = 40,
):
    limit = max(1, min(limit, 100))
    page = max(1, page)
    conds = []
    if q.strip():
        raw = f"%{q.strip()}%"
        nq = f"%{normalize_title(q.strip())}%"   # см. поиск тайтлов выше
        conds.append(or_(
            Person.search_blob.like(nq),
            Person.name_ru.ilike(raw),
            Person.name_orig.ilike(raw),
        ))
    base = select(Person).where(*conds)
    total = int(await db.scalar(
        select(func.count()).select_from(base.subquery())) or 0)
    rows = await db.scalars(
        base.order_by(Person.id.desc()).offset((page - 1) * limit).limit(limit))
    return {
        "total": total, "page": page, "pages": max(1, -(-total // limit)),
        "items": [{
            "id": p.id, "slug": p.slug, "nameRu": p.name_ru,
            "nameOrig": p.name_orig, "kind": p.kind, "photo": p.photo_url,
            "hasDesc": bool(p.description),
            "kpStaffId": (p.extra or {}).get("kp_staff_id"),
        } for p in rows],
    }


class PersonPatch(BaseModel):
    nameRu: str | None = None
    nameOrig: str | None = None
    kind: str | None = None
    photoUrl: str | None = None
    description: str | None = None


@router.patch("/persons/{person_id}")
async def admin_person_patch(
    person_id: int, data: PersonPatch, db: DbDep, _admin: AdminDep,
):
    p = await db.get(Person, person_id)
    if p is None:
        raise ApiError("not_found", "Персона не найдена", 404)
    if data.nameRu is not None:
        p.name_ru = data.nameRu
    if data.nameOrig is not None:
        p.name_orig = data.nameOrig
    if data.nameRu is not None or data.nameOrig is not None:
        p.search_blob = build_search_blob(p.name_ru, p.name_orig)
    if data.kind is not None:
        if data.kind not in ("people", "seiyuu"):
            raise ApiError("validation", "kind: people | seiyuu", 422)
        p.kind = data.kind
    if data.photoUrl is not None:
        p.photo_url = data.photoUrl
    if data.description is not None:
        p.description = data.description
    await db.commit()
    return {"ok": True}


@router.delete("/persons/{person_id}")
async def admin_person_delete(person_id: int, db: DbDep, _admin: AdminDep):
    p = await db.get(Person, person_id)
    if p is None:
        raise ApiError("not_found", "Персона не найдена", 404)
    await db.delete(p)
    await db.commit()
    return {"ok": True}


# ---------- пользователи ----------

@router.get("/users")
async def admin_users(
    db: DbDep, _admin: AdminDep,
    q: str = "", page: int = 1, limit: int = 40,
):
    limit = max(1, min(limit, 100))
    page = max(1, page)
    conds = []
    if q.strip():
        needle = f"%{q.strip()}%"
        conds.append(or_(
            User.handle.ilike(needle), User.email.ilike(needle),
            User.display_name.ilike(needle),
        ))
    base = select(User).where(*conds)
    total = int(await db.scalar(
        select(func.count()).select_from(base.subquery())) or 0)
    rows = await db.scalars(
        base.order_by(User.id.desc()).offset((page - 1) * limit).limit(limit))
    return {
        "total": total, "page": page, "pages": max(1, -(-total // limit)),
        "items": [{
            "id": u.id, "handle": u.handle, "email": u.email,
            "displayName": u.display_name, "avatar": u.avatar_url,
            "role": u.role, "isBanned": u.is_banned,
            "plusUntil": _iso(u.plus_until), "created": _iso(u.created_at),
        } for u in rows],
    }


class UserPatch(BaseModel):
    role: str | None = None
    isBanned: bool | None = None
    plusUntil: str | None = None   # ISO-дата или null/"" — снять plus


@router.patch("/users/{user_id}")
async def admin_user_patch(user_id: int, data: UserPatch, db: DbDep, _admin: AdminDep):
    u = await db.get(User, user_id)
    if u is None:
        raise ApiError("not_found", "Пользователь не найден", 404)
    if data.role is not None:
        if data.role not in ("user", "admin"):
            raise ApiError("validation", "role: user | admin", 422)
        u.role = data.role
    if data.isBanned is not None:
        u.is_banned = data.isBanned
    if data.plusUntil is not None:
        text = data.plusUntil.strip()
        if not text:
            u.plus_until = None
        else:
            if "T" not in text:
                text += "T00:00:00"
            dt = datetime.fromisoformat(text)
            u.plus_until = dt.replace(tzinfo=timezone.utc) \
                if dt.tzinfo is None else dt.astimezone(timezone.utc)
    await db.commit()
    return {"ok": True}


@router.delete("/users/{user_id}")
async def admin_user_delete(user_id: int, db: DbDep, _admin: AdminDep):
    u = await db.get(User, user_id)
    if u is None:
        raise ApiError("not_found", "Пользователь не найден", 404)
    await db.delete(u)
    await db.commit()
    return {"ok": True}


# ---------- комментарии ----------

@router.get("/comments")
async def admin_comments(
    db: DbDep, _admin: AdminDep,
    page: int = 1, limit: int = 40,
):
    limit = max(1, min(limit, 100))
    page = max(1, page)
    base = select(Comment).where(Comment.is_deleted.is_not(True)) \
        .outerjoin(User, User.id == Comment.user_id)
    total = int(await db.scalar(
        select(func.count()).select_from(
            select(Comment).where(Comment.is_deleted.is_not(True)).subquery())) or 0)
    rows = await db.execute(
        base.add_columns(User.handle)
        .order_by(Comment.id.desc()).offset((page - 1) * limit).limit(limit))
    items = []
    for c, handle in rows:
        items.append({
            "id": c.id, "user": handle or f"#{c.user_id}",
            "kind": c.target_kind, "targetId": str(c.target_id),
            "body": c.body[:300], "spoiler": c.is_spoiler,
            "likes": c.likes, "created": _iso(c.created_at),
        })
    return {"total": total, "page": page, "items": items}


@router.delete("/comments/{comment_id}")
async def admin_comment_delete(comment_id: int, db: DbDep, _admin: AdminDep):
    c = await db.get(Comment, comment_id)
    if c is None:
        raise ApiError("not_found", "Комментарий не найден", 404)
    c.is_deleted = True   # мягкое удаление — как у сайта
    await db.commit()
    return {"ok": True}


# ---------- подборки ----------

@router.get("/collections")
async def admin_collections(db: DbDep, _admin: AdminDep, page: int = 1, limit: int = 40):
    limit = max(1, min(limit, 100))
    page = max(1, page)
    base = select(Collection).outerjoin(User, User.id == Collection.user_id)
    total = int(await db.scalar(
        select(func.count()).select_from(Collection)) or 0)
    rows = await db.execute(
        base.add_columns(User.handle)
        .order_by(Collection.id.desc()).offset((page - 1) * limit).limit(limit))
    return {
        "total": total, "page": page,
        "items": [{
            "id": c.id, "title": c.title, "user": handle or f"#{c.user_id}",
            "description": (c.description or "")[:120],
            "titles": len(c.items or []),
            "created": _iso(c.created_at),
        } for c, handle in rows],
    }


@router.delete("/collections/{collection_id}")
async def admin_collection_delete(collection_id: int, db: DbDep, _admin: AdminDep):
    c = await db.get(Collection, collection_id)
    if c is None:
        raise ApiError("not_found", "Подборка не найдена", 404)
    await db.delete(c)
    await db.commit()
    return {"ok": True}


# ---------- кэш главной ----------

@router.post("/home/invalidate")
async def admin_home_invalidate(db: DbDep, _admin: AdminDep):
    """Сбросить кэш главной — следующий запрос пересоберёт её."""
    from app.modules.spaces import HOME_CACHE_KEY

    await db.execute(delete(CacheEntry).where(CacheEntry.key == HOME_CACHE_KEY))
    await db.commit()
    return {"ok": True}


@router.post("/home/rebuild")
async def admin_home_rebuild(db: DbDep, _admin: AdminDep):
    """Пересобрать главную сейчас (и записать в кэш)."""
    from app.modules.spaces import _home_rebuild_locked, HOME_CACHE_KEY
    from app.services.cache import cache_age

    payload = await _home_rebuild_locked()
    age = await cache_age(db, HOME_CACHE_KEY)
    return {"ok": True, "hero": len(payload.get("hero") or []),
            "rows": {k: len(v) for k, v in (payload.get("rows") or {}).items()},
            "cacheAgeSec": age}
