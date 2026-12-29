"""Карточка тайтла из Кинопоиска: кадры, актёры, хронология, похожее + карточка актёра.

Сеть не нужна: провайдер подменяется фейковым. Проверяется перенос
механизма старой версии (kp-details):
  • кадры (/v2.2/films/{id}/images) пишутся в titles.stills и приходят
    в пространство title; у тайтлов без STILL-кадров срабатывает
    фолбэк на WALLPAPER (у Токийского гуля и части аниме «кадры» на
    Кинопоиске лежат именно там);
  • актёры (/v1/staff) пишутся в persons/roles: карточки актёров несут
    внутренний id (по нему открывается страница актёра), режиссёры — в facts;
  • приквелы/сиквелы (/v2.1 sequels_and_prequels): связанные тайтлы
    ЗАПИСЫВАЮТСЯ в каталог, цепочка — в extra["kp_chronology"], хронология
    приходит в пространство title и /titles/{id}/chronology;
  • похожее (/v2.2 /films/{id}/similars): тайтлы записываются в БД,
    цепочка — в extra["kp_similars"], ряд приходит в пространство title
    и /titles/{id}/similar (фолбэк — ручной подбор из БД);
  • лёгкий /titles/{id}/preview — кадры для всплывающего превью;
  • маркеры в extra["kp_extras"]: второй заход не ходит в API;
  • карточка актёра (/v1/staff/{id}): факты, день рождения — лениво,
    один раз, дальше из БД.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-extras.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"
# изолируемся от api_keys.json/keys.json разработчика
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["API_KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")
os.environ["KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models.catalog import ExternalId, Person, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.providers.kinopoisk import KinopoiskProvider  # noqa: E402
from app.services import kinopoisk_search as kps  # noqa: E402


class FakeKP:
    """Провайдер с записанными ответами — кадры, актёры, хронология, актёр."""

    def __init__(self):
        self.calls = {"images": 0, "staff": 0, "sequels": 0, "similars": 0,
                      "film": 0, "person": 0}

    async def images(self, kp_id, img_type="STILL", page=1):
        self.calls["images"] += 1
        if str(kp_id) == "902":
            # сиквел: STILL пуст (как у части аниме на Кинопоиске),
            # кадры есть только среди обоев — проверяем фолбэк типов
            if img_type == "STILL":
                return {"total": 0, "items": []}
            if img_type == "WALLPAPER":
                return {"total": 1, "items": [
                    {"imageUrl": "https://img.kp/wp1.jpg",
                     "previewUrl": "https://img.kp/wp1p.jpg"}]}
            return {"total": 0, "items": []}
        return {"total": 2, "items": [
            {"imageUrl": "https://img.kp/still1.jpg", "previewUrl": "https://img.kp/still1p.jpg"},
            {"imageUrl": "https://img.kp/still2.jpg", "previewUrl": "https://img.kp/still2p.jpg"},
        ]}

    async def staff(self, kp_id):
        self.calls["staff"] += 1
        return [
            {"staffId": 630, "nameRu": "Тимоти Шаламе", "nameEn": "Timothee Chalamet",
             "posterUrl": "https://img.kp/shal.jpg", "professionKey": "ACTOR",
             "professionText": "Актер", "description": "Пол Атрейдес"},
            {"staffId": 631, "nameRu": "Дени Вильнёв", "nameEn": "Denis Villeneuve",
             "posterUrl": "https://img.kp/dir.jpg", "professionKey": "DIRECTOR",
             "professionText": "Режиссер", "description": ""},
        ]

    async def sequels(self, kp_id):
        self.calls["sequels"] += 1
        return [
            {"kinopoisk_id": "902", "name_ru": "Дюна: Часть вторая",
             "name_orig": "Dune: Part Two", "poster": "https://img.kp/902.jpg",
             "relation": "SEQUEL"},
            {"kinopoisk_id": "903", "name_ru": "Дюна: Часть третья",
             "name_orig": None, "poster": "https://img.kp/903.jpg",
             "relation": "SEQUEL"},
        ]

    async def similars(self, kp_id):
        self.calls["similars"] += 1
        return {"total": 2, "items": [
            {"filmId": 911, "nameRu": "Звёздные войны", "nameEn": "Star Wars",
             "nameOriginal": "Star Wars", "posterUrl": "https://img.kp/911.jpg",
             "posterUrlPreview": "https://img.kp/911p.jpg", "relationType": "SIMILAR"},
            {"filmId": 912, "nameRu": "Основание", "nameEn": "Foundation",
             "nameOriginal": "Foundation", "posterUrl": "https://img.kp/912.jpg",
             "posterUrlPreview": "https://img.kp/912p.jpg", "relationType": "SIMILAR"},
        ]}

    async def person(self, staff_id):
        self.calls["person"] += 1
        return {
            "staffId": staff_id, "nameRu": "Тимоти Шаламе",
            "nameEn": "Timothee Chalamet", "posterUrl": "https://img.kp/shal.jpg",
            "profession": "Актер", "birthDate": "1995-12-27T00:00:00.000Z",
            "birthPlace": [{"value": "Нью-Йорк"}, {"value": "США"}],
            "facts": ["Факт 1", "Факт 2"],
            "films": [
                {"filmId": 301, "nameRu": "Дюна", "nameEn": "Dune",
                 "rating": 8.0, "posterUrl": "https://img.kp/301.jpg",
                 "professionKey": "ACTOR", "description": "Paul Atreides"},
                {"filmId": 902, "nameRu": "Дюна: Часть вторая", "nameEn": "Dune: Part Two",
                 "rating": 8.1, "posterUrl": "https://img.kp/902.jpg",
                 "professionKey": "ACTOR"},
                {"filmId": 904, "nameRu": "Дюна: Часть четвёртая", "nameEn": "Dune: Part Four",
                 "rating": 7.0, "posterUrl": "https://img.kp/904.jpg",
                 "professionKey": "PRODUCER"},
            ],
        }

    async def film(self, kp_id):
        self.calls["film"] += 1
        try:
            kp = int(kp_id)
        except (TypeError, ValueError):
            kp = 0
        return {
            "kinopoiskId": kp, "nameRu": f"Полная карточка {kp}", "type": "FILM",
            "year": 2024, "description": "Полное описание из Кинопоиска",
            "genres": [{"genre": "драма"}], "countries": [{"country": "США"}],
            "ratingKinopoisk": 7.4, "posterUrl": f"https://img.kp/{kp}.jpg",
            "coverUrl": f"https://img.kp/{kp}-wide.jpg",
        }

    async def search_films(self, keyword, page=1):
        return []

    async def close(self):
        pass

    @staticmethod
    def normalize_film(f):
        return KinopoiskProvider.normalize_film(f)


async def _wait_enrich_done(timeout: float = 10.0) -> None:
    """Фоновая дозаправка сиквелов должна закончиться до конца теста."""
    for _ in range(int(timeout / 0.1)):
        await asyncio.sleep(0.1)
        if not kps._enriching:
            return


async def run():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            async with get_engine().begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)

            fake = FakeKP()
            kps._provider = fake
            kps._provider_failed = False
            try:
                # тайтл с ID Кинопоиска — как после поиска/kp-моста главной
                async with get_sessionmaker()() as db:
                    db.add(Title(slug="kp:301", kind="film", name_ru="Дюна",
                                 name_orig="Dune", year=2021, rating=8.0,
                                 vote_count=900, poster_url="https://img.kp/301.jpg",
                                 release_status="done"))
                    await db.flush()
                    db.add(ExternalId(title_id=(await db.scalar(
                        select(Title).where(Title.slug == "kp:301"))).id,
                        source="kinopoisk", value="301"))
                    # тайтл «старого формата» кадров для проверки перекачки v1→v2
                    db.add(Title(slug="kp:303", kind="film", name_ru="Старый формат",
                                 name_orig="Legacy Stills", year=2019, rating=7.0,
                                 vote_count=100, poster_url="https://img.kp/303.jpg",
                                 release_status="done"))
                    await db.flush()
                    db.add(ExternalId(title_id=(await db.scalar(
                        select(Title).where(Title.slug == "kp:303"))).id,
                        source="kinopoisk", value="303"))
                    await db.execute(delete(CacheEntry))
                    await db.commit()

                # ---------- 1) первый заход: всё собирается и пишется в БД ----------
                r = await client.get("/api/v1/spaces/title", params={"id": "kp:301"})
                assert r.status_code == 200, r.text
                d = r.json()

                # кадры: в stills — лёгкие ПРЕВЬЮ (previewUrl) — лента
                # «Кадры» и всплывающие панели больше не тормозят
                # на декодировании полных картинок; полные — в stillsFull
                # (лайтбокс), порядок списков совпадает
                assert d["stills"] == ["https://img.kp/still1p.jpg",
                                       "https://img.kp/still2p.jpg"], d["stills"]
                assert d["tp"]["stills"] == d["stills"]
                assert d["stillsFull"] == ["https://img.kp/still1.jpg",
                                            "https://img.kp/still2.jpg"]
                assert d["tp"]["stillsFull"] == d["stillsFull"]

                # актёры: внутренний id — по нему открывается страница актёра
                cast = d["castPeople"]
                assert cast, "актёры не собраны"
                assert cast[0]["name"] == "Тимоти Шаламе"
                assert cast[0]["role"] == "Пол Атрейдес"
                assert cast[0]["id"] and isinstance(cast[0]["id"], int)
                # режиссёр — не в ленте актёров, а в facts
                assert all(c["name"] != "Дени Вильнёв" for c in cast)

                # хронология: текущий + сиквелы, связанные тайтлы записаны в БД
                chrono = d["chronology"]
                assert len(chrono) == 3, chrono
                assert chrono[0]["current"] is True
                assert chrono[0]["t"]["title"] == "Дюна"
                assert [c["kind"] for c in chrono[1:]] == ["Сиквел", "Сиквел"]
                assert [c["t"]["title"] for c in chrono[1:]] == [
                    "Дюна: Часть вторая", "Дюна: Часть третья"]
                async with get_sessionmaker()() as db:
                    sequel = (await db.execute(
                        select(Title).where(Title.slug == "kp:902")
                    )).scalar_one_or_none()
                    assert sequel is not None, "сиквел не записан в БД"
                    assert (sequel.extra or {}).get("kp_search") is True
                    person = (await db.execute(
                        select(Person).where(Person.slug == "kp-person:630")
                    )).scalar_one_or_none()
                    assert person is not None, "актёр не записан в БД"
                    assert person.photo_url == "https://img.kp/shal.jpg"
                assert d["titles"], "родственные тайтлы не попали в словарь выдачи"

                # похожее — с Кинопоиска (similars), в порядке выдачи
                sims = d["similar"]
                assert [s["title"] for s in sims] == ["Звёздные войны", "Основание"], sims
                async with get_sessionmaker()() as db:
                    star = (await db.execute(
                        select(Title).where(Title.slug == "kp:911")
                    )).scalar_one_or_none()
                    assert star is not None, "похожий тайтл не записан в БД"
                    base = (await db.execute(
                        select(Title).where(Title.slug == "kp:301")
                    )).scalar_one()
                    assert (base.extra or {}).get("kp_similars") == ["911", "912"]

                # рейтинг: Кинопоиск первичен — 7.4 из /films/{id} перекрывает
                # внутренний 8.0 (раньше карточка показывала «0.0» при живом
                # рейтинге на Кинопоиске — замечание владельца)
                assert d["tp"]["rating"] == 7.4, d["tp"]["rating"]
                async with get_sessionmaker()() as db:
                    base = (await db.execute(
                        select(Title).where(Title.slug == "kp:301")
                    )).scalar_one()
                    assert (base.extra or {}).get("ratings", {}).get("kp") == 7.4
                    assert base.rating == 7.4
                    assert (base.extra or {}).get("kp_extras", {}).get("rating", {}).get("n") == 1

                # ---------- 2) маркеры: второй заход не ходит в API ----------
                # film() общий у рейтинга и фонового обогащения карточек
                # (902/903/911/912), поэтому его считаем отдельно (>= 1),
                # а перманентность маркера рейтинга — ассертом n == 1 выше
                r2 = await client.get("/api/v1/spaces/title", params={"id": "kp:301"})
                assert r2.status_code == 200, r2.text
                assert {k: fake.calls[k] for k in
                        ("images", "staff", "sequels", "similars", "person")} == \
                    {"images": 1, "staff": 1, "sequels": 1,
                     "similars": 1, "person": 0}, fake.calls
                assert fake.calls["film"] >= 1, fake.calls
                assert r2.json()["stills"] == d["stills"]

                # ---------- 3) REST-эндпоинты — те же данные ----------
                tid = int(d["tp"]["id"])
                r = await client.get(f"/api/v1/titles/{tid}/chronology")
                assert r.status_code == 200
                assert len(r.json()["items"]) == 3
                assert r.json()["items"][0]["current"] is True

                r = await client.get(f"/api/v1/titles/{tid}/people")
                assert r.status_code == 200
                assert r.json()["castPeople"][0]["name"] == "Тимоти Шаламе"
                assert r.json()["castPeople"][0]["id"]

                # похожее: REST-эндпоинт отдаёт цепочку Кинопоиска
                r = await client.get(f"/api/v1/titles/{tid}/similar")
                assert r.status_code == 200
                assert [s["title"] for s in r.json()["items"]] == \
                    ["Звёздные войны", "Основание"], r.text

                # лёгкое превью: кадры для всплывающей панели на карточках
                r = await client.get(f"/api/v1/titles/{tid}/preview")
                assert r.status_code == 200
                assert r.json()["stills"] == ["https://img.kp/still1p.jpg",
                                                "https://img.kp/still2p.jpg"]
                assert r.json()["id"] == tid

                # ---------- 4) фолбэк кадров: STILL пуст → WALLPAPER ----------
                r = await client.get("/api/v1/spaces/title", params={"id": "kp:902"})
                assert r.status_code == 200, r.text
                d902 = r.json()
                assert d902["stills"] == ["https://img.kp/wp1p.jpg"], d902["stills"]
                assert d902["tp"]["stillsFull"] == ["https://img.kp/wp1.jpg"]
                assert fake.calls["images"] == 3, fake.calls  # 301 STILL + 902 STILL и WALLPAPER

                # ---------- 4b) старый формат кадров (v1) перекачивается один раз ----------
                # до v2 в stills лежали ПОЛНЫЕ картинки: при первом заходе
                # кадры перекачиваются (превью + полные), повторный — из БД
                async with get_sessionmaker()() as db:
                    t303 = (await db.execute(
                        select(Title).where(Title.slug == "kp:303"))).scalar_one()
                    t303.stills = ["https://img.kp/old-full.jpg"]
                    t303.extra = {"kp_extras": {
                        "stills": {"ts": "2026-01-01T00:00:00+00:00", "n": 1},
                        "staff": {"ts": "2026-01-01T00:00:00+00:00", "n": 2},
                        "sequels": {"ts": "2026-01-01T00:00:00+00:00", "n": 0},
                        "similars": {"ts": "2026-01-01T00:00:00+00:00", "n": 0}}}
                    await db.commit()
                before = fake.calls["images"]
                r = await client.get("/api/v1/spaces/title", params={"id": "kp:303"})
                assert r.status_code == 200, r.text
                assert fake.calls["images"] == before + 1, fake.calls  # перекачали кадры
                d303 = r.json()
                assert d303["stills"] == ["https://img.kp/still1p.jpg",
                                            "https://img.kp/still2p.jpg"], d303["stills"]
                assert d303["stillsFull"] == ["https://img.kp/still1.jpg",
                                               "https://img.kp/still2.jpg"]
                r = await client.get("/api/v1/spaces/title", params={"id": "kp:303"})
                assert fake.calls["images"] == before + 1, fake.calls  # повторно — из БД

                # ---------- 5) карточка актёра: факты, день рождения ----------
                pid = cast[0]["id"]
                t301_id = (await client.get(
                    f"/api/v1/spaces/title", params={"id": "kp:301"})
                ).json()["tp"]["id"]
                r = await client.get("/api/v1/spaces/person", params={"id": pid, "mode": "people"})
                assert r.status_code == 200, r.text
                pn = r.json()["persons"]["people"]
                assert pn["name"] == "Тимоти Шаламе"
                assert pn["desc"] == "Факт 1\n\nФакт 2"
                assert pn["facts"] == ["Факт 1", "Факт 2"]
                assert any("27.12.1995" in m for m in pn["meta"]), pn["meta"]
                assert any("Нью-Йорк" in m for m in pn["meta"]), pn["meta"]
                # фильмография из карточки: все работы с рейтингами
                assert len(pn["film"]) == 3, pn["film"]
                # ...и разделы по типу работ: «Актёр» первым, роли — имена
                # персонажей (desc с Кинопоиска приоритетнее, роль из
                # состава тайтла — фолбэк, профессия — последний)
                groups = pn["filmGroups"]
                assert [g["label"] for g in groups] == ["Актёр", "Продюсер"], groups
                by_label = {g["label"]: g["film"] for g in groups}
                roles = {f["id"]: f["role"] for f in by_label["Актёр"]}
                assert roles.get(str(t301_id)) == "Paul Atreides", roles
                assert "Пол Атрейдес" in roles.values(), roles
                assert len(by_label["Продюсер"]) == 1, by_label
                assert by_label["Продюсер"][0]["role"] == "Продюсер", by_label

                # второй заход — описание и фильмография уже есть, в API не ходим
                await client.get("/api/v1/spaces/person", params={"id": pid, "mode": "people"})
                assert fake.calls["person"] == 1, fake.calls

                # ---------- 6) персона из старой базы: без kp_staff_id ----------
                # import_legacy до правки не сохранял связь с Кинопоиском:
                # страница такого актёра показывала только тайтлы, открытые
                # на сайте. ID восстанавливается по составу её тайтла —
                # staff-ответ содержит staffId по совпадению имени
                from app.models.catalog import Role
                async with get_sessionmaker()() as db:
                    t301 = (await db.execute(
                        select(Title).where(Title.slug == "kp:301"))).scalar_one()
                    legacy = Person(slug="kp631", name_ru="Дени Вильнёв",
                                    name_orig="Denis Villeneuve", kind="people",
                                    photo_url="https://img.kp/dir.jpg")
                    db.add(legacy)
                    await db.flush()
                    db.add(Role(title_id=t301.id, person_id=legacy.id,
                                is_character=False, character_role="Режиссёр",
                                position=99))
                    await db.commit()
                    legacy_id = legacy.id
                staff_calls = fake.calls["staff"]
                r = await client.get("/api/v1/spaces/person",
                                     params={"id": legacy_id, "mode": "people"})
                assert r.status_code == 200, r.text
                d = r.json()
                assert d["filmPending"] is False, d
                # staff_id восстановлен по составу kp:301 и фильмография собрана
                async with get_sessionmaker()() as db:
                    fixed = await db.get(Person, legacy_id)
                    assert (fixed.extra or {}).get("kp_staff_id") == "631", fixed.extra
                    assert len((fixed.extra or {}).get("kp_films") or []) == 3, fixed.extra
                # все работы Кинопоиска — в ленте (тайтл 301 уже в каталоге)
                film_ids = [f["id"] for f in d["persons"]["people"]["film"]]
                assert len(film_ids) == 3, film_ids
                assert fake.calls["staff"] == staff_calls + 1, fake.calls
                assert fake.calls["person"] == 2, fake.calls

                await _wait_enrich_done()
            finally:
                kps._provider = None
                kps._provider_failed = False
                kps._enriching.clear()

    print("KINOPOISK EXTRAS OK — все проверки прошли")


def test_kinopoisk_extras():
    """pytest-обёртка: кадры/актёры/хронология на SQLite."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-extras.db"):
        os.remove("test-extras.db")


if __name__ == "__main__":
    test_kinopoisk_extras()
