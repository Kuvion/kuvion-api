"""Модуль manga (расширение, каркас): карточки манги и списки чтения.

Reader-API (страницы глав) подключим после выбора источника манги.
"""
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import desc, select

from app.api.deps import CurrentUser, DbDep
from app.core.errors import ApiError
from app.models.manga import (
    MANGA_KIND_RU, MANGA_STATUS_RU, MANGA_STATUSES, MangaChapter, MangaStatus, MangaTitle,
)

router = APIRouter(tags=["manga"])


def manga_card(m: MangaTitle) -> dict:
    return {
        "id": m.id, "title": m.name_ru, "orig": m.name_orig,
        "type": MANGA_KIND_RU.get(m.kind, m.kind), "kind": m.kind,
        "country": m.extra.get("country") if m.extra else None,
        "year": m.year, "end": m.end_year, "pub": m.pub_status,
        "chapters": m.chapters, "volumes": m.volumes, "cadence": m.cadence,
        "start": m.start_date.isoformat() if m.start_date else None,
        "lastDate": m.last_date.isoformat() if m.last_date else None,
        "author": m.author, "publisher": m.publisher, "magazine": m.magazine,
        "genres": (m.extra.get("genres") or []) if m.extra else [],
        "rating": m.rating, "age": m.age, "poster": m.poster_url,
        "pop": m.popularity, "desc": m.description,
    }


@router.get("/manga")
async def list_manga(db: DbDep, kind: str = "", q: str = "", sort: str = "pop",
                     page: int = 1, limit: int = 24):
    conds = []
    if kind in MANGA_KIND_RU:
        conds.append(MangaTitle.kind == kind)
    if q:
        like = f"%{q.lower()}%"
        from sqlalchemy import or_, func

        conds.append(or_(
            func.lower(MangaTitle.name_ru).like(like),
            func.lower(MangaTitle.name_orig or "").like(like),
        ))
    from sqlalchemy import asc

    order = {"pop": desc(MangaTitle.popularity), "new": desc(MangaTitle.created_at),
             "rating": desc(MangaTitle.rating), "alpha": asc(MangaTitle.name_ru)}.get(sort, desc(MangaTitle.popularity))
    stmt = select(MangaTitle).where(*conds) if conds else select(MangaTitle)
    rows = await db.scalars(stmt.order_by(order).offset((page - 1) * limit).limit(limit))
    return {"items": [manga_card(m) for m in rows]}


@router.get("/manga/{manga_id}")
async def get_manga(manga_id: int, db: DbDep):
    m = await db.get(MangaTitle, manga_id)
    if not m:
        raise ApiError("not_found", "Манга не найдена", 404)
    chapters = await db.scalars(
        select(MangaChapter).where(MangaChapter.manga_id == manga_id)
        .order_by(MangaChapter.number.desc()).limit(10)
    )
    data = manga_card(m)
    data["lastChapters"] = [{"n": ch.number, "name": ch.name, "date": ch.released_at.isoformat() if ch.released_at else None} for ch in chapters]
    return data


class MangaStatusIn(BaseModel):
    status: str
    score: int | None = None
    chapters_read: int | None = None
    fav: bool | None = None


@router.put("/manga/{manga_id}/status")
async def set_manga_status(manga_id: int, data: MangaStatusIn, user: CurrentUser, db: DbDep):
    if data.status not in MANGA_STATUSES:
        raise ApiError("bad_status", f"Статус: один из {', '.join(MANGA_STATUSES)}", 422)
    if await db.get(MangaTitle, manga_id) is None:
        raise ApiError("not_found", "Манга не найдена", 404)
    row = await db.get(MangaStatus, {"user_id": user.id, "manga_id": manga_id})
    if row is None:
        row = MangaStatus(user_id=user.id, manga_id=manga_id, status=data.status)
        db.add(row)
    row.status = data.status
    if data.score is not None:
        row.score = data.score
    if data.chapters_read is not None:
        row.chapters_read = data.chapters_read
    if data.fav is not None:
        row.favorite = data.fav
    await db.commit()
    return {"ok": True, "status": row.status, "label": MANGA_STATUS_RU.get(row.status)}


@router.get("/manga/my/list")
async def my_manga(user: CurrentUser, db: DbDep):
    rows = await db.execute(
        select(MangaStatus, MangaTitle)
        .join(MangaTitle, MangaTitle.id == MangaStatus.manga_id)
        .where(MangaStatus.user_id == user.id)
        .order_by(desc(MangaStatus.updated_at))
    )
    return {"items": [{
        **manga_card(m),
        "st": r.status, "stLabel": MANGA_STATUS_RU.get(r.status),
        "chaptersRead": r.chapters_read, "score": r.score, "fav": r.favorite,
    } for r, m in rows]}
