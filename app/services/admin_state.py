"""Состояние админ-панели в cache_entries (ключи admin:*).

Панель управления (репозиторий Kuvion/admin) хранит часть настроек не в
колонках, а в JSON-ключах кэша: настройки сайта, инвайт-коды, промо-коды
Kuvion+, журнал действий, история рассылок, статус сборщика. Отсюда их
читает и модуль auth (режим регистрации), и модуль panel (/api/admin/*).
"""
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.cache import cache_get, cache_set

# cache_get требует max_age — состояние панели бессмертно
FOREVER = 1e12

DEFAULT_SETTINGS: dict[str, Any] = {
    "site": {"name": "Kuvion", "url": "https://kuvion.github.io"},
    "maintenance": {"on": False, "msg": ""},
    "flags": {"comments": True, "manga": True, "plus": True,
              "registration": True, "schedule": True},
    "auto": {"auto_series": True, "auto_reply": True, "auto_plus": False},
}


async def get_admin_state(db: AsyncSession, key: str, default: Any) -> Any:
    """Прочитать ключ состояния панели (default — если нет/сломан)."""
    data = await cache_get(db, key, FOREVER)
    if data is None:
        return default
    return data


async def set_admin_state(db: AsyncSession, key: str, payload: Any) -> None:
    """Записать ключ состояния панели (merge по ключу cache_entries)."""
    if not isinstance(payload, dict):
        return
    await cache_set(db, key, payload)


async def get_site_settings(db: AsyncSession) -> dict:
    """Настройки сайта панели с дефолтами (глубокий merge верхнего уровня)."""
    data = await get_admin_state(db, "admin:settings", {}) or {}
    out: dict[str, Any] = {}
    for section, default in DEFAULT_SETTINGS.items():
        merged = dict(default)
        saved = data.get(section)
        if isinstance(saved, dict):
            merged.update(saved)
        out[section] = merged
    return out


async def registration_open(db: AsyncSession) -> tuple[bool, str]:
    """Можно ли создавать аккаунты: флаг в настройках + режим доступа."""
    settings = await get_site_settings(db)
    if not settings["flags"].get("registration", True):
        return False, "Регистрация временно закрыта"
    access = await get_admin_state(db, "admin:access", {}) or {}
    if access.get("mode") == "closed":
        return False, "Регистрация закрыта администратором"
    return True, ""
