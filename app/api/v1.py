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
    for name, module in load_modules(settings.module_list):
        router = getattr(module, "router", None)
        if router is not None:
            api.include_router(router)
