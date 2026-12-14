"""Браузерный фолбэк Kinobox: данные для фронта в /players и в пространстве title.

Когда сервер не смог собрать список плееров агрегатора (зеркала молчат
с сети сервера — так бывает у половины тайтлов), фронт ходит к зеркалам
Kinobox напрямую из браузера — как старая версия сайта через kinobox.js.
Для этого ему нужно:
  • GET /titles/{id}/players — внешние ID тайтла (extIds.kinopoisk/imdb)
    в ответе ВСЕГДА, и метка kb: true у источников, собранных агрегатором;
  • если агрегатор ответил — его источники в списке с меткой kb,
    фронт тогда не ходит к зеркалам повторно;
  • если все зеркала молчали — items пуст, но extIds на месте: фронт
    сам спросит зеркала по ID Кинопоиска;
  • пространство title (spaces) — tp.kp / tp.imdb: карточка тайтла
    несёт ID Кинопоиска и без запроса плееров.

Сеть не нужна: провайдер подменяется фейком через players._providers.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-smoke.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"

import httpx  # noqa: E402

from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Title  # noqa: E402
import app.modules.players as players_mod  # noqa: E402

KP_ID = "81288"          # «Трансформеры» (2007) — есть у агрегатора
IMDB_ID = "tt0418279"


class FakeKinobox:
    """Провайдер без сети: два тайтла — один агрегатор знает, другой нет."""

    name = "kinobox"
    empty = False   # режим «все зеркала молчали»

    async def players_for(self, kinopoisk=None, imdb=None):
        if self.empty:
            return []      # имитация: зеркала не ответили серверу
        if (kinopoisk or "") == KP_ID:
            return [
                {"type": "Alloha", "iframeUrl": "https://alloha/example",
                 "translations": [{"id": 1, "name": "Дубляж",
                                   "quality": "BDRip",
                                   "iframeUrl": "https://alloha/example"}]},
                {"type": "Collaps", "iframeUrl": "https://collaps/example",
                 "translations": []},
            ]
        return []

    async def close(self):
        pass


async def seed() -> dict[int, int]:
    """Два тайтла: с ID Кинопоиска и с одним IMDb."""
    ids = {}
    async with get_sessionmaker()() as db:
        t1 = Title(slug=f"kp:{KP_ID}", kind="film", name_ru="Трансформеры",
                   name_orig="Transformers", year=2007, release_status="done",
                   poster_url="https://example.com/p.jpg", description="Тест.")
        t2 = Title(slug="title:Только:IMDb:film", kind="film",
                   name_ru="Только IMDb", name_orig="IMDb Only", year=2001,
                   release_status="done",
                   poster_url="https://example.com/q.jpg", description="Тест.")
        db.add_all([t1, t2])
        await db.flush()
        db.add(ExternalId(title_id=t1.id, source="kinopoisk", value=KP_ID))
        db.add(ExternalId(title_id=t1.id, source="imdb", value=IMDB_ID))
        db.add(ExternalId(title_id=t2.id, source="imdb", value="tt0000001"))
        await db.commit()
        ids = {"kp": t1.id, "imdb": t2.id}
    return ids


async def run() -> None:
    fake = FakeKinobox()
    players_mod._providers["kinobox"] = fake
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with app.router.lifespan_context(app):
                from app.modules.players import seed_player_sources

                async with get_engine().begin() as conn:
                    await conn.run_sync(Base.metadata.drop_all)
                    await conn.run_sync(Base.metadata.create_all)
                await seed_player_sources()
                ids = await seed()

                # --- агрегатор знает тайтл: источники с меткой kb + extIds ---
                r = await client.get(f"/api/v1/titles/{ids['kp']}/players")
                assert r.status_code == 200, r.text
                body = r.json()
                srcs = {s["id"]: s for s in body["items"]}
                assert "alloha" in srcs and "collaps" in srcs, srcs
                assert srcs["alloha"].get("kb") is True, srcs["alloha"]
                assert srcs["collaps"].get("kb") is True, srcs["collaps"]
                assert srcs["alloha"]["voices"] == ["Дубляж"], srcs["alloha"]
                # внешние ID — всегда, даже когда список непуст
                assert body["extIds"] == {"kinopoisk": KP_ID, "imdb": IMDB_ID}, body

                # --- все зеркала молчали: items пуст, но extIds на месте ---
                fake.empty = True
                r = await client.get(f"/api/v1/titles/{ids['kp']}/players")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["items"] == [], body
                assert body["extIds"]["kinopoisk"] == KP_ID, body
                fake.empty = False

                # --- тайтл только с IMDb: extIds без kinopoisk ---
                r = await client.get(f"/api/v1/titles/{ids['imdb']}/players")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["items"] == [], body          # фейк IMDb не знает
                assert body["extIds"] == {"imdb": "tt0000001"}, body

                # --- пространство title: tp.kp / tp.imdb в карточке ---
                r = await client.get(f"/api/v1/spaces/title?id={ids['kp']}")
                assert r.status_code == 200, r.text
                tp = (r.json().get("tp") or {})
                assert tp.get("kp") == KP_ID, tp
                assert tp.get("imdb") == IMDB_ID, tp
    finally:
        players_mod._providers.pop("kinobox", None)


def test_players_kinobox_fallback_data():
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")


def test_kinobox_provider_parallel_mirrors():
    """v7: зеркала опрашиваются ПАРАЛЛЕЛЬНО, побеждает первый непустой
    ответ — пустой ответ одного зеркала не перекрывает плееры другого.
    Сеть не нужна: _fetch подменяется фейком."""
    import time

    from app.providers.kinobox import KinoboxProvider

    mirrors = ["https://m1.example", "https://m2.example", "https://m3.example"]

    async def run():
        # --- m1 пуст (медленно), m2 отдаёт плееры, m3 недоступен ---
        p = KinoboxProvider()
        calls: list[str] = []

        async def fake_fetch(base, params):
            calls.append(base)
            if base == mirrors[0]:
                await asyncio.sleep(0.05)
                return []                      # пустой ответ живого зеркала
            if base == mirrors[1]:
                await asyncio.sleep(0.02)
                return [{"type": "Alloha", "iframeUrl": "https://x",
                         "translations": []}]
            raise RuntimeError("зеркало молчит")

        p._fetch = fake_fetch
        p._mirrors = lambda cfg: list(mirrors)
        out = await p.players_for(kinopoisk="123")
        assert [r["type"] for r in out] == ["Alloha"], out
        assert sorted(calls) == sorted(mirrors)  # опрошены ВСЕ зеркала

        # непустой список закэшен — повторный вызов без сети
        async def no_fetch(base, params):
            raise AssertionError("не должно быть запроса — кэш")

        p._fetch = no_fetch
        assert await p.players_for(kinopoisk="123") == out

        # --- все зеркала молчат → пустой список, не исключение,
        #     короткий кэш 60с (правда неизвестна — перепроверим) ---
        q = KinoboxProvider()

        async def dead_fetch(base, params):
            raise RuntimeError("down")

        q._fetch = dead_fetch
        q._mirrors = lambda cfg: list(mirrors)
        assert await q.players_for(kinopoisk="456") == []
        ttl_dead = q._cache[("kp", "456")][0] - time.monotonic()
        assert 40 < ttl_dead < 100, ttl_dead

        # --- все зеркала живы и пусты → честное «нет тайтла», 5 мин ---
        r = KinoboxProvider()

        async def empty_fetch(base, params):
            return []

        r._fetch = empty_fetch
        r._mirrors = lambda cfg: list(mirrors)
        assert await r.players_for(kinopoisk="789") == []
        ttl_empty = r._cache[("kp", "789")][0] - time.monotonic()
        assert 200 < ttl_empty < 400, ttl_empty

        await p.close()
        await q.close()
        await r.close()

    asyncio.run(run())
