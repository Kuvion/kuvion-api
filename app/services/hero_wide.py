"""Гарантированно широкий кадр для hero «Сейчас в тренде».

Проблема (репорт владельца): большой постер каждого тайтла в hero —
обычный постер не подходит под этот формат. У hero слот ~2.9:1
(object-fit:cover), а источники «wide» оказались двух плохих видов:
  • обложки каталога Кинопоиска (coverUrl, get-ott/…/orig) — КВАДРАТ
    2160×2160: в широком слоте оставалась середина квадрата;
  • ничего (wide нет вовсе) — слайд показывал растянутый вертикальный
    постер.

Откуда берём настоящие широкие картинки (всё — CDN Кинопоиска, без
TMDB; квота API КП тратится только на п.4):
  1. обои тайтла — extra["kp_wallpapers"], добираются запросом
     v2.2 /films/{id}/images?type=WALLPAPER (обои Кинопоиска широкие);
     соотношение проверяем хвостом ссылки или лёгким превью CDN;
  2. обложки из wide_urls — годятся только с ДОКАЗАННОЙ шириной:
    • размер в хвосте ссылки (…/1344x756 → 1.78);
    • замер один раз по лёгкому превью CDN (…/300x300, ~10 КБ),
      результат кэшируется в extra["wide_aspect"];
     квадратные get-ott/…/orig отсекаются замером (1.0);
  3. кадры тайтла (stills) — полная версия первого кадра ленты
     «Кадры»: кадры фильмов у Кинопоиска широкие по природе (1.4–1.8);
  4. активный запрос обоев для hero-кандидатов без широких картинок —
     не больше hero_wide_fetch_max за пересборку главной (она редкая,
     раз в сутки, см. spaces._home_build). Результат пишется в
     extra["kp_wallpapers"] — следующая пересборка уже бесплатна.

Найденный кадр ставится первым в wide_urls: hero (t.wide) и всплывающие
превью карточек берут первое значение; доказанно-квадратные обложки из
wide_urls убираются совсем — широким слотам (hero, «Продолжить
смотреть») они не годятся, постер для постерных слотов и так хранится
отдельно (poster_url).
"""
import asyncio
import logging
import struct

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.models.catalog import ExternalId, Title
from app.services.images import (
    drop_tmdb_urls,
    kp_cdn_variant,
    kp_image_key,
    kp_tail_ratio,
)

log = logging.getLogger("kuvion")

# запасной HTTP-клиент для замеров превью CDN: замерам не нужны ключи API
# Кинопоиска — они работают и когда провайдер не создан (ключи
# исчерпаны/не заданы); если провайдер есть, берём его клиент
_fallback_client: httpx.AsyncClient | None = None


def _probe_http_client():
    """Клиент для замеров: клиент провайдера или общий запасной."""
    global _fallback_client
    if _fallback_client is None or _fallback_client.is_closed:
        _fallback_client = httpx.AsyncClient(
            timeout=6.0, follow_redirects=True,
            headers={"User-Agent": "Kuvion/1.0 (+hero-wide)"})
    return _fallback_client


async def close_probe_client() -> None:
    """Закрыть запасной клиент (остановка приложения)."""
    global _fallback_client
    if _fallback_client is not None:
        try:
            await _fallback_client.aclose()
        except Exception:  # noqa: BLE001
            pass
    _fallback_client = None


def _slug_kp(slug) -> str | None:
    """ID Кинопоиска из slug kp:<id> (у тайтлов, созданных поиском КП)."""
    s = str(slug or "").strip()
    return s.split(":", 1)[1].strip() if s.startswith("kp:") else None


def _trusted_wide(url) -> bool:
    """Наши кадры/обои CDN Кинопоиска (get-kinopoisk-image) — широкие
    по природе.

    Такие ссылки попадают в каталог только из лент STILL/WALLPAPER/
    SHOOTING (kinopoisk_extras) и обоев hero — это кадры фильмов, они
    горизонтальны. А вот обложки каталога (get-ott, coverUrl API)
    бывают квадратными — тем доказательство нужно (хвост/замер)."""
    return "/get-kinopoisk-image/" in str(url or "")


def _img_ratio(data: bytes) -> float | None:
    """Соотношение сторон по заголовку JPEG/PNG (без декодирования)."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        return (w / h) if w and h else None
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        i, n = 2, len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            if m == 0xDA:  # начались данные — маркера SOF не нашли
                return None
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                     0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return (w / h) if w and h else None
            seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
            if seg_len <= 0:
                return None
            i += 2 + seg_len
    return None


async def _probe_ratio(client, url: str) -> float | None:
    """Замер соотношения по лёгкому превью CDN (…/300x300, ~10 КБ).

    CDN сохраняет пропорции (кадр 16:9 приходит как 300x169, квадрат —
    300x300), так что превью хватает, чтобы понять: картинка широкая
    или квадратная/вертикальная. Ошибки не считаются ответом — замер
    повторится при следующей пересборке.
    """
    variant = kp_cdn_variant(url, "300x300")
    if variant is None:
        return None
    try:
        r = await asyncio.wait_for(client.get(variant), timeout=6.0)
    except Exception:  # noqa: BLE001 — CDN недоступен: не «квадрат», а «неизвестно»
        return None
    if getattr(r, "status_code", 0) != 200:
        return None
    return _img_ratio(r.content or b"")


async def resolve_hero_wide(db, titles, provider=None) -> dict[int, str]:
    """Добрать широкий кадр hero-кандидатам.

    Возвращает {title_id: url} — найденные широкие картинки; попутно
    пишет их первыми в wide_urls (у карточек главной/hero «wide» станет
    настоящим широким кадром) и чистит доказанно-квадратные обложки.
    Бюджеты на пересборку: hero_wide_probe_max замеров CDN,
    hero_wide_fetch_max запросов обоев к API Кинопоиска.
    """
    cfg = get_settings()
    if not cfg.hero_wide_enabled:
        return {}
    titles = [t for t in (titles or []) if isinstance(t, Title)][:cfg.hero_wide_candidates]
    if not titles:
        return {}

    probe_left = max(0, cfg.hero_wide_probe_max)
    fetch_left = max(0, cfg.hero_wide_fetch_max)
    resolved: dict[int, str] = {}
    dirty = False

    # kp-id одним запросом: у тайтлов из рядов коллекция external не
    # загружена, а ленивый IO в async-сессии невозможен
    kp_by_id: dict[int, str] = {}
    rows = await db.execute(
        select(ExternalId.title_id, ExternalId.value).where(
            ExternalId.source == "kinopoisk",
            ExternalId.title_id.in_([t.id for t in titles]),
        )
    )
    for tid, value in rows:
        kp_by_id.setdefault(tid, str(value or "").strip())

    async def ratio_of(url: str, cache: dict) -> float | None:
        """Хвост ссылки → кэш замеров → замер превью CDN."""
        nonlocal probe_left
        r = kp_tail_ratio(url)
        if r is not None:
            return r
        key = kp_image_key(url)
        if key in cache:
            return cache[key]
        if probe_left <= 0:
            return None
        probe_left -= 1
        try:
            client = provider.client if provider is not None else _probe_http_client()
            r = await _probe_ratio(client, url)
        except Exception:  # noqa: BLE001 — нет клиента/CDN: считаем «неизвестно»
            return None
        if r is not None:  # неудачный замер не запоминаем — повторим
            cache[key] = r
        return r

    for t in titles:
        extra = dict(t.extra or {})
        cache = dict(extra.get("wide_aspect") or {})
        wallpapers = [u for u in (extra.get("kp_wallpapers") or [])
                      if str(u or "").strip()]
        min_ratio = cfg.hero_wide_ratio_min
        winner: str | None = None

        # 1) обои — широкие по природе (кадры/обои CDN), но подтверждаем
        #    замером, если CDN доступен
        for u in wallpapers[:2]:
            if _trusted_wide(u):
                winner = u
                break
            r = await ratio_of(u, cache)
            if r is None or r >= min_ratio:
                winner = u
                break

        # 2) обложки из wide_urls — только с доказанной шириной
        #    (квадратный get-ott/…/orig замер отсеивает); наши кадры и
        #    обои в списке доверяем без проверки
        if winner is None:
            for u in drop_tmdb_urls(t.wide_urls):
                if _trusted_wide(u):
                    winner = u
                    break
                r = await ratio_of(u, cache)
                if r is not None and r >= min_ratio:
                    winner = u
                    break

        # 3) кадры — широкие по природе; полная версия первого кадра
        if winner is None:
            stills = [u for u in (extra.get("stills_full") or [])
                      if str(u or "").strip()]
            if not stills and (t.stills or []):
                upgraded = kp_cdn_variant(t.stills[0], "orig")
                stills = [upgraded] if upgraded else []
            winner = stills[0] if stills else None

        # 4) ничего широкого нет — просим обои у Кинопоиска (бюджетно)
        if (winner is None and provider is not None
                and fetch_left > 0):
            kp = kp_by_id.get(t.id) or _slug_kp(t.slug)
            if kp:
                fetch_left -= 1
                try:
                    data = await asyncio.wait_for(
                        provider.images(kp, "WALLPAPER"),
                        timeout=cfg.kp_extras_timeout,
                    )
                except Exception as ex:  # noqa: BLE001 — квота/сеть: слайд без обоев
                    log.info("[hero-wide] обои kp:%s не получены: %s", kp, ex)
                    data = None
                items = (data.get("items") or []) if isinstance(data, dict) else []
                for it in items:
                    if isinstance(it, dict):
                        u = str(it.get("imageUrl")
                                or it.get("previewUrl") or "").strip()
                        if u and u not in wallpapers:
                            wallpapers.append(u)
                for u in wallpapers[:3]:
                    if _trusted_wide(u):
                        winner = u
                        break
                    r = await ratio_of(u, cache)
                    if r is None or r >= min_ratio:
                        winner = u
                        break
                if wallpapers:
                    extra["kp_wallpapers"] = wallpapers[:6]

        # найденный кадр — первым в wide_urls; доказанно-квадратные обложки
        # убираем и когда кадр не нашёлся: широким слотам они всё равно
        # не годятся, постер для постерных слотов лежит отдельно
        def not_square(u: str) -> bool:
            r = cache.get(kp_image_key(u))
            return r is None or r >= min_ratio

        wide = drop_tmdb_urls(t.wide_urls)
        if winner is not None:
            resolved[t.id] = winner
            wide = [winner] + [u for u in wide if u != winner]
        wide = [u for u in wide if not_square(u)][:6]
        if wide != (t.wide_urls or []):
            t.wide_urls = wide
            dirty = True
        if cache:
            extra["wide_aspect"] = cache
        if extra != (t.extra or {}):
            t.extra = extra
            dirty = True

    if resolved or dirty:
        try:
            await db.commit()
        except Exception as ex:  # noqa: BLE001 — кэш главной важнее
            log.warning("[hero-wide] не удалось записать: %s", ex)
            await db.rollback()
    return resolved
