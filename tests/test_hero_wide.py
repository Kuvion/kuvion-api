# -*- coding: utf-8 -*-
"""Hero «Сейчас в тренде»: гарантированно широкий кадр для слайда.

Сеть не нужна: замеры CDN подменяются фейковым клиентом (готовые
превью-байты), API Кинопоиска — фейковым провайдером. Проверяется:
  • хелперы ссылок CDN: соотношение из хвоста, вариант-превью, ключ;
  • квадратная обложка get-ott/…/orig отсеивается ЗАМЕРОМ, кадр
    (stills_full) становится wide[0], квадрат из wide_urls исчезает;
  • обложка с шириной в хвосте (…/1344x756) проходит без замера;
  • обои из extra["kp_wallpapers"] используются первыми;
  • когда широкого ничего нет — обои запрашиваются у Кинопоиска
    (в пределах бюджета), пишутся в extra и wide_urls;
  • сборка главной (_home_build): hero — сначала тайтлы с добытым
    широким кадром, порядок популярности внутри группы сохранён;
  • выключение настройкой ничего не ломает.
"""
import asyncio
import os
import struct

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test-hero-wide.db"
os.environ["MODULES"] = (
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin"
)
os.environ["SECRET_KEY"] = "test-secret"
_HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["API_KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")
os.environ["KEYS_FILE"] = os.path.join(_HERE, "_no_keys.json")

from sqlalchemy import delete  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import Base, dispose, get_engine, get_sessionmaker  # noqa: E402
from app.models.catalog import ExternalId, Title  # noqa: E402
from app.models.core import CacheEntry  # noqa: E402
from app.services.hero_wide import resolve_hero_wide  # noqa: E402
from app.services.images import (  # noqa: E402
    WIDE_MIN_RATIO, kp_cdn_variant, kp_image_key, kp_tail_ratio,
)

# ---------- ссылки с CDN Кинопоиска (взяты с живого сайта) ----------
SQUARE_COVER = (
    "https://cdnrrviubnyuntopbez5.svc.cdn.yandex.net/get-ott/12808873/"
    "6d9bd9a0-ca8f-47e5-8674-6884eda16fb5/orig")          # 2160x2160, квадрат
SQUARE_COVER_2 = (
    "https://cdnrrviubnyuntopbez5.svc.cdn.yandex.net/get-ott/17687051/"
    "1f16cbfe-aeac-4784-86e0-dedea2532ec6/orig")          # тоже квадрат
SQUARE_WALLPAPER = (
    "https://avatars.mds.yandex.net/get-ott/9999/"
    "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/orig")          # обои с кривого хоста
WIDE_COVER = (
    "https://avatars.mds.yandex.net/get-ott/2439731/"
    "2a00000197eabeb4011618a059f7b9a3b5ef/1344x756")      # 1.78 в хвосте
WIDE_STILL = (
    "https://avatars.mds.yandex.net/get-kinopoisk-image/10809116/"
    "e938934b-e081-4e56-ae50-17976a4c6393/orig")          # кадр 1400x807
WALLPAPER_1 = (
    "https://avatars.mds.yandex.net/get-kinopoisk-image/777/"
    "11111111-2222-3333-4444-555555555555/orig")           # обои


def _jpeg(w: int, h: int) -> bytes:
    """Минимальный JPEG с маркером SOF0 (без данных) — парсеру хватает."""
    return (b"\xff\xd8" + b"\xff\xc0" + struct.pack(">H", 11) + b"\x08"
            + struct.pack(">HH", h, w) + b"\x01\x11\x00")


class _Resp:
    def __init__(self, status: int, content: bytes):
        self.status_code = status
        self.content = content


class FakeClient:
    """HTTP-клиент для замеров: отдаёт байты по точному URL варианта."""

    def __init__(self, variants: dict):
        self.variants = variants
        self.calls: list[str] = []

    async def get(self, url, timeout=None):
        self.calls.append(url)
        status, body = self.variants.get(url, (404, b""))
        return _Resp(status, body)


class FakeProvider:
    """Провайдер Кинопоиска: images() по (kp, тип), client — замерщик."""

    def __init__(self, images=None, variants=None):
        self.images_calls: list[tuple] = []
        self._images = images or {}
        self.client = FakeClient(variants or {})

    async def images(self, kp_id, img_type="STILL", page=1):
        self.images_calls.append((str(kp_id), img_type))
        return self._images.get((str(kp_id), img_type), {"items": []})

    async def close(self):
        pass


def _sq_variant(url):
    return kp_cdn_variant(url, "300x300")


_open_sessions: list = []


async def _fresh_db():
    global _open_sessions
    for s in _open_sessions:
        try:
            await s.close()
        except Exception:  # noqa: BLE001 — уборка не роняет тест
            pass
    _open_sessions = []
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    db = get_sessionmaker()()
    _open_sessions.append(db)
    async with get_sessionmaker()() as db2:
        await db2.execute(delete(CacheEntry))
        await db2.commit()
    return db


async def _close_db():
    global _open_sessions
    for s in _open_sessions:
        try:
            await s.close()
        except Exception:  # noqa: BLE001
            pass
    _open_sessions = []


async def run():
    # ---------- хелперы ссылок ----------
    assert abs(kp_tail_ratio(WIDE_COVER) - 1344 / 756) < 1e-6
    assert kp_tail_ratio(SQUARE_COVER) is None       # orig — неизвестно
    assert kp_tail_ratio(WIDE_STILL) is None          # orig — неизвестно
    assert kp_tail_ratio("https://img.kp/300x") is None  # только ширина
    assert kp_tail_ratio("https://img.kp/plain.jpg") is None
    assert _sq_variant(SQUARE_COVER) == SQUARE_COVER.replace("/orig", "/300x300")
    assert kp_cdn_variant(WIDE_COVER, "orig") == WIDE_COVER.replace("/1344x756", "/orig")
    assert kp_cdn_variant("https://img.kp/plain.jpg") is None
    # ключ без хоста/размера: одна картинка с разных хостов — один ключ
    assert kp_image_key(SQUARE_COVER) == kp_image_key(
        SQUARE_COVER.replace("cdnrrviubnyuntopbez5.svc.cdn.yandex.net",
                             "avatars.mds.yandex.net").replace("/orig", "/800x800"))
    assert WIDE_MIN_RATIO == 1.35

    # ---------- парсер размеров ----------
    from app.services.hero_wide import _img_ratio

    assert abs(_img_ratio(_jpeg(300, 169)) - 300 / 169) < 1e-6
    assert abs(_img_ratio(_jpeg(300, 300)) - 1.0) < 1e-6
    assert _img_ratio(b"") is None and _img_ratio(b"not an image") is None

    cfg = get_settings()
    saved = {k: getattr(cfg, k) for k in
             ("hero_wide_enabled", "hero_wide_candidates",
              "hero_wide_fetch_max", "hero_wide_probe_max")}
    try:
        # ---------- квадратная обложка + кадр: побеждает кадр ----------
        db = await _fresh_db()
        t1 = Title(slug="kp:6001", kind="film", name_ru="Квадрат с кадром",
                   year=2026, rating=7.0, vote_count=100,
                   poster_url="https://img.kp/p1.jpg",
                   wide_urls=[SQUARE_COVER, SQUARE_COVER_2],
                   stills=["https://avatars.mds.yandex.net/x/1/300x"],
                   release_status="done")
        t1.extra = {"stills_full": [WIDE_STILL]}
        db.add(t1)
        await db.flush()
        db.add(ExternalId(title_id=t1.id, source="kinopoisk", value="6001"))
        await db.commit()

        prov = FakeProvider(variants={
            _sq_variant(SQUARE_COVER): (200, _jpeg(300, 300)),   # квадрат!
            _sq_variant(SQUARE_COVER_2): (200, _jpeg(300, 300)),
        })
        resolved = await resolve_hero_wide(db, [t1], prov)
        assert resolved == {t1.id: WIDE_STILL}, resolved
        assert t1.wide_urls == [WIDE_STILL], t1.wide_urls   # квадраты убраны
        # замеры закэшированы — следующая пересборка не дёргает CDN
        assert len(prov.client.calls) == 2
        again = await resolve_hero_wide(db, [t1], prov)
        assert again == {t1.id: WIDE_STILL}
        assert len(prov.client.calls) == 2, "замер не закэширован"
        assert t1.extra["wide_aspect"], "кэш замеров не записан"

        # ---------- обложка с шириной в хвосте: без замера ----------
        db = await _fresh_db()
        t2 = Title(slug="kp:6002", kind="film", name_ru="Декстер",
                   year=2025, rating=8.0, vote_count=90,
                   poster_url="https://img.kp/p2.jpg",
                   wide_urls=[WIDE_COVER], release_status="done")
        db.add(t2)
        await db.commit()
        prov2 = FakeProvider()
        resolved = await resolve_hero_wide(db, [t2], prov2)
        assert resolved == {t2.id: WIDE_COVER}
        assert prov2.client.calls == [], "хвост дал ширину — CDN не нужен"

        # ---------- обои из extra — первые (наши обои доверяем) ----------
        db = await _fresh_db()
        t3 = Title(slug="kp:6003", kind="film", name_ru="С обоями",
                   year=2026, rating=7.5, vote_count=80,
                   poster_url="https://img.kp/p3.jpg",
                   wide_urls=[WIDE_COVER], release_status="done")
        t3.extra = {"kp_wallpapers": [WALLPAPER_1], "stills_full": [WIDE_STILL]}
        db.add(t3)
        await db.commit()
        prov3 = FakeProvider()
        resolved = await resolve_hero_wide(db, [t3], prov3)
        assert resolved == {t3.id: WALLPAPER_1}
        assert prov3.client.calls == [], "get-kinopoisk-image доверяем без замера"
        assert t3.wide_urls == [WALLPAPER_1, WIDE_COVER], t3.wide_urls

        # кривые обои (не get-kinopoisk-image): замер показал квадрат —
        # отсеяны, побеждает обложка с шириной в хвосте
        db = await _fresh_db()
        t3b = Title(slug="kp:6033", kind="film", name_ru="Квадратные обои",
                    year=2026, rating=7.5, vote_count=80,
                    poster_url="https://img.kp/p3b.jpg",
                    wide_urls=[WIDE_COVER], release_status="done")
        t3b.extra = {"kp_wallpapers": [SQUARE_WALLPAPER]}
        db.add(t3b)
        await db.commit()
        prov3b = FakeProvider(variants={
            _sq_variant(SQUARE_WALLPAPER): (200, _jpeg(300, 300)),  # квадрат!
        })
        resolved = await resolve_hero_wide(db, [t3b], prov3b)
        assert resolved == {t3b.id: WIDE_COVER}, resolved
        assert len(prov3b.client.calls) == 1

        # ---------- ничего нет: обои добираются у Кинопоиска ----------
        db = await _fresh_db()
        t4 = Title(slug="kp:6004", kind="film", name_ru="Пустой",
                   year=2026, rating=7.2, vote_count=70,
                   poster_url="https://img.kp/p4.jpg",
                   wide_urls=[], release_status="done")
        db.add(t4)
        await db.flush()
        db.add(ExternalId(title_id=t4.id, source="kinopoisk", value="6004"))
        await db.commit()
        prov4 = FakeProvider(
            images={("6004", "WALLPAPER"): {"items": [
                {"imageUrl": WALLPAPER_1, "previewUrl": WALLPAPER_1},
            ]}},
            variants={_sq_variant(WALLPAPER_1): (200, _jpeg(300, 169))},
        )
        resolved = await resolve_hero_wide(db, [t4], prov4)
        assert resolved == {t4.id: WALLPAPER_1}, resolved
        assert prov4.images_calls == [("6004", "WALLPAPER")]
        assert t4.extra["kp_wallpapers"] == [WALLPAPER_1]
        assert t4.wide_urls == [WALLPAPER_1]
        # повторно — обои уже в extra, запрос не тратится
        prov5 = FakeProvider(variants={
            _sq_variant(WALLPAPER_1): (200, _jpeg(300, 169))})
        resolved = await resolve_hero_wide(db, [t4], prov5)
        assert resolved == {t4.id: WALLPAPER_1}
        assert prov5.images_calls == []

        # ---------- бюджет запросов обоев ----------
        db = await _fresh_db()
        titles = []
        for i in range(5):
            t = Title(slug=f"kp:600{i + 10}", kind="film", name_ru=f"Пустой {i}",
                      year=2026, rating=6.0, vote_count=60 - i,
                      poster_url=f"https://img.kp/p{i}.jpg",
                      wide_urls=[], release_status="done")
            db.add(t)
            await db.flush()
            db.add(ExternalId(title_id=t.id, source="kinopoisk", value=f"600{i + 10}"))
            titles.append(t)
        await db.commit()
        cfg.hero_wide_fetch_max = 2
        prov6 = FakeProvider(
            images={f"600{i + 10}": (i, {"items": []}) for i in range(5)},
        )
        resolved = await resolve_hero_wide(db, titles, prov6)
        assert resolved == {}                     # обои не пришли — слайды без wide
        assert len(prov6.images_calls) == 2, prov6.images_calls  # бюджет соблюдён
        cfg.hero_wide_fetch_max = saved["hero_wide_fetch_max"]

        # ---------- выключено настройкой ----------
        cfg.hero_wide_enabled = False
        assert await resolve_hero_wide(db, titles, prov6) == {}
        cfg.hero_wide_enabled = True

        # без провайдера (ключи КП исчерпаны): замеры идут ЗИПАСНЫМ
        # клиентом — подменяем его фейком, сети в тестах нет
        import app.services.hero_wide as hw

        fallback = FakeClient({_sq_variant(SQUARE_COVER): (200, _jpeg(300, 300))})
        real_fb = hw._probe_http_client
        hw._probe_http_client = lambda: fallback
        try:
            db = await _fresh_db()
            t7 = Title(slug="kp:6007", kind="film", name_ru="Без провайдера",
                       year=2026, rating=7.0, vote_count=50,
                       poster_url="https://img.kp/p7.jpg",
                       wide_urls=[SQUARE_COVER], release_status="done")
            t7.extra = {"stills_full": [WIDE_STILL]}
            db.add(t7)
            await db.commit()
            resolved = await resolve_hero_wide(db, [t7], None)
            assert resolved == {t7.id: WIDE_STILL}, resolved
            # замер состоялся запасным клиентом, квадрат отсеян, кадр — первым
            assert fallback.calls, "замер не пошёл через запасной клиент"
            assert t7.wide_urls == [WIDE_STILL], t7.wide_urls
        finally:
            hw._probe_http_client = real_fb

        # ---------- сборка главной: hero с широким кадром — вперёд ----------
        from app.modules.spaces import _home_build, space_card

        # провайдер КП в тесте не создан (ключей нет): замеры пойдут
        # запасным клиентом — тоже фейк (квадратная обложка 300x300)
        fallback2 = FakeClient({_sq_variant(SQUARE_COVER): (200, _jpeg(300, 300))})
        hw._probe_http_client = lambda: fallback2
        try:
            db = await _fresh_db()
            popular = Title(slug="kp:6010", kind="film", name_ru="Популярен, но квадрат",
                            year=2026, rating=8.4, vote_count=1000,
                            poster_url="https://img.kp/a.jpg",
                            wide_urls=[SQUARE_COVER], release_status="done")
            with_still = Title(slug="kp:6011", kind="film", name_ru="Есть кадр",
                              year=2026, rating=7.1, vote_count=800,
                              poster_url="https://img.kp/b.jpg",
                              wide_urls=[], release_status="done")
            with_still.extra = {"stills_full": [WIDE_STILL]}
            db.add_all([popular, with_still])
            await db.flush()
            db.add(ExternalId(title_id=popular.id, source="kinopoisk", value="6010"))
            db.add(ExternalId(title_id=with_still.id, source="kinopoisk", value="6011"))
            await db.commit()

            payload = await _home_build(db)
            hero = payload["hero"]
            assert hero, "hero пуст"
            assert hero[0]["title"] == "Есть кадр", [c["title"] for c in hero]
            assert hero[0]["wide"] == WIDE_STILL, hero[0]["wide"]
            # у второго слайда wide нет: квадратная обложка отсеяна
            # запасным замером, а обои добрать нечем (ключей КП нет)
            assert hero[1]["title"] == "Популярен, но квадрат"
            assert not hero[1]["wide"], hero[1]["wide"]
            # карточка отдаёт широкий кадр как wide
            t_with = await db.get(Title, with_still.id)
            assert space_card(t_with)["wide"] == WIDE_STILL
        finally:
            hw._probe_http_client = real_fb

        print("HERO WIDE OK — все проверки прошли")
    finally:
        for k, v in saved.items():
            setattr(cfg, k, v)
        await _close_db()


def test_hero_wide():
    """pytest-обёртка: широкий кадр hero."""
    asyncio.run(run())
    asyncio.run(dispose())
    if os.path.exists("test-hero-wide.db"):
        os.remove("test-hero-wide.db")


if __name__ == "__main__":
    test_hero_wide()
