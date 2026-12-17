"""Сборка API v1: роутеры активных модулей + системные эндпоинты."""
from fastapi import APIRouter

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.modules import load_modules

api = APIRouter(prefix="/api/v1")


@api.get("/health")
async def health():
    return {"status": "ok", "version": "0.1.0"}


@api.get("/config")
async def feature_config():
    """Фиче-флаги для фронта: что включено на бэкенде."""
    cfg = get_settings()
    return {
        "googleAuth": bool(cfg.google_client_id),
        "emailAuth": True,
        "payments": False,          # отключено до лучших времён
        "manga": "manga" in cfg.module_list,
        "modules": cfg.module_list,
    }


def include_modules() -> None:
    """Подключает роутеры модулей из MODULES (ядро + расширения)."""
    settings = get_settings()
    names = list(settings.module_list)
    # Админ-модуль (/api/v1/admin/*, панель /admin) включаем ВСЕГДА: у части
    # пользователей .env остался со старым списком MODULES (без «admin») —
    # тогда панель отвечает 404 при любом ключе и «не подключается».
    # Панель владельца не должна зависеть от устаревшего конфига.
    if "admin" not in names:
        names.append("admin")
    # История просмотров — базовая функция аккаунта (как mylist): включаем
    # всегда, даже если .env остался со старым списком MODULES без «history».
    if "history" not in names:
        names.append("history")
    for name, module in load_modules(names):
        router = getattr(module, "router", None)
        if router is not None:
            api.include_router(router)
