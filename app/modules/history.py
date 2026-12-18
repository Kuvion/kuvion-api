"""Модуль history: «История» — последние просмотренные тайтлы пользователя.

Таблица watch_history ведётся модулем players (PUT /players/progress —
когда пользователь начал смотреть) и живёт отдельно от
WatchProgress («Продолжить просмотр»): досмотренный до конца фильм из
«продолжить» уходит, а в истории остаётся. Лимит — watch_history_max
(~30 тайтлов на пользователя), при переполнении самые старые вытесняются.

    GET    /api/v1/history              — список (свежие первыми)
    DELETE /api/v1/history/{title_id}    — убрать один тайтл (крестик)
    DELETE /api/v1/history               — очистить историю целиком

Удаление из истории — «чистое»: вместе с записью истории убираем и
прогресс просмотра (WatchProgress), чтобы тайтл пропал и с ряда
«Продолжить просмотр» на главной (решение владельца: убрать из
истории — убрать отовсюду; обратное не симметрично — крестик на
карточке «Продолжить просмотр» историю не трогает).

Карточка в ответе — те же поля, что у poster-card фронта (каталог), плюс
watchedAt (когда смотрели) и progress («Сезон N Серия M · NN%», если
сохранился позиционный прогресс просмотра).
"""
from fastapi import APIRouter
from sqlalchemy import delete, desc, select
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, DbDep
from app.models.catalog import Title
from app.models.players import WatchProgress
from app.models.social import STATUS_RU, WatchHistory
from app.modules.catalog import KIND_RU, _rating
from app.services.images import drop_tmdb_urls, is_tmdb_url

router = APIRouter(tags=["history"])

HISTORY_LIMIT_MAX = 100  # жёсткий потолок limit — таблица и так ограничена ~30


@router.get("/history")
async def history_list(user: CurrentUser, db: DbDep, limit: int = 60):
    """История просмотров пользователя: [{карточка + watchedAt + progress}].

    Порядок — от самого свежего просмотра к старому. Требует входа:
    история хранится только в аккаунте (гость получает 401 и страницу
    «войдите, чтобы видеть историю»)."""
    rows = await db.execute(
        select(WatchHistory, Title)
        .join(Title, Title.id == WatchHistory.title_id)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(WatchHistory.user_id == user.id)
        .order_by(desc(WatchHistory.updated_at), desc(WatchHistory.title_id))
        .limit(max(1, min(limit, HISTORY_LIMIT_MAX)))
    )

    # прогресс просмотра — один запрос на все тайтлы выдачи
    prog_rows = await db.scalars(
        select(WatchProgress).where(WatchProgress.user_id == user.id)
    )
    prog_by_title = {p.title_id: p for p in prog_rows}

    items = []
    for row, t in rows:
        wide = drop_tmdb_urls(t.wide_urls)
        card = {
            "id": str(t.id),
            "title": t.name_ru,
            "alt": t.name_orig,
            "year": t.year,
            "type": KIND_RU.get(t.kind, t.kind),
            "kind": t.kind,
            "genres": [g.name_ru for g in t.genres],
            "country": [c.name_ru for c in t.countries],
            "rating": _rating(t) or 0,
            "poster": t.poster_url if not is_tmdb_url(t.poster_url) else None,
            "wide": wide[0] if wide else None,
            "shots": (t.stills or [])[:4],
            "isNew": t.is_new,
            "ongoing": t.release_status == "ongoing",
            "desc": t.description,
            "watchedAt": row.updated_at.isoformat() if row.updated_at else None,
        }
        prog = prog_by_title.get(t.id)
        if prog is not None:
            card["progress"] = {
                "season": prog.season, "ep": prog.episode,
                "voice": prog.voice,
                "pct": round(prog.position_pct or 0.0, 3),
            }
        else:
            card["progress"] = None
        items.append(card)
    return {"items": items, "labels": STATUS_RU}


@router.delete("/history/{title_id}")
async def history_remove(title_id: int, user: CurrentUser, db: DbDep):
    """Убрать тайтл из истории (крестик на карточке страницы «История»).

    Вместе с записью истории удаляем и прогресс просмотра — тайтл
    уходит и с ряда «Продолжить просмотр» на главной (не остаётся
    «удалил, а на главной он всё ещё висит»)."""
    row = await db.get(WatchHistory, {"user_id": user.id, "title_id": title_id})
    if row is not None:
        await db.delete(row)
    prog = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if prog is not None:
        await db.delete(prog)
    await db.commit()
    return {"ok": True}


@router.delete("/history")
async def history_clear(user: CurrentUser, db: DbDep):
    """Полная очистка истории пользователя («Очистить историю»).

    Прогресс просмотра («Продолжить просмотр» на главной) чистим
    тоже — страница истории и главная показывают одно и то же
    состояние: после очистки нигде не остаётся карточек."""
    await db.execute(delete(WatchHistory).where(WatchHistory.user_id == user.id))
    await db.execute(delete(WatchProgress).where(WatchProgress.user_id == user.id))
    await db.commit()
    return {"ok": True}
