"""Модуль plus (расширение): подписка Kuvion+. Платежи отключены до лучших
времен — модуль отдаёт тарифы и статус, оплата возвращает 501."""
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUser
from app.core.errors import ApiError

router = APIRouter(tags=["plus"])

# Тарифы как на фронте (страница /plus/). Платежи отключены.
PLANS = {
    "month": {"name": "Месяц", "per": 299, "total": 299, "note": "299 ₽ списывается ежемесячно"},
    "q": {"name": "3 месяца", "per": 269, "total": 807, "note": "807 ₽ раз в 3 месяца · −10%"},
    "year": {"name": "Год", "per": 199, "total": 2388, "note": "2 388 ₽ раз в год · −33%"},
}


@router.get("/plus/plans")
async def plans():
    return {"enabled": False, "plans": PLANS,
            "message": "Платежи временно отключены — подписка будет доступна позже"}


class PromoIn(BaseModel):
    code: str


@router.get("/plus/me")
async def my_plus(user: CurrentUser):
    active = bool(user.plus_until and user.plus_until > datetime.now(timezone.utc))
    return {"active": active, "until": user.plus_until.isoformat() if user.plus_until else None}


@router.post("/plus/buy")
async def buy(_plan: str, user: CurrentUser):  # noqa: ARG001
    raise ApiError("payments_disabled", "Платежи временно отключены", 501)


@router.post("/plus/promo")
async def promo(data: PromoIn, user: CurrentUser):  # noqa: ARG001
    raise ApiError("payments_disabled", "Промо-коды будут доступны позже", 501)
