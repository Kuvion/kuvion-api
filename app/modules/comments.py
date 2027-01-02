"""Модуль comments (расширение): комментарии к тайтлам/манге/подборкам/персонам.

Формат как в демо-наборе фронта:
  {id, u (ник), plus, ts (часы назад), likes, text, spoil, replies:[...]}
Один уровень вложенности: parent_id — корневой комментарий.
"""
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbDep, OptionalUser
from app.core.errors import ApiError
from app.models.social import Comment, CommentLike, CommentReport
from app.models.users import Notification, User

router = APIRouter(tags=["comments"])

TARGET_KINDS = ("title", "manga", "collection", "person", "profile")
SORTS = ("new", "pop")


def comment_public(c: Comment, u: User | None, liked: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    hours = None
    if c.created_at:
        delta = now - c.created_at.replace(tzinfo=timezone.utc)
        hours = round(delta.total_seconds() / 3600, 1)
    plus = bool(u and u.plus_until and
                (u.plus_until if u.plus_until.tzinfo
                 else u.plus_until.replace(tzinfo=timezone.utc)) > now)
    return {
        "id": c.id,
        "u": u.handle if u else "удалён",
        "ava": u.avatar_url if u else None,
        "plus": plus,
        "ts": hours,
        "createdAt": c.created_at.isoformat() if c.created_at else None,
        "likes": c.likes,
        "liked": liked,
        "text": c.body if not c.is_deleted else "Комментарий удалён",
        "spoil": c.is_spoiler,
        "deleted": c.is_deleted,
        "mine": False,  # проставляется вызывающим кодом
        "replies": [],
    }


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    parent_id: int | None = None
    is_spoiler: bool = False


class ReportIn(BaseModel):
    reason: str = Field(pattern="^(spam|abuse|spoiler|other)$")
    note: str | None = Field(default=None, max_length=1000)


def notify_target_url(kind: str, target_id: int, comment_id: int) -> str:
    """Куда ведёт клик по уведомлению: страница цели + якорь на комментарий."""
    if kind == "title":
        return f"/title/?id={target_id}&cmt={comment_id}"
    if kind == "person":
        return f"/person/?id={target_id}"
    if kind == "manga":
        return "/manga/"
    if kind == "collection":
        return "/collections/"
    return "/profile/"


async def _notify(db, user_id: int, kind: str, title: str, body: str, url: str) -> None:
    db.add(Notification(user_id=user_id, kind=kind, title=title, body=body, url=url))


@router.post("/comments/{comment_id}/like")
async def like_comment(comment_id: int, user: CurrentUser, db: DbDep):
    c = await db.get(Comment, comment_id)
    if not c or c.is_deleted:
        raise ApiError("not_found", "Комментарий не найден", 404)
    existing = await db.get(CommentLike, {"user_id": user.id, "comment_id": comment_id})
    if existing:
        await db.delete(existing)
        c.likes = max(0, (c.likes or 0) - 1)
        liked = False
    else:
        db.add(CommentLike(user_id=user.id, comment_id=comment_id))
        c.likes = (c.likes or 0) + 1
        liked = True
        # лайк — событие для автора комментария (не себе)
        if c.user_id != user.id:
            await _notify(
                db, c.user_id, "like",
                "Новый лайк",
                f"{user.handle} оценил ваш комментарий",
                notify_target_url(c.target_kind, c.target_id, c.id),
            )
    await db.commit()
    return {"liked": liked, "likes": c.likes}


@router.post("/comments/{comment_id}/report")
async def report_comment(comment_id: int, data: ReportIn, user: CurrentUser, db: DbDep):
    c = await db.get(Comment, comment_id)
    if not c or c.is_deleted:
        raise ApiError("not_found", "Комментарий не найден", 404)
    db.add(CommentReport(comment_id=comment_id, user_id=user.id,
                         reason=data.reason, note=data.note))
    await db.commit()
    return {"ok": True}


@router.get("/comments/{kind}/{target_id}")
async def list_comments(kind: str, target_id: int, db: DbDep, user: OptionalUser,
                        sort: str = "new", page: int = 1, limit: int = 30):
    if kind not in TARGET_KINDS:
        raise ApiError("bad_target", f"Цель должна быть одной из: {', '.join(TARGET_KINDS)}", 422)
    conds = [Comment.target_kind == kind, Comment.target_id == target_id]
    roots = select(Comment).where(*conds, Comment.parent_id.is_(None))
    if sort == "pop":
        roots = roots.order_by(Comment.likes.desc(), Comment.created_at.desc())
    else:
        roots = roots.order_by(Comment.created_at.desc())
    root_rows = await db.scalars(roots.offset((page - 1) * limit).limit(limit))
    roots_list = list(root_rows)

    replies = await db.scalars(
        select(Comment).where(*conds, Comment.parent_id.is_not(None))
        .order_by(Comment.created_at.asc())
    )
    by_parent: dict[int, list] = {}
    for r in replies:
        by_parent.setdefault(r.parent_id, []).append(r)

    users = {u.id: u for u in await db.scalars(select(User))}
    liked_ids: set[int] = set()
    if user and roots_list:
        all_ids = [c.id for c in roots_list] + [r.id for v in by_parent.values() for r in v]
        likes = await db.scalars(
            select(CommentLike.comment_id).where(
                CommentLike.user_id == user.id, CommentLike.comment_id.in_(all_ids)
            )
        )
        liked_ids = set(likes)

    def build(c: Comment) -> dict:
        u = users.get(c.user_id)
        item = comment_public(c, u, liked=c.id in liked_ids)
        item["mine"] = bool(user and user.id == c.user_id)
        item["replies"] = [build(r) for r in by_parent.get(c.id, [])]
        return item

    return {"items": [build(c) for c in roots_list]}


@router.post("/comments/{kind}/{target_id}")
async def create_comment(kind: str, target_id: int, data: CommentIn,
                         user: CurrentUser, db: DbDep):
    if kind not in TARGET_KINDS:
        raise ApiError("bad_target", "Некорректная цель комментария", 422)
    parent = None
    if data.parent_id is not None:
        parent = await db.get(Comment, data.parent_id)
        if parent is None or parent.target_kind != kind or parent.target_id != target_id:
            raise ApiError("bad_parent", "Комментарий-родитель не найден", 404)
        if parent.parent_id is not None:
            data.parent_id = parent.parent_id  # вложенность только один уровень
    c = Comment(
        user_id=user.id, target_kind=kind, target_id=target_id,
        parent_id=data.parent_id, body=data.body.strip(), is_spoiler=data.is_spoiler,
        reply_to_user_id=parent.user_id if parent else None,
    )
    db.add(c)
    await db.flush()
    # ответ — событие для автора комментария-родителя (не себе)
    if parent and parent.user_id != user.id:
        snippet = (c.body[:80] + "…") if len(c.body) > 80 else c.body
        await _notify(
            db, parent.user_id, "reply",
            f"{user.handle} ответил вам",
            snippet,
            notify_target_url(kind, target_id, c.id),
        )
    item = comment_public(c, user)
    item["mine"] = True
    await db.commit()
    return item


@router.delete("/comments/{comment_id}")
async def delete_comment(comment_id: int, user: CurrentUser, db: DbDep):
    c = await db.get(Comment, comment_id)
    if not c or c.is_deleted:
        raise ApiError("not_found", "Комментарий не найден", 404)
    if c.user_id != user.id and user.role != "admin":
        raise ApiError("forbidden", "Можно удалять только свои комментарии", 403)
    c.is_deleted = True
    c.body = ""
    await db.commit()
    return {"ok": True}
