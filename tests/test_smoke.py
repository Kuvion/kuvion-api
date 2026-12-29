"""Smoke-тест: приложение целиком на SQLite (dev-режим), без внешних сервисов.

Запуск: cd kuvion-api && python -m pytest tests/ -q   (или python tests/test_smoke.py)
"""
import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
os.environ["MODULES"] = "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["ADMIN_KEY"] = "smoke-admin-key"

import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Franchise, Genre, Title, TitleGenre, Season, Episode  # noqa: E402
from app.models.players import PlayerSource, TitlePlayer, Translation  # noqa: E402


async def seed_demo() -> None:
    """Атака титанов (аниме, сезон 1) + Kodik iframe + Anilibria HLS."""
    async with get_sessionmaker()() as db:
        fr = Franchise(name_ru="Атака титанов", name_orig="Shingeki no Kyojin")
        db.add(fr)
        await db.flush()

        g = Genre(slug="action", name_ru="Экшен", kind="title")
        db.add(g)
        await db.flush()

        t = Title(
            slug="kp:77044", kind="anime", name_ru="Атака титанов",
            name_orig="Shingeki no Kyojin", year=2013, release_status="done",
            rating=9.0, popularity=90, vote_count=90000,
            poster_url="https://example.com/poster.jpg",
            description="Человечество сражается за выживание за стенами.",
            franchise_id=fr.id, season_number=1, timeline_kind="Сезон 1", timeline_position=1,
            # похожее — ТОЛЬКО из extra["kp_similars"] (Кинопоиск): внутренний
            # фолбэк «топ того же типа» убран — без реальных похожих секция
            # на странице скрывается целиком
            extra={"ratings": {"primary": 9.0, "shikimori": 9.0, "kp": 7.7},
                   "kp_similars": ["1381125"]},
        )
        db.add(t)
        await db.flush()
        db.add(TitleGenre(title_id=t.id, genre_id=g.id))
        db.add(ExternalId(title_id=t.id, source="kinopoisk", value="77044"))
        db.add(ExternalId(title_id=t.id, source="shikimori", value="16498"))

        s = Season(title_id=t.id, number=1, year=2013, episode_count=2)
        db.add(s)
        await db.flush()
        db.add(Episode(season_id=s.id, number=1, name_ru="К падению Шиганшины"))
        db.add(Episode(season_id=s.id, number=2, name_ru="В тот день"))

        tr = Translation(source_id="kodik", ext_id="610", title="AniDUB", kind="voice")
        db.add(tr)
        await db.flush()
        db.add(TitlePlayer(
            title_id=t.id, source_id="kodik", season=1, episode=1,
            translation_id=tr.id, kind="iframe",
            url="https://kodik.info/find-player?anilibria=0",
        ))
        anilibria_hls = "https://yae.alibria.ru/hls/01/1080p/1/playlist.m3u8"
        db.add(TitlePlayer(title_id=t.id, source_id="anilibria", season=1, episode=1,
                           kind="hls", url=anilibria_hls))

        # ещё два тайтла: аниме без франшизы (для «похожего») и фильм
        jjk = Title(
            slug="kp:1381125", kind="anime", name_ru="Магическая битва",
            name_orig="Jujutsu Kaisen", year=2020, release_status="done",
            rating=8.2, popularity=70, vote_count=35000,
            poster_url="https://example.com/jjk.jpg",
            description="Школьник проглатывает палец Сукуны.",
        )
        db.add(jjk)
        await db.flush()
        db.add(TitleGenre(title_id=jjk.id, genre_id=g.id))
        db.add(ExternalId(title_id=jjk.id, source="kinopoisk", value="1381125"))
        db.add(ExternalId(title_id=jjk.id, source="shikimori", value="40748"))

        film = Title(
            slug="kp:258687", kind="film", name_ru="Интерстеллар",
            name_orig="Interstellar", year=2014, release_status="done",
            rating=8.6, popularity=60, vote_count=42000,
            poster_url="https://example.com/interstellar.jpg",
            description="Через червоточину — за новым домом.",
        )
        db.add(film)
        await db.flush()
        db.add(ExternalId(title_id=film.id, source="kinopoisk", value="258687"))
        await db.commit()


async def run() -> None:
    # при запуске под pytest env мог переписать другой тест-файл —
    # фиксируем ключ панели и сбрасываем кэш настроек
    os.environ["ADMIN_KEY"] = "smoke-admin-key"
    get_settings.cache_clear()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # lifespan
        async with app.router.lifespan_context(app):
            # чистый прогон: пересоздаём таблицы (после упавших запусков
            # остаются данные — UNIQUE-ограничения не должны ложно срабатывать)
            from app.core.db import Base
            from app.modules.players import seed_player_sources

            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            await seed_player_sources()
            await seed_demo()

            r = await client.get("/api/v1/health")
            assert r.status_code == 200, r.text

            # регистрация и вход
            r = await client.post("/api/v1/auth/register", json={
                "email": "danil@example.com", "password": "secret123", "handle": "danil"})
            assert r.status_code == 200, r.text
            tokens = r.json()
            auth = {"Authorization": f"Bearer {tokens['accessToken']}"}
            me = (await client.get("/api/v1/users/me", headers=auth)).json()
            assert me["handle"] == "danil", me

            # админ-панель: страница и API (ключ + 401 без ключа)
            r = await client.get("/admin")
            assert r.status_code == 200 and "Kuvion Admin" in r.text, r.text
            r = await client.get("/api/v1/admin/stats")
            assert r.status_code == 401, r.text
            r = await client.get("/api/v1/admin/stats",
                                 headers={"X-Admin-Key": "smoke-admin-key"})
            assert r.status_code == 200 and r.json()["counts"]["titles"] >= 3, r.text

            # каталог
            r = await client.get("/api/v1/titles", params={"kind": "anime"})
            assert r.status_code == 200 and len(r.json()["items"]) == 2, r.text
            card = next(c for c in r.json()["items"] if c["title"] == "Атака титанов")
            assert card["type"] == "Аниме" and card["genres"] == ["Экшен"], card

            # страница тайтла
            tid = card["id"]
            r = await client.get(f"/api/v1/titles/{tid}")
            assert r.status_code == 200
            full = r.json()
            assert full["externalIds"]["kp"] == "77044" and full["externalIds"]["shiki"] == "16498"

            # resolve по внешнему ID
            r = await client.get("/api/v1/titles/by-external/kinopoisk/77044")
            assert r.status_code == 200, r.text

            # поиск (в т.ч. по ID Кинопоиска)
            r = await client.get("/api/v1/search", params={"q": "77044"})
            assert r.json()["titles"]["count"] == 1, r.text
            r = await client.get("/api/v1/search", params={"q": "титан"})
            assert r.json()["titles"]["count"] == 1, r.text

            # хронология
            r = await client.get(f"/api/v1/titles/{tid}/chronology")
            assert r.status_code == 200 and r.json()["items"][0]["current"] is True

            # сезоны
            r = await client.get(f"/api/v1/titles/{tid}/seasons")
            assert [s["n"] for s in r.json()["items"]] == [1]
            assert r.json()["items"][0]["titles"][0].startswith("К падению")

            # плееры
            r = await client.get("/api/v1/players/sources")
            # kinobox — агрегатор, в реестре одиночных плееров его нет (32c1c62)
            assert [s["id"] for s in r.json()["items"]][:4] == [
                "alloha", "kodik", "anilibria", "veoveo"], r.text
            r = await client.get(f"/api/v1/titles/{tid}/players", headers=auth)
            srcs = {s["id"]: s for s in r.json()["items"]}
            assert "kodik" in srcs and "anilibria" in srcs, srcs
            assert "AniDUB" in srcs["kodik"]["voices"], srcs

            # Kinobox — агрегатор: его встроенные плееры и resolve по ним
            # приходят по сети (fbphdplay.top), в офлайн-тесте их нет;
            # офлайн-плееры (kodik iframe, anilibria HLS) — ниже

            # resolve: anilibria HLS — через наш прокси (CDN Anilibria
            # отдаёт 503 на чужой Origin, напрямую hls.js не скачает)
            r = await client.post("/api/v1/players/resolve", headers=auth, json={
                "title_id": tid, "source": "anilibria", "season": 1, "episode": 1})
            assert r.status_code == 200 and r.json()["kind"] == "hls", r.text
            assert "/players/hls.m3u8?url=" in r.json()["url"], r.text

            # прогресс
            r = await client.put(f"/api/v1/players/progress/{tid}", headers=auth, json={
                "source": "kodik", "season": 1, "episode": 2, "voice": "AniDUB", "pct": 0.78})
            assert r.status_code == 200
            r = await client.get(f"/api/v1/players/progress/{tid}", headers=auth)
            assert r.json()["ep"] == 2 and abs(r.json()["pct"] - 0.78) < 0.01

            # мой список
            r = await client.put(f"/api/v1/mylist/{tid}", headers=auth, json={
                "status": "watching", "score": 9, "episodes": 18})
            assert r.status_code == 200, r.text
            r = await client.get("/api/v1/mylist", headers=auth)
            assert r.json()["items"][0]["stLabel"] == "Смотрю"

            # комментарии
            r = await client.post(f"/api/v1/comments/title/{tid}", headers=auth, json={
                "body": "Пересматриваю третий раз — мурашки.", "is_spoiler": False})
            assert r.status_code == 200, r.text
            cid = r.json()["id"]
            r = await client.post(f"/api/v1/comments/title/{tid}", headers=auth, json={
                "body": "+1", "parent_id": cid})
            assert r.status_code == 200
            r = await client.post(f"/api/v1/comments/{cid}/like", headers=auth)
            assert r.json() == {"liked": True, "likes": 1}
            r = await client.get(f"/api/v1/comments/title/{tid}")
            data = r.json()["items"]
            assert len(data) == 1 and len(data[0]["replies"]) == 1, data

            # подборки
            r = await client.post("/api/v1/collections", headers=auth, json={
                "title": "Лучшее аниме", "is_public": True})
            assert r.status_code == 200
            coll_id = r.json()["id"]
            r = await client.post(f"/api/v1/collections/{coll_id}/items/{tid}", headers=auth)
            assert r.status_code == 200
            r = await client.get(f"/api/v1/collections/{coll_id}")
            assert r.json()["count"] == 1

            # конфиг: платежи отключены
            r = await client.get("/api/v1/config")
            assert r.json()["payments"] is False

            # ошибка — единый формат
            r = await client.get("/api/v1/titles/999999")
            assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"

            # ---------- spaces: контракт фронтенда (kuvion-data.js) ----------
            r = await client.get("/api/v1/spaces/home")
            assert r.status_code == 200, r.text
            home = r.json()
            assert home["status"]["watching"] == "Смотрю"
            assert home["titles"] and home["rows"]["trend"], home
            # ряды как в старой версии: топы по типам тоже есть
            assert home["rows"]["popular"][0]["title"] == "Интерстеллар", home["rows"]
            assert home["rows"]["top"][0]["title"] == "Интерстеллар", home["rows"]
            assert home["rows"]["anime"][0]["title"] == "Атака титанов", home["rows"]
            assert home["hero"] and home["hero"][0]["id"] == str(tid)

            # у авторизованного в home есть «продолжить просмотр»
            r = await client.get("/api/v1/spaces/home", headers=auth)
            assert r.status_code == 200 and r.json()["cont"], r.text
            assert r.json()["cont"][0]["t"]["id"] == str(tid)

            r = await client.get("/api/v1/spaces/catalog")
            assert str(tid) in r.json()["titles"], r.text
            assert r.json()["titles"][str(tid)]["type"] == "Аниме"

            r = await client.get("/api/v1/spaces/title", params={"id": f"kp:{77044}"},
                                 headers=auth)
            assert r.status_code == 200, r.text
            tp_space = r.json()
            assert tp_space["tp"]["id"] == str(tid)
            assert tp_space["tp"]["status"] == "watching"          # из mylist
            assert tp_space["tp"]["progress"]["ep"] == 2           # из watch_progress
            assert tp_space["chronology"][0]["current"] is True
            assert tp_space["seasons"][0]["titles"][0].startswith("К падению")
            assert tp_space["similar"], tp_space

            # resolve старым ключом (legacy-ссылки /t/kp:77044)
            r = await client.get("/api/v1/titles/by-key/kp:77044")
            assert r.status_code == 200 and r.json()["id"] == tid, r.text

            # манга-пространство: пустое, но с подписями статусов чтения
            r = await client.get("/api/v1/spaces/manga")
            assert r.status_code == 200 and r.json()["status"]["watching"] == "Читаю"

    print("SMOKE OK — все проверки прошли")


if __name__ == "__main__":
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")


def test_smoke():
    """pytest-обёртка: полный прогон сценариев API на SQLite."""
    asyncio.run(run())
    # engine держит файл SQLite открытым — на Windows без dispose
    # os.remove падает с WinError 32
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")
