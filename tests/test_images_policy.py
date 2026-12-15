"""Политика картинок: всё с Кинопоиска (решение владельца).

image.tmdb.org части посетителей не грузится — TMDB-картинки из каталога
убраны на трёх уровнях (см. app/services/images.py):
  • хелперы: is_tmdb_url / kp_poster_url / drop_tmdb_urls;
  • выдача: space_card не отдаёт TMDB-постер (None вместо битой ссылки)
    и убирает TMDB-фоны из wide/wideList;
  • миграция ensure_kinopoisk_images: постер в БД заменяется на
    стабильный адрес КП (kinopoiskapiunofficial.tech/images/posters/kp/
    {kp_id}.jpg), TMDB-фоны выпадают из wide_urls, кэш главной
    (spaces_home_v2) сбрасывается; идемпотентна;
  • слияние: _fill_existing — постер КП перезаписывает TMDB-заглушку,
    coverUrl КП идёт первым в wide, TMDB-фоны не остаются.
"""
import asyncio
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-images.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["API_KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")
os.environ["KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")

from sqlalchemy import delete, select  # noqa: E402

from app.core.db import (  # noqa: E402
    Base, dispose, ensure_kinopoisk_images, get_engine, get_sessionmaker,
)
from app.models.catalog import ExternalId, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.modules.spaces import space_card  # noqa: E402
from app.services.images import drop_tmdb_urls, is_tmdb_url, kp_poster_url  # noqa: E402
from app.services.kinopoisk_search import _fill_existing  # noqa: E402

TMDB_POSTER = "https://image.tmdb.org/t/p/w500/RMXG8myu1aGlNUsRjtxzmpdMK0.jpg"
TMDB_WIDE = "https://image.tmdb.org/t/p/w1280/RMXG8myu1aGlNUsRjtxzmpdMK0.jpg"
KP_POSTER = "https://kinopoiskapiunofficial.tech/images/posters/kp/6385370.jpg"
KP_COVER = "https://avatars.mds.yandex.net/get-kinopoisk-image/1.jpg"


async def run():
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    # ---------- хелперы ----------
    assert is_tmdb_url(TMDB_POSTER) and is_tmdb_url(TMDB_WIDE)
    assert not is_tmdb_url(KP_POSTER) and not is_tmdb_url(None) and not is_tmdb_url("")
    assert kp_poster_url("6385370") == KP_POSTER
    assert kp_poster_url(6385370) == KP_POSTER
    assert kp_poster_url("0") is None and kp_poster_url(None) is None
    assert kp_poster_url("abc") is None
    assert drop_tmdb_urls([KP_COVER, TMDB_WIDE, KP_COVER]) == [KP_COVER]
    assert drop_tmdb_urls(None) == [] and drop_tmdb_urls([]) == []

    # ---------- выдача: space_card ----------
    # карточки проверяем на «свежих» объектах (не в сессии): genres —
    # пустая коллекция без ленивой загрузки, как selectinload у вызовов
    t = Title(slug="kp:777", kind="film", name_ru="Тайтл с TMDB-картинками",
              poster_url=TMDB_POSTER,
              wide_urls=[TMDB_WIDE, KP_COVER], rating=7.0, release_status="done")
    card = space_card(t)
    assert card["poster"] is None, "TMDB-постер не должен отдаваться"
    assert card["wide"] == KP_COVER and card["wideList"] == [KP_COVER], card["wideList"]

    t2 = Title(slug="kp:778", kind="film", name_ru="Чистый тайтл",
               poster_url=KP_POSTER, wide_urls=[KP_COVER], rating=7.0,
               release_status="done")
    card2 = space_card(t2)
    assert card2["poster"] == KP_POSTER and card2["wide"] == KP_COVER

    # ---------- миграция данных ----------
    async with get_sessionmaker()() as db:
        db.add(t)
        db.add(t2)
        await db.flush()
        tid = t.id
        db.add(ExternalId(title_id=tid, source="kinopoisk", value="6385370"))
        db.add(CacheEntry(key="spaces_home_v2", payload={"hero": [{"poster": TMDB_POSTER}]}))
        await db.commit()

    replaced = await ensure_kinopoisk_images()
    assert replaced == 1, f"ожидалась замена 1 тайтла, заменено {replaced}"

    async with get_sessionmaker()() as db:
        t = await db.get(Title, tid)
        assert t.poster_url == KP_POSTER, t.poster_url
        assert t.wide_urls == [KP_COVER]
        # кэш главной сброшен
        home = (await db.execute(
            select(CacheEntry).where(CacheEntry.key == "spaces_home_v2")
        )).scalar_one_or_none()
        assert home is None, "кэш главной должен быть сброшен миграцией"
        # тайтл с чистыми картинками не тронут
        t2 = (await db.execute(select(Title).where(Title.slug == "kp:778"))).scalar_one()
        assert t2.poster_url == KP_POSTER

    # идемпотентность: второй запуск ничего не находит
    assert await ensure_kinopoisk_images() == 0

    # ---------- слияние: _fill_existing (карточка КП) ----------
    # relationships не трогает — можно на «свежем» объекте
    m = Title(slug="kp:779", kind="film", name_ru="Слияние с карточкой КП",
              poster_url=TMDB_POSTER, wide_urls=[TMDB_WIDE, KP_COVER],
              rating=7.0, release_status="done")
    _fill_existing(m, {"poster": "https://img.kp/full/779.jpg", "cover": KP_COVER})
    # постер КП перезаписал TMDB-заглушку; TMDB-фон из wide исчез
    assert m.poster_url == "https://img.kp/full/779.jpg", m.poster_url
    assert m.wide_urls == [KP_COVER], m.wide_urls

    # уже чистый постер КП не перезаписывается (консервативное слияние)
    _fill_existing(m, {"poster": "https://img.kp/other/779.jpg"})
    assert m.poster_url == "https://img.kp/full/779.jpg"

    # новая обложка КП встаёт первой, TMDB-фон не остаётся
    m.wide_urls = [KP_COVER, TMDB_WIDE]
    _fill_existing(m, {"cover": "https://img.kp/cover2.jpg"})
    assert m.wide_urls == ["https://img.kp/cover2.jpg", KP_COVER], m.wide_urls

    await asyncio.sleep(0)  # дать закрыться фоновым задачам, если есть
    print("IMAGES POLICY OK — все проверки прошли")


def test_images_policy():
    """pytest-обёртка: картинки каталога только с Кинопоиска."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-images.db"):
        os.remove("test-images.db")


if __name__ == "__main__":
    test_images_policy()
