"""Вход в панель старым паролем админки + стабильный Google redirect_uri.

1. api_keys.json (старый формат) секция admin → password становится ключом
   панели ADMIN_KEY — владелец входит в новую панель паролем старой админки.
2. /auth/google/start отдаёт стабильный redirect_uri
   https://kuvion.github.io/api/auth/google/callback (не адрес туннеля:
   тот меняется при каждом запуске и в Google Console не регистрируется).
Запуск: cd kuvion-api && python -m pytest tests/test_auth_google.py -q
"""
import json
import os
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-auth-google.db"
os.environ["SECRET_KEY"] = "test-secret"

import asyncio  # noqa: E402

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine  # noqa: E402
from app.core.errors import ApiError, api_error_handler  # noqa: E402
from app.modules.auth import router as auth_router  # noqa: E402
from app.modules.panel import router as panel_router  # noqa: E402

OLD_ADMIN_PASSWORD = "werder-old-admin-pass"  # пароль старой админки


async def run() -> None:
    # герметичные файлы ключей: старый api_keys.json с admin+google,
    # keys.json пустой — как у владельца на ПК
    legacy = Path("./test-auth-legacy-keys.json")
    keys = Path("./test-auth-keys.json")
    legacy.write_text(json.dumps({
        "admin": {"password": OLD_ADMIN_PASSWORD, "secret": "ignored"},
        "google": {"client_id": "test-client-id",
                   "client_secret": "test-client-secret"},
    }), encoding="utf-8")
    keys.write_text("{}", encoding="utf-8")
    old = {k: os.environ.get(k) for k in ("API_KEYS_FILE", "KEYS_FILE",
                                          "ADMIN_KEY", "GOOGLE_CLIENT_ID")}
    os.environ["API_KEYS_FILE"] = str(legacy)
    os.environ["KEYS_FILE"] = str(keys)
    os.environ.pop("ADMIN_KEY", None)
    os.environ.pop("GOOGLE_CLIENT_ID", None)
    try:
        get_settings.cache_clear()
        cfg = get_settings()
        # 0) ключ панели подтянулся из старого api_keys.json
        assert cfg.admin_key == OLD_ADMIN_PASSWORD
        assert cfg.google_client_id == "test-client-id"

        app = FastAPI()
        app.add_exception_handler(ApiError, api_error_handler)
        app.include_router(auth_router, prefix="/api/v1")
        app.include_router(panel_router)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://test",
                                     follow_redirects=False) as client:
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)

            # 1) вход в панель СТАРЫМ паролем админки (логин любой)
            r = await client.post("/api/admin/login",
                                  json={"login": "danil",
                                        "password": OLD_ADMIN_PASSWORD})
            assert r.status_code == 200, r.text
            assert r.json()["role"] == "owner"
            # чужой пароль не пускает
            r = await client.post("/api/admin/login",
                                  json={"login": "danil", "password": "nope"})
            assert r.status_code == 401

            # 2) стабильный redirect_uri в Google-входе
            r = await client.get("/api/v1/auth/google/start")
            assert r.status_code == 200, r.text
            url = r.json()["url"]
            assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
            assert "client_id=test-client-id" in url
            assert ("redirect_uri=https%3A%2F%2Fkuvion.github.io"
                    "%2Fapi%2Fauth%2Fgoogle%2Fcallback") in url
            assert "response_type=code" in url
            assert "state=%2F" in url  # путь возврата закодирован

            # с redirect_to путь возврата летит в state
            r = await client.get("/api/v1/auth/google/start",
                                 params={"redirect_to": "/title/?id=6497"})
            url = r.json()["url"]
            assert "state=%2Ftitle%2F%3Fid%3D6497" in url
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        legacy.unlink(missing_ok=True)
        keys.unlink(missing_ok=True)
        get_settings.cache_clear()
    await dispose()


def test_auth_google():
    """pytest-обёртка: старый пароль админки + стабильный redirect_uri."""
    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(run())
    print("OK")
