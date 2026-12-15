"""Модуль mylist (расширение): «Мой список» — статусы, оценки, избранное.

PUT /mylist/{title_id} — точечные обновления: фронт присылает только те
поля, которые меняет ({status}, {fav}, {score}, …). Поля, которых нет в
запросе, не трогаем; score: null — осознанная очистка оценки. status:"" —
снять статус: строка удаляется, если в ней больше ничего не осталось
(нет избранного, оценки и прогресса).
"""
from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import desc, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep
from app.core.errors import ApiError
from app.models.catalog import Title
from app.models.social import STATUS_RU, STATUSES, ListStatus
from app.modules.catalog import KIND_RU, _rating, title_card

router = APIRouter(tags=["mylist"])


class StatusIn(BaseModel):
    status: str | None = None       # "" — снять статус; None/нет поля — не менять
    score: int | None = None        # 1..10; null — убрать оценку
    episodes: int | None = None     # сколько серий просмотрено
    fav: bool | None = None
    added: str | None = None        # YYYY-MM-DD (дата добавления, как в демо)


def row_public(row: ListStatus, t: Title) -> dict:
    total = sum(s.episode_count for s in t.seasons) if t.seasons else None
    return {
        "id": t.id, "title": t.name_ru, "year": t.year,
        "type": KIND_RU.get(t.kind, t.kind), "kind": t.kind,
        "poster": t.poster_url,
        "st": row.status, "stLabel": STATUS_RU.get(row.status, row.status),
        "ep": row.episodes_watched, "of": total or (1 if t.kind == "film" else None),
        "score": row.score, "added": row.added_at.isoformat() if row.added_at else None,
        "fav": row.favorite,
    }


@router.get("/mylist")
async def mylist(user: CurrentUser, db: DbDep, status: str = "", fav: bool | None = None,
                 page: int = 1, limit: int = 50):
    conds = [ListStatus.user_id == user.id, or_(
        # пустышек (без статуса/избранного/оценки) не показываем — их могли
        # оставить старые версии API
        ListStatus.status.is_not(None),
        ListStatus.favorite.is_(True),
        ListStatus.score.is_not(None),
    )]
    if status in STATUSES:
        conds.append(ListStatus.status == status)
    if fav:
        conds.append(ListStatus.favorite.is_(True))
    rows = await db.execute(
        select(ListStatus, Title)
        .join(Title, Title.id == ListStatus.title_id)
        .options(selectinload(Title.seasons), selectinload(Title.genres))
        .where(*conds)
        .order_by(desc(ListStatus.updated_at))
        .offset((page - 1) * limit).limit(limit)
    )
    return {"items": [row_public(r, t) for r, t in rows]}


@router.get("/mylist/summary")
async def summary(user: CurrentUser, db: DbDep):
    rows = await db.scalars(select(ListStatus).where(ListStatus.user_id == user.id))
    counts = {s: 0 for s in STATUSES}
    favs = 0
    for r in rows:
        if r.status in counts:
            counts[r.status] += 1
        if r.favorite:
            favs += 1
    return {"counts": counts, "favorites": favs, "labels": STATUS_RU}


@router.put("/mylist/{title_id}")
async def set_status(title_id: int, data: StatusIn, user: CurrentUser, db: DbDep):
    sent = data.model_fields_set   # какие поля реально пришли в запросе
    if data.status and data.status not in STATUSES:
        raise ApiError("bad_status", f"Статус должен быть одним из: {', '.join(STATUSES)}", 422)
    if data.score is not None and not (1 <= data.score <= 10):
        raise ApiError("bad_score", "Оценка — от 1 до 10", 422)
    if await db.get(Title, title_id) is None:
        raise ApiError("not_found", "Тайтл не найден", 404)

    row = await db.get(ListStatus, {"user_id": user.id, "title_id": title_id})
    # «снять статус» у тайтла, которого нет в списке, — просто ок
    only_clear = (
        data.status == ""
        and not data.fav
        and data.score is None
        and data.episodes is None
        and data.added is None
    )
    if only_clear and row is None:
        return {"ok": True, "cleared": True}

    if row is None:
        row = ListStatus(user_id=user.id, title_id=title_id,
                         status=data.status if data.status else None)
        db.add(row)
    if "status" in sent:
        row.status = data.status or None
    if "score" in sent:
        row.score = data.score
    if "episodes" in sent and data.episodes is not None:
        row.episodes_watched = data.episodes
    if "fav" in sent and data.fav is not None:
        row.favorite = data.fav
    if data.added is not None:
        try:
            row.added_at = date.fromisoformat(data.added)
        except ValueError:
            pass
    elif row.added_at is None:
        row.added_at = date.today()
    # строка опустела (нет статуса, оценки, избранного и прогресса) —
    # удаляем, чтобы список не копил пустышки
    if (row.status is None and row.score is None
            and not row.favorite and not row.episodes_watched):
        await db.delete(row)
        await db.commit()
        return {"ok": True, "cleared": True}
    await db.commit()
    t = await _title_with_seasons(db, title_id)
    return row_public(row, t)


async def _title_with_seasons(db, title_id: int) -> Title | None:
    return await db.scalar(
        select(Title).options(selectinload(Title.seasons), selectinload(Title.genres))
        .where(Title.id == title_id)
    )


@router.delete("/mylist/{title_id}")
async def remove(title_id: int, user: CurrentUser, db: DbDep):
    row = await db.get(ListStatus, {"user_id": user.id, "title_id": title_id})
    if row:
        await db.delete(row)
        await db.commit()
    return {"ok": True}
