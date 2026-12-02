"""Модуль collections (расширение): подборки пользователей."""
from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep, OptionalUser
from app.core.errors import ApiError
from app.models.social import Collection, CollectionItem
from app.models.users import User
from app.modules.catalog import title_card

router = APIRouter(tags=["collections"])


def coll_public(c: Collection, author: User | None, count: int) -> dict:
    return {
        "id": c.id, "title": c.title, "desc": c.description,
        "author": author.handle if author else "?",
        "authorId": c.user_id, "cover": c.cover_url,
        "isPublic": c.is_public, "count": count,
        "createdAt": c.created_at.isoformat() if c.created_at else None,
        "updatedAt": c.updated_at.isoformat() if c.updated_at else None,
    }


class CollectionIn(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    cover_url: str | None = Field(default=None, max_length=2048)
    is_public: bool = True


class CollectionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    cover_url: str | None = None
    is_public: bool | None = None


async def _with_items(db, c: Collection) -> dict:
    from app.models.catalog import Title

    rows = await db.scalars(
        select(Title)
        .join(CollectionItem, CollectionItem.title_id == Title.id)
        .where(CollectionItem.collection_id == c.id)
        .order_by(CollectionItem.position)
        .options(selectinload(Title.genres))
    )
    data = coll_public(c, await db.get(User, c.user_id), 0)
    data["items"] = [title_card(t) for t in rows]
    data["count"] = len(data["items"])
    return data


@router.get("/collections")
async def list_collections(db: DbDep, user: OptionalUser, mine: bool = False, page: int = 1, limit: int = 24):
    conds = [Collection.is_public.is_(True)]
    if user:
        conds.append(or_(Collection.is_public.is_(True), Collection.user_id == user.id))
    if mine and user:
        conds = [Collection.user_id == user.id]
    rows = await db.scalars(
        select(Collection).where(*conds).order_by(Collection.updated_at.desc())
        .offset((page - 1) * limit).limit(limit)
    )
    out = []
    for c in rows:
        count = len(c.items) if c.items else 0
        out.append(coll_public(c, await db.get(User, c.user_id), count))
    return {"items": out}


@router.post("/collections")
async def create_collection(data: CollectionIn, user: CurrentUser, db: DbDep):
    c = Collection(user_id=user.id, title=data.title, description=data.description,
                   cover_url=data.cover_url, is_public=data.is_public)
    db.add(c)
    await db.flush()
    await db.commit()
    return coll_public(c, user, 0)


async def _own_collection(db, collection_id: int, user, edit: bool) -> Collection:
    c = await db.get(Collection, collection_id)
    if not c:
        raise ApiError("not_found", "Подборка не найдена", 404)
    if edit and c.user_id != user.id and user.role != "admin":
        raise ApiError("forbidden", "Это не ваша подборка", 403)
    if not edit and not c.is_public and c.user_id != user.id and user.role != "admin":
        raise ApiError("forbidden", "Подборка закрыта", 403)
    return c


@router.get("/collections/{collection_id}")
async def get_collection(collection_id: int, db: DbDep, user: OptionalUser):
    c = await _own_collection(db, collection_id, user, edit=False) if user else None
    if c is None:
        c = await db.get(Collection, collection_id)
        if not c or not c.is_public:
            raise ApiError("not_found", "Подборка не найдена", 404)
    return await _with_items(db, c)


@router.patch("/collections/{collection_id}")
async def patch_collection(collection_id: int, data: CollectionPatch, user: CurrentUser, db: DbDep):
    c = await _own_collection(db, collection_id, user, edit=True)
    if data.title is not None:
        c.title = data.title
    if data.description is not None:
        c.description = data.description
    if data.cover_url is not None:
        c.cover_url = data.cover_url
    if data.is_public is not None:
        c.is_public = data.is_public
    await db.commit()
    return coll_public(c, await db.get(User, c.user_id), len(c.items or []))


@router.delete("/collections/{collection_id}")
async def delete_collection(collection_id: int, user: CurrentUser, db: DbDep):
    c = await _own_collection(db, collection_id, user, edit=True)
    await db.delete(c)
    await db.commit()
    return {"ok": True}


@router.post("/collections/{collection_id}/items/{title_id}")
async def add_item(collection_id: int, title_id: int, user: CurrentUser, db: DbDep, note: str | None = None):
    c = await _own_collection(db, collection_id, user, edit=True)
    existing = await db.get(CollectionItem, {"collection_id": collection_id, "title_id": title_id})
    if existing:
        return {"ok": True, "already": True}
    pos = (await db.scalar(
        select(CollectionItem.position).where(CollectionItem.collection_id == collection_id)
        .order_by(CollectionItem.position.desc()).limit(1)
    ) or 0) + 1
    db.add(CollectionItem(collection_id=collection_id, title_id=title_id, position=pos, note=note))
    await db.commit()
    return {"ok": True, "position": pos}


@router.delete("/collections/{collection_id}/items/{title_id}")
async def remove_item(collection_id: int, title_id: int, user: CurrentUser, db: DbDep):
    await _own_collection(db, collection_id, user, edit=True)
    existing = await db.get(CollectionItem, {"collection_id": collection_id, "title_id": title_id})
    if existing:
        await db.delete(existing)
        await db.commit()
    return {"ok": True}
