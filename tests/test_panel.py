"""Боевой слой /api/admin/* для панели владельца (репозиторий Kuvion/admin).

Вход по ключу панели, роли owner/moderator, сводка, пользователи, каталог,
расписание, ключи, настройки, бэкапы. Мини-приложение только с роутером panel.
Запуск: cd kuvion-api && python -m pytest tests/test_panel.py -q
"""
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-panel.db"
os.environ["SECRET_KEY"] = "test-secret"

import asyncio  # noqa: E402

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.core.errors import ApiError, api_error_handler  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models.users import User  # noqa: E402
from app.modules.catalog import router as catalog_router  # noqa: E402
from app.modules.panel import router as panel_router  # noqa: E402
from fastapi import APIRouter  # noqa: E402


async def run() -> None:
    from pathlib import Path
    # свой keys.json — тест не трогает настоящий файл ключей репозитория;
    # переменную восстанавливаем, чтобы не задевать другие тесты
    keys_file = Path("./test-panel-keys.json")
    keys_file.unlink(missing_ok=True)  # герметичный прогон
    old_keys_env = os.environ.get("KEYS_FILE")
    os.environ["KEYS_FILE"] = str(keys_file)
    os.environ["ADMIN_KEY"] = "panel-key-42"
    try:
        await _run()
    finally:
        keys_file.unlink(missing_ok=True)
        if old_keys_env is None:
            os.environ.pop("KEYS_FILE", None)
        else:
            os.environ["KEYS_FILE"] = old_keys_env


async def _run() -> None:
    get_settings.cache_clear()
    app = FastAPI()
    app.add_exception_handler(ApiError, api_error_handler)
    app.include_router(panel_router)
    # каталог — как на сайте (/api/v1/…), для проверки состава тайтла
    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(catalog_router)
    app.include_router(v1)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with get_engine().begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

        async with get_sessionmaker()() as db:
            db.add(User(handle="owner1", password_hash=hash_password("pw-owner"),
                        role="admin", email="o@x.io"))
            db.add(User(handle="mod1", password_hash=hash_password("pw-mod"),
                        role="moderator"))
            db.add(User(handle="plain", password_hash=hash_password("pw-user")))
            await db.commit()

        B = "http://test/api/admin"

        # ---------- вход ----------
        r = await client.post(f"{B}/login", json={"login": "x", "password": "нет"})
        assert r.status_code == 401
        # ключ панели: логин любой, пароль = ADMIN_KEY
        r = await client.post(f"{B}/login", json={"login": "admin",
                                                  "password": "panel-key-42"})
        assert r.status_code == 200, r.text
        key_tok = r.json()["token"]
        assert r.json()["role"] == "owner"
        # сайт-аккаунт админа
        r = await client.post(f"{B}/login", json={"login": "owner1",
                                                  "password": "pw-owner"})
        assert r.status_code == 200 and r.json()["role"] == "owner"
        # сайт-аккаунт модератора
        r = await client.post(f"{B}/login", json={"login": "mod1",
                                                  "password": "pw-mod"})
        assert r.status_code == 200 and r.json()["role"] == "moderator"
        mod_tok = r.json()["token"]
        # обычный пользователь не пускает
        r = await client.post(f"{B}/login", json={"login": "plain",
                                                  "password": "pw-user"})
        assert r.status_code == 403

        KEY = {"Authorization": f"Bearer {key_tok}"}
        MOD = {"Authorization": f"Bearer {mod_tok}"}

        # без ключа — 401
        r = await client.get(f"{B}/users")
        assert r.status_code == 401

        # ---------- сводка ----------
        r = await client.get(f"{B}/overview", headers=KEY)
        assert r.status_code == 200, r.text
        ov = r.json()
        assert ov["users"] == 3 and "regSeries" in ov and "usage" in ov

        # ---------- пользователи ----------
        r = await client.get(f"{B}/users", params={"query": "mod"}, headers=KEY)
        d = r.json()
        assert d["total"] == 1 and d["items"][0]["nick"] == "mod1"
        assert d["items"][0]["role"] == "moderator"
        uid = d["items"][0]["id"]

        r = await client.post(f"{B}/users/{uid}/ban", headers=KEY,
                              json={"reason": "тест", "days": 7})
        assert r.status_code == 200
        r = await client.get(f"{B}/users/{uid}", headers=KEY)
        assert r.json()["user"]["status"] == "banned"
        assert r.json()["user"]["banReason"] == "тест"
        r = await client.post(f"{B}/users/{uid}/unban", headers=KEY, json={})
        assert r.json()["ok"] is True

        # сброс пароля → временный пароль, вход им работает
        r = await client.post(f"{B}/users/{uid}/reset-password", headers=KEY, json={})
        temp = r.json()["temp_password"]
        r = await client.post(f"{B}/login", json={"login": "mod1", "password": temp})
        assert r.status_code == 200

        # владельца банить нельзя
        r = await client.get(f"{B}/users", params={"query": "owner1"}, headers=KEY)
        oid = r.json()["items"][0]["id"]
        r = await client.post(f"{B}/users/{oid}/ban", headers=KEY, json={})
        assert r.status_code == 403

        # ---------- каталог ----------
        r = await client.post(f"{B}/catalog/create", headers=KEY,
                              json={"title": "Тест", "year": 2024, "kpId": "42"})
        assert r.status_code == 200, r.text
        tid = r.json()["id"]
        r = await client.post(f"{B}/catalog/update", headers=KEY,
                              json={"id": tid, "fields": {"rating": 9.1,
                                                         "genres": ["Драма"]}})
        assert r.json()["ok"] is True
        r = await client.get(f"{B}/catalog/list", params={"query": "тест"}, headers=KEY)
        items = r.json()["items"]
        assert len(items) == 1 and items[0]["rating"] == 9.1
        assert items[0]["genres"] == ["Драма"] and items[0]["kpId"] == "42"

        # один тайтл: по внутреннему id, по kp-id и по слагу; редактор панели
        # больше не выгружает весь каталог
        r = await client.get(f"{B}/catalog/item", params={"id": tid}, headers=KEY)
        assert r.status_code == 200 and r.json()["id"] == tid
        assert r.json()["title"] == "Тест" and r.json()["rating"] == 9.1
        assert r.json()["castIds"] == []  # состав пока пуст
        r = await client.get(f"{B}/catalog/item", params={"id": "42"}, headers=KEY)
        assert r.status_code == 200 and r.json()["id"] == tid  # по kp-id
        r = await client.get(f"{B}/catalog/item", params={"id": "999999"},
                             headers=KEY)
        assert r.status_code == 404
        r = await client.get(f"{B}/catalog/item", params={"id": tid})
        assert r.status_code == 401  # без ключа не пускает

        # ---------- манга: один объект ----------
        r = await client.post(f"{B}/manga/create", headers=KEY,
                              json={"title": "Берсерк", "author": "Миура"})
        assert r.status_code == 200, r.text
        mid = r.json()["id"]
        r = await client.get(f"{B}/manga/item", params={"id": mid}, headers=KEY)
        assert r.status_code == 200 and r.json()["title"] == "Берсерк"
        r = await client.get(f"{B}/manga/item", params={"id": "zzz"}, headers=KEY)
        assert r.status_code == 404

        # ---------- персоны: один объект + известность + состав ----------
        r = await client.post(f"{B}/people/create", headers=KEY,
                              json={"name": "Миядзаки", "role": "director",
                                    "photo": "https://x/miyazaki.jpg"})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        r = await client.get(f"{B}/people/item", params={"id": pid}, headers=KEY)
        assert r.status_code == 200 and r.json()["name"] == "Миядзаки"
        assert r.json()["photo"] == "https://x/miyazaki.jpg"
        assert r.json()["knownFor"] == []
        r = await client.get(f"{B}/people/item", params={"id": "nope"}, headers=KEY)
        assert r.status_code == 404

        # персона в «известна по» → появляется в составе тайтла
        r = await client.post(f"{B}/people/update", headers=KEY,
                              json={"id": pid,
                                    "fields": {"knownFor": [tid],
                                               "photo": "https://x/m.jpg"}})
        assert r.json()["ok"] is True
        r = await client.get(f"{B}/people/item", params={"id": pid}, headers=KEY)
        assert r.json()["knownFor"] == [tid]
        r = await client.get(f"{B}/catalog/item", params={"id": tid}, headers=KEY)
        assert r.json()["castIds"] == [pid]

        # состав тайтла из редактора тайтла (castIds) тоже сохраняется
        r = await client.post(f"{B}/catalog/update", headers=KEY,
                              json={"id": tid,
                                    "fields": {"castIds": [pid],
                                               "kodikId": "video-777"}})
        assert r.json()["ok"] is True
        r = await client.get(f"{B}/catalog/item", params={"id": tid}, headers=KEY)
        assert r.json()["castIds"] == [pid]
        assert r.json()["kodikId"] == "video-777"
        # и виден сайтом в /api/v1/titles/{id}/people
        r = await client.get(f"/api/v1/titles/{tid}/people")
        assert r.status_code == 200
        assert any(p["id"] == int(pid) for p in r.json()["castPeople"])

        # ---------- расписание ----------
        r = await client.post(f"{B}/schedule/create", headers=KEY,
                              json={"title_id": tid, "season": 2, "episode": 7,
                                    "dow": 5, "time": "20:00"})
        assert r.status_code == 200
        r = await client.get(f"{B}/schedule", headers=KEY)
        assert any(i["titleId"] == tid and i["dow"] == 5
                   for i in r.json()["items"])

        # ---------- ключи ----------
        r = await client.get(f"{B}/keys/status", headers=KEY)
        assert r.status_code == 200 and "api1" in r.json()
        r = await client.post(f"{B}/keys/save", headers=KEY,
                              json={"kinopoisk_unofficial": {"site": ["k-1"]},
                                    "tmdb": "tmdb-key-12345678"})
        assert r.json()["added"] == 2, r.text
        r = await client.get(f"{B}/keys/status", headers=KEY)
        assert r.json()["api1"]["site"]["configured"] is True
        assert r.json()["tmdb_masked"].startswith("tmdb-")

        # ---------- настройки / журнал / бэкапы ----------
        r = await client.post(f"{B}/settings", headers=KEY,
                              json={"maintenance": {"on": True, "msg": "тест"}})
        assert r.json()["ok"] is True
        r = await client.get(f"{B}/settings", headers=KEY)
        assert r.json()["maintenance"]["on"] is True
        r = await client.get(f"{B}/audit", headers=KEY)
        assert any("Настройки" in i["action"] for i in r.json()["items"])
        r = await client.get(f"{B}/backups", headers=KEY)
        before = len(r.json()["items"])
        r = await client.post(f"{B}/backups/create", headers=KEY, json={})
        assert r.status_code == 200 and r.json()["name"].startswith("backup-")
        r = await client.get(f"{B}/backups", headers=KEY)
        assert len(r.json()["items"]) == before + 1

        # ---------- права: модератору закрыт owner-only ----------
        r = await client.get(f"{B}/staff", headers=MOD)
        assert r.status_code == 403
        r = await client.get(f"{B}/keys/status", headers=MOD)
        assert r.status_code == 403
        r = await client.get(f"{B}/users", headers=MOD)
        assert r.status_code == 200  # модератору можно

        # ---------- админы (staff) ----------
        r = await client.post(f"{B}/staff", headers=KEY,
                              json={"login": "mira2", "name": "Мира",
                                    "role": "moderator"})
        assert "temp_password" in r.json(), r.text
        r = await client.get(f"{B}/staff", headers=KEY)
        logins = [s["login"] for s in r.json()["items"]]
        assert {"owner1", "mod1", "mira2"} <= set(logins)

    await dispose()


def test_panel():
    """pytest-обёртка: слой панели владельца на SQLite."""
    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(run())
    print("OK")
