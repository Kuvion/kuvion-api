"""Расписание AniLiberty: парсеры (реальный формат API), сборка недели,
склейка с каталогом и слияние с сеткой страницы расписания.
Внешний API в тестах замокан — сеть не нужна.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-sched.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"

import httpx  # noqa: E402

import app.services.schedule as sched  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, ScheduleSlot, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402

from sqlalchemy import delete, select  # noqa: E402

# ---------- реальный формат строки /anime/schedule/week (проверен 2026-12-07) ----------

RAW_ROW = {
    "release": {
        "id": 8452,
        "type": {"value": "TV", "description": "ТВ"},
        "year": 2004,
        "name": {"main": "Блич", "english": "Bleach",
                 "alternative": "отбеливатель, белизна"},
        "alias": "bleach",
        "shikimori": {"id": 269, "url": "https://shikimori.io/animes/269",
                      "votes": 67229, "rating": 8.26},
        "mal": {"id": 269, "rating": 8.01},
        "rating": {"average": 9.63, "votes": 64},
        "poster": {"src": "/storage/p.jpg", "preview": "/storage/p.jpg"},
        "is_ongoing": False,
        "publish_day": {"value": 7, "description": "Воскресенье"},
        "description": "Описание Блича",
        "episodes_total": 366,
        "genres": [{"name": "Экшен"}, {"name": "Сёнэн"}],
    },
    "full_season_is_released": False,
    "published_release_episode": None,
    "next_release_episode_number": 361,
}


def test_day_index_all_shapes():
    assert sched._day_index({"value": 7, "description": "Воскресенье"}) == 6
    assert sched._day_index("monday") == 0
    assert sched._day_index("Понедельник".lower()) == 0
    assert sched._day_index(1) == 0          # ISO: 1=Пн
    assert sched._day_index({"id": 3}) == 2
    assert sched._day_index("мусор") is None


def test_time_of_extracts_hhmm():
    assert sched._time_of("18:30") == "18:30"
    assert sched._time_of("18:30:00") == "18:30"
    assert sched._time_of("2025-06-13T18:30:00Z") == "18:30"
    assert sched._time_of(None, "", "09:05") == "09:05"
    assert sched._time_of() == ""


def test_row_to_release_real_format():
    rel = sched._row_to_release(RAW_ROW)
    assert rel is not None
    assert rel["title"] == "Блич"
    assert rel["title_orig"] == "Bleach"
    assert rel["shikimori_id"] == "269"
    assert rel["next_episode"] == 361
    assert rel["rating"] == 9.63            # release.rating.average
    assert rel["season_done"] is False
    assert rel["poster"].startswith("https://aniliberty.top/")
    assert sched._is_final(rel) is False    # 361 < 366
    assert rel["genres"] == ["Экшен", "Сёнэн"]


def test_is_final_by_season_done_and_total():
    rel = sched._row_to_release({**RAW_ROW, "full_season_is_released": True})
    assert sched._is_final(rel) is True
    rel2 = sched._row_to_release(RAW_ROW)
    rel2["episodes_total"] = 361            # next == total
    assert sched._is_final(rel2) is True


def test_group_week_flat_list_with_publish_day():
    grouped = sched._group_week([RAW_ROW])  # плоский список, день внутри release
    assert grouped == {6: [RAW_ROW]}


def test_group_week_dict_by_day_keys():
    data = {"monday": [RAW_ROW], "sunday": [RAW_ROW]}
    grouped = sched._group_week(data)
    assert 0 in grouped and 6 in grouped


def test_week_from_rows_dedup_and_today():
    rows = [(6, RAW_ROW), (6, RAW_ROW)]      # дубль — остаётся один
    week = sched._week_from_rows(rows)
    assert len(week["days"]) == 7
    assert len(week["days"][6]["items"]) == 1
    assert any(d["isToday"] for d in week["days"])


def test_synthetic_card_shape():
    rel = sched._row_to_release(RAW_ROW)
    card = sched._synthetic_card(rel)
    assert card["id"] == "anilibria:8452"
    assert card["type"] == "Аниме" and card["kind"] == "anime"
    assert isinstance(card["rating"], float)
    assert card["_schedule"]["ep"] == 361
    task = sched.schedule_task_from_item({"card": card})
    assert task["t"]["id"] == "anilibria:8452"
    assert "_schedule" not in task["t"]
    assert task["ep"] == 361 and task["fin"] is False and task["src"] == "anilibria"


def test_schedule_task_without_card():
    assert sched.schedule_task_from_item({"card": None}) is None
    assert sched.schedule_task_from_item({}) is None


# ---------- интеграционно: слияние сетки страницы расписания ----------

async def _fake_week_rows():
    return [(6, RAW_ROW)]


async def run() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)

            sm = get_sessionmaker()
            async with sm() as db:
                aot = Title(slug="t:aot", kind="anime", name_ru="Атака титанов",
                            name_orig="Shingeki no Kyojin", year=2013,
                            rating=8.6, vote_count=1000)
                bleach = Title(slug="t:bleach", kind="anime", name_ru="Блич",
                               name_orig="Bleach", year=2004, rating=8.3,
                               vote_count=500)
                db.add(aot)
                db.add(bleach)
                await db.flush()
                # Блич в каталоге с тем же shikimori id, что и в расписании
                db.add(ExternalId(title_id=bleach.id, source="shikimori", value="269"))
                # локальный слот: Атака титанов, вторник (weekday 2), 22:30
                db.add(ScheduleSlot(title_id=aot.id, weekday=2, time="22:30",
                                    episode=12, is_final=False))
                await db.commit()

            # мокаем внешний API (неделя с Бличем в воскресенье)
            orig_fetch = sched._fetch_rows_with_days
            sched._fetch_rows_with_days = _fake_week_rows
            try:
                r = await client.get("/api/v1/spaces/schedule")
                assert r.status_code == 200, r.text
                d = r.json()
                assert len(d["grid"]) == 7
                # wd 0=Пн..6=Вс; слот вторника (weekday 2) → wd 1
                tue = d["grid"][1]
                assert tue["items"], "слот каталога не попал в сетку"
                assert tue["items"][0]["t"]["title"] == "Атака титанов"
                assert tue["items"][0]["time"] == "22:30"
                assert tue["items"][0]["ep"] == 12
                # Блич: нашёлся в каталоге по shikimori → наша карточка
                sun = d["grid"][6]
                assert sun["items"], "anilibria-строка не попала в сетку"
                ble = sun["items"][0]
                assert ble["t"]["title"] == "Блич"
                assert str(ble["t"]["id"]).isdigit(), "склейка с каталогом не сработала"
                assert ble["ep"] == 361, "поля расписания не наложены на нашу карточку"
                # обе карточки есть в titles-словаре (фронт ищет TITLES[id])
                assert str(ble["t"]["id"]) in d["titles"]

                # отдельный эндпоинт: формат старой версии
                r2 = await client.get("/api/v1/schedule/anilibria")
                assert r2.status_code == 200, r2.text
                w = r2.json()
                assert len(w["days"]) == 7 and w["days"][6]["items"]
                item = w["days"][6]["items"][0]
                assert item["matchedId"] is not None
                assert "_schedule" not in (item.get("card") or {})
            finally:
                sched._fetch_rows_with_days = orig_fetch

            # недоступность API: сетка не ломается, остаются локальные слоты
            async def _dead():
                return None
            sched._fetch_rows_with_days = _dead
            async with sm() as db:
                await db.execute(delete(CacheEntry).where(
                    CacheEntry.key == sched.CACHE_KEY))
                await db.commit()
            try:
                r3 = await client.get("/api/v1/spaces/schedule")
                assert r3.status_code == 200, r3.text
                d3 = r3.json()
                assert d3["grid"][1]["items"], "локальный слот пропал без anilibria"
                assert not d3["grid"][6]["items"]
            finally:
                sched._fetch_rows_with_days = orig_fetch

    print("SCHEDULE OK — все проверки прошли")


def test_schedule_integration():
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-sched.db"):
        os.remove("test-sched.db")


if __name__ == "__main__":
    test_schedule_integration()
