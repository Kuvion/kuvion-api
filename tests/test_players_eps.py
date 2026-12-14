"""Переключение серий у Anilibria: карта серий в /players + season-fallback в resolve.

Anilibria-ссылка в title_players одна на весь релиз (season=NULL,
url = id релиза), поэтому:
  • GET /titles/{id}/players отдаёт у hls-источника seasons=[1] и
    episodes={"1": N} — число серий берётся у релиза (фейк-провайдер),
    даже если у тайтла нет своих Seasons;
  • POST /players/resolve принимает season/episode любой серии —
    fallback на сезон-NULL hls-строку, серию собирает провайдер;
  • у iframe-источников (kodik) fallback нет: чужой сезон — 404;
  • серии нет в релизе — честный 404, а не фейковый поток.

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
from app.models.catalog import Title  # noqa: E402
from app.models.players import TitlePlayer  # noqa: E402
import app.modules.players as players_mod  # noqa: E402


class FakeAnilibria:
    """Провайдер без сети: релиз 8452 с 25 сериями и hd-потоками."""

    name = "anilibria"
    calls = []

    async def release(self, alias):
        self.calls.append(("release", str(alias)))
        assert str(alias) == "8452"
        return {
            "id": 8452, "alias": "rel", "episodes_total": 25,
            "episodes": [
                {"number": i, "name": {}, "hls": {"hd": f"https://cdn.example/ep{i}.m3u8"}}
                for i in range(1, 26)
            ],
        }

    async def hls_for_episode(self, alias, episode, quality="hd"):
        rel = await self.release(alias)
        for ep in rel["episodes"]:
            if ep["number"] == episode:
                return ep["hls"].get(quality) or ep["hls"]["hd"]
        return None

    async def close(self):
        pass


async def seed() -> None:
    async with get_sessionmaker()() as db:
        t = Title(
            slug="kp:999001", kind="anime", name_ru="Релиз без сезонов",
            name_orig="Release", year=2024, release_status="ongoing",
            poster_url="https://example.com/p.jpg", description="Тест.",
        )
        db.add(t)
        await db.flush()
        # как в живой базе: одна ссылка на весь релиз Anilibria
        db.add(TitlePlayer(title_id=t.id, source_id="anilibria",
                           season=None, episode=None, kind="hls", url="8452"))
        # kodik: сезон-специфичная iframe-ссылка (только сезон 1)
        db.add(TitlePlayer(title_id=t.id, source_id="kodik",
                           season=1, episode=None, kind="iframe",
                           url="https://kodik.info/find-player?season=1"))
        await db.commit()


async def run() -> None:
    fake = FakeAnilibria()
    players_mod._providers["anilibria"] = fake
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with app.router.lifespan_context(app):
                from app.modules.players import seed_player_sources

                async with get_engine().begin() as conn:
                    await conn.run_sync(Base.metadata.drop_all)
                    await conn.run_sync(Base.metadata.create_all)
                await seed_player_sources()
                await seed()

                # тайтл с anilibria-ссылкой на релиз
                r = await client.get("/api/v1/titles/by-key/kp:999001")
                assert r.status_code == 200, r.text
                tid = r.json()["id"]

                # --- карта серий в списке плееров ---
                r = await client.get(f"/api/v1/titles/{tid}/players")
                assert r.status_code == 200, r.text
                srcs = {s["id"]: s for s in r.json()["items"]}
                assert "anilibria" in srcs, srcs
                ani = srcs["anilibria"]
                assert ani["kind"] == "hls" and ani["caps"]["eps"] is True, ani
                assert ani["seasons"] == [1], ani          # сезон синтезирован
                assert ani["episodes"] == {"1": 25}, ani   # число серий — у релиза
                assert ("release", "8452") in fake.calls

                # --- resolve: серия 7 первого сезона ---
                fake.calls.clear()
                r = await client.post("/api/v1/players/resolve", json={
                    "title_id": tid, "source": "anilibria", "season": 1, "episode": 7})
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["kind"] == "hls", body
                assert "ep7.m3u8" in body["url"], body   # серия 7 у провайдера

                # --- resolve: серия вне релиза — 404, не фейк ---
                r = await client.post("/api/v1/players/resolve", json={
                    "title_id": tid, "source": "anilibria", "season": 1, "episode": 99})
                assert r.status_code == 404, r.text

                # --- kodik: чужой сезон без fallback — 404 ---
                r = await client.post("/api/v1/players/resolve", json={
                    "title_id": tid, "source": "kodik", "season": 2, "episode": 1})
                assert r.status_code == 404, r.text

                # --- kodik: свой сезон — iframe как раньше ---
                r = await client.post("/api/v1/players/resolve", json={
                    "title_id": tid, "source": "kodik", "season": 1, "episode": 1})
                assert r.status_code == 200 and r.json()["kind"] == "iframe", r.text
    finally:
        players_mod._providers.pop("anilibria", None)


def test_players_eps():
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-smoke.db"):
        os.remove("test-smoke.db")
