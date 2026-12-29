"""Kuvion API — точка входа.

Запуск: uvicorn app.main:app --host 0.0.0.0 --port 8000
Или через лаунчер: python scripts/launcher.py
"""
import asyncio
import inspect
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.api.v1 import api, include_modules
from app.core.config import get_settings
from app.core.db import create_all
from app.core.errors import ApiError, api_error_handler, unhandled_error_handler, validation_handler


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # v0.1: создаём таблицы при старте (после стабилизации схемы — Alembic)
    await create_all()

    # Windows/Proactor: когда клиент (браузер, Cloudflare edge) резко рвёт
    # соединение, asyncio-колбэк _call_connection_lost падает с
    # ConnectionAbortedError [WinError 10053]/ConnectionResetError и лог
    # заполняется трейсбеком. Это шум транспорта, а не ошибка приложения —
    # глушим именно его, остальные исключения идут обычным обработчиком.
    import sys

    if sys.platform == "win32":
        _loop = asyncio.get_running_loop()
        _default_handler = _loop.get_exception_handler()

        def _quiet_disconnects(loop, context):
            exc = context.get("exception")
            if isinstance(exc, (ConnectionAbortedError, ConnectionResetError)):
                return  # разрыв соединения клиентом — не наша проблема
            if _default_handler is not None:
                _default_handler(loop, context)
            else:
                loop.default_exception_handler(context)

        _loop.set_exception_handler(_quiet_disconnects)

    from app.modules.players import seed_player_sources

    await seed_player_sources()

    # каталог пуст + задан ключ TMDB → наполняем главную в фоне
    # (списки как в старой версии: тренды/популярное/топы/новинки/аниме).
    # Не блокирует запуск; при заполненном каталоге ничего не делает.
    tmdb_task = None
    try:
        from app.core.config import get_settings as _cfg

        if _cfg().tmdb_token:
            from app.services.tmdb_seed import seed_if_empty

            tmdb_task = asyncio.create_task(seed_if_empty())
    except Exception as _ex:  # noqa: BLE001 — сеялка не должна ронять старт
        print(f"[kuvion] TMDB-автозапуск пропущен: {_ex}", flush=True)

    # главная: прогреваем «сохранённый пул» (кэш раз в сутки, cache_entries);
    # после простоя/первого старта пересборка идёт в фоне — первый посетитель
    # не ждёт сборку
    warm_task = None
    try:
        from app.modules.spaces import warm_home_cache

        warm_task = asyncio.create_task(warm_home_cache())
    except Exception as _ex:  # noqa: BLE001 — прогрев не должен ронять старт
        print(f"[kuvion] прогрев главной пропущен: {_ex}", flush=True)

    # расписание: фоновая задача раз в сутки опрашивает AniLiberty и
    # сохраняет неделю (schedule_sync_hours). Страница расписания всегда
    # отвечает из БД мгновенно — первый посетитель после ночного
    # простоя не ждёт обращения к внешнему API
    sched_task = None
    try:
        from app.services.schedule import schedule_sync_loop

        sched_task = asyncio.create_task(schedule_sync_loop())
    except Exception as _ex:  # noqa: BLE001 — фон не должен ронять старт
        print(f"[kuvion] фоновая синхронизация расписания пропущена: {_ex}", flush=True)

    # автобэкапы админ-панели (политика daily/weekly — раздел «Бэкапы»)
    backup_task = None
    try:
        from app.modules.panel import backups_auto_loop

        backup_task = asyncio.create_task(backups_auto_loop())
    except Exception as _ex:  # noqa: BLE001 — бэкапы не должны ронять старт
        print(f"[kuvion] автобэкапы пропущены: {_ex}", flush=True)

    yield
    for task in (tmdb_task, warm_task, sched_task, backup_task):
        if task is not None and not task.done():
            task.cancel()

    # закрываем HTTP-клиенты внешних провайдеров, если они создавались
    from app.modules.players import close_providers

    await close_providers()

    # провайдер Кинопоиска (полноценный поиск) — тоже свой HTTP-клиент
    from app.services.kinopoisk_search import close_provider as close_kinopoisk

    await close_kinopoisk()

    # запасной клиент замеров CDN (hero_wide) — если создавался
    from app.services.hero_wide import close_probe_client

    await close_probe_client()


def create_app() -> FastAPI:
    cfg = get_settings()
    app = FastAPI(title="Kuvion API", version="0.1.0", lifespan=lifespan, docs_url="/api/docs")

    # allow_private_network: фронт лежит на публичном HTTPS (kuvion.github.io),
    # а локальный API — на http://127.0.0.1:8000. Chrome на такой запрос
    # присылает preflight с Access-Control-Request-Private-Network и без
    # разрешающего заголовка блокирует запрос (Private/Local Network Access).
    # starlette ≥0.50 параметр убрал (PNA уступил место Local Network
    # Access-разрешению в самом браузере) — включаем только если поддерживается.
    cors_kwargs = dict(
        allow_origins=cfg.cors_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if "allow_private_network" in inspect.signature(CORSMiddleware.__init__).parameters:
        cors_kwargs["allow_private_network"] = True
    # админ-панель на ПК (Kuvion/admin) может быть открыта с локального
    # сервера на любом порту — разрешаем localhost целиком
    if cfg.cors_local:
        cors_kwargs["allow_origin_regex"] = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    app.add_middleware(CORSMiddleware, **cors_kwargs)

    include_modules()
    app.include_router(api)
    # Боевой слой API админ-панели владельца (репозиторий Kuvion/admin,
    # контракт /api/admin/* — без версии). Живёт отдельно от /api/v1.
    from app.modules.panel import router as panel_router

    app.include_router(panel_router)

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    @app.get("/")
    async def root(_req: Request) -> JSONResponse:
        return JSONResponse({"name": "Kuvion API", "docs": "/api/docs", "health": "/api/v1/health"})

    # Админ-панель — одностраничный файл (app/admin/index.html), данные
    # ходят в /api/v1/admin/* (модуль app.modules.admin). Панель пускает по
    # ключу ADMIN_KEY (X-Admin-Key) или аккаунтом сайта с ролью admin.
    @app.get("/admin", include_in_schema=False)
    async def admin_panel() -> FileResponse:
        return FileResponse(Path(__file__).resolve().parent / "admin" / "index.html")

    return app


app = create_app()
