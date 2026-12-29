"""Обогащение карточки тайтла данными Кинопоиска: кадры, актёры, хронология.

Перенос механизма старой версии (main.py::kp-details): эндпоинт фильма
собирал всё ОДНИМ параллельным заходом — staff, кадры, sequels_and_prequels —
и сохранял в БД, дальше страница читала из кэша.

Здесь так же, но данные сразу пишутся в постоянные таблицы каталога:
  • кадры  → titles.stills (v2.2 /films/{id}/images): STILL, у пустых —
    фолбэк на WALLPAPER/SHOOTING (на kinopoisk.ru «кадры» у части
    тайтлов лежат именно там, а не в STILL);
  • актёры → persons + roles (v1 /staff?filmId=): карточки актёров на
    странице тайтла получают наши внутренние id — по ним открывается
    страница актёра (v1 /staff/{id} добирает факты, рост, день рождения);
  • хронология → v2.1 /films/{id}/sequels_and_prequels: связанные тайтлы
    ЗАПИСЫВАЮТСЯ в БД (как новые тайтлы поиска), а цепочка связей
    сохраняется в titles.extra["kp_chronology"];
  • похожее → v2.2 /films/{id}/similars: как в старой версии
    (main.py::api_kp_details — similars), тайтлы записываются в БД,
    цепочка kp-id — в extra["kp_similars"];
  • рейтинги → v2.2 /films/{id}: Кинопоиск/IMDB + голоса — в
    extra["ratings"] и денормализованный rating (у части тайтлов он
    был 0 при живом рейтинге на Кинопоиске).

Экономия квоты (500 запросов/сут на ключ) — как в старой версии:
  • маркеры в titles.extra["kp_extras"]: собранное не переспрашиваем,
    пустые ответы помнятся kp_extras_retry_days и повторяются редко;
  • всё делается лениво: только при открытии страницы тайтла/актёра,
    а не для всей базы разом;
  • дедуп: тайтл в обогащении не обогащается повторно (защита от F5).
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.models.catalog import ExternalId, Person, Role, Title
from app.services.normalize import build_search_blob, normalize_title

log = logging.getLogger("kuvion")

# порядок связей в хронологии: приквелы → сам тайтл → сиквелы → прочее
_RELATION_ORDER = {"PREQUEL": 0, "CURRENT": 1, "SEQUEL": 2, "FRESH": 3,
                   "REMAKE": 4, "SPIN_OFF": 5}
RELATION_RU = {"PREQUEL": "Приквел", "SEQUEL": "Сиквел", "FRESH": "Продолжение",
               "REMAKE": "Ремейк", "SPIN_OFF": "Спин-офф"}

# профессии, попадающие в ленту «Актёры и роли» (как actors старой версии)
_CAST_PROFESSIONS = {"ACTOR"}
# ключи для «О тайтле» (facts) — списками имён, как facts старой версии
_FACT_PROFESSIONS = (
    ("DIRECTOR", "directors"), ("WRITER", "writers"), ("PRODUCER", "producers"),
    ("OPERATOR", "operators"), ("COMPOSER", "composers"), ("PAINTER", "designers"),
    ("EDITOR", "editors"),
)

_inflight: set[int] = set()   # id тайтлов/персон в обогащении — не плодим параллель
_staff_lock = asyncio.Lock()  # запись persons/roles — по одному (дедуп персон)

# Версия формата кадров: 2 = titles.stills хранит ПРЕВЬЮ (previewUrl),
# полные ссылки — в extra["stills_full"]. У старых строк (v1) в stills
# лежали полные картинки — тормозившие прокрутку ленты «Кадры»; после
# бампа версии они перекачиваются один раз при первом заходе на страницу.
_STILLS_FMT = 2


def title_kp_id(title: Title) -> str | None:
    """ID Кинопоиска тайтла (external «kinopoisk» либо slug kp:<id>)."""
    for e in (title.external or []):
        if e.source == "kinopoisk" and (e.value or "").strip():
            return e.value.strip()
    slug = (title.slug or "").strip()
    if slug.startswith("kp:"):
        return slug.split(":", 1)[1]
    return None


# ---------- лёгкие превью кадров (анти-тормоза ленты «Кадры») ----------
# CDN Кинопоиска (avatars.mds.yandex.net и его сервисные хосты
# *.svc.cdn.yandex.net) умеет менять размер картинки прямо в URL:
# хвост /orig — полная картинка (2–3 Мп, ~500 КБ), /300x300 — лёгкое
# превью (~10 КБ), /800x800 — среднее. Кадры приходят из API с
# previewUrl, который нередко совпадает с оригиналом (/orig) — лента
# «Кадры» декодировала мегапиксельные картинки при прокрутке и страница
# тормозила. Превью кладём в titles.stills (лента, всплывающие панели),
# полную версию — в extra["stills_full"] (лайтбокс по клику).
_KP_IMG_PREFIX = "/get-kinopoisk-image/"
_KNOWN_SIZE_RE = re.compile(r"(?:orig|\d+x\d+)")


def still_preview_url(url: str) -> str:
    """URL лёгкого превью кадра: хвост /orig → /300x300 (CDN понимает
    только фиксированные пресеты: 200x200/300x300/800x800/1000x1000)."""
    u = str(url or "").strip()
    if _KP_IMG_PREFIX in u and u.endswith("/orig"):
        return u[: -len("/orig")] + "/300x300"
    return u


def still_image_key(url: str) -> str:
    """Ключ картинки без хоста и хвоста-размера.

    Один и тот же кадр отдаётся с разных хостов CDN (avatars.mds… и
    сервисные *.svc.cdn…) — дедуп по полной строке URL оставлял в ленте
    дубли одной картинки (кадр с тем же uuid, но с другого хоста)."""
    u = str(url or "").strip()
    i = u.find(_KP_IMG_PREFIX)
    if i < 0:
        return u
    tail = u[i + len(_KP_IMG_PREFIX):].rstrip("/")
    parts = tail.rsplit("/", 1)
    if len(parts) == 2 and _KNOWN_SIZE_RE.fullmatch(parts[1]):
        return parts[0]
    return tail


def still_preview_list(urls) -> list[str]:
    """Список URL превью без дублей (по ключу картинки), порядок сохранён."""
    out: list[str] = []
    seen: set[str] = set()
    for u in urls or []:
        p = still_preview_url(u)
        k = still_image_key(p)
        if k and k not in seen:
            seen.add(k)
            out.append(p)
    return out


def still_full_list(urls) -> list[str]:
    """Полные версии кадров — той же чистки от дублей (для лайтбокса)."""
    out: list[str] = []
    seen: set[str] = set()
    for u in urls or []:
        u = str(u or "").strip()
        if not u:
            continue
        k = still_image_key(u)
        if k and k not in seen:
            seen.add(k)
            out.append(u)
    return out


def _marker_ok(state: dict, part: str) -> bool:
    """True, если часть уже собрана (или пустой ответ ещё свеж — API не дёргаем).

    «Пустые» кадры перепроверяем чаще (kp_extras_stills_retry_days): у
    Кинопоиска часть картинок приезжает не сразу, а у ключей метод
    «Изображения» включают отдельной галочкой — после включения кадры
    должны подтянуться быстро, не через kp_extras_retry_days.
    """
    st = (state or {}).get(part)
    if not isinstance(st, dict) or not st.get("ts"):
        return False
    # кадры в старом формате (полные картинки в stills) — перекачиваем:
    # после записи маркера с v=_STILLS_FMT повторных запросов нет
    if part == "stills" and int(st.get("v") or 1) < _STILLS_FMT:
        return False
    if st.get("n", 0) > 0:
        return True  # успех — навсегда
    retry = cfg_retry_days(part)
    try:  # «пусто» — пробуем снова через retry
        age_days = (datetime.now(timezone.utc) - datetime.fromisoformat(st["ts"])).days
    except (TypeError, ValueError):
        return False
    return age_days < retry


def cfg_retry_days(part: str) -> int:
    cfg = get_settings()
    return cfg.kp_extras_stills_retry_days if part == "stills" else cfg.kp_extras_retry_days


def _set_marker(state: dict, part: str, n: int, v: int | None = None) -> None:
    m: dict = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": int(n)}
    if v is not None:
        m["v"] = v
    state[part] = m


async def _has_roles(db: AsyncSession, title_id: int) -> bool:
    return bool(await db.scalar(
        select(func.count()).select_from(Role).where(Role.title_id == title_id)
    ))


async def _fetch_stills(provider, kp: str) -> tuple[list[str], list[str]]:
    """Кадры тайтла: v2.2 /films/{id}/images — пары (превью, полная).

    Лента «Кадры» на странице тайтла показывается маленькими карточками
    (~440px), а API отдаёт «полные» картинки на 2–3 мегапикселя — их
    браузер декодирует при прокрутке, из-за чего страница тормозила.
    Поэтому храним ДВА списка одинакового порядка:
      • превью (previewUrl ~300×200) — карточки ленты, всплывающие
        превью карточек и лёгкие эндпоинты;
      • полные (imageUrl) — лайтбокс страницы тайтла (stillsFull).

    Типы пробуем по порядку kp_extras_stills_types (STILL → WALLPAPER →
    SHOOTING): у части тайтлов в STILL пусто, но есть обои/съёмки — лента
    «Кадры» не должна пропадать. Первый непустой тип побеждает, дальше
    квоту не жжём. Совсем пусто (частый случай — у ключа не включён метод
    «Изображения» на kinopoiskapiunofficial.tech, API мягко отвечает
    пусто) помечается маркером и перепроверяется чаще обычного.
    """
    cfg = get_settings()
    types = [t.strip().upper() for t in (cfg.kp_extras_stills_types or "").split(",") if t.strip()]
    if not types:
        types = ["STILL"]
    thumbs: list[str] = []
    fulls: list[str] = []
    for img_type in types:
        try:
            data = await asyncio.wait_for(
                provider.images(kp, img_type), timeout=cfg.kp_extras_timeout)
        except Exception:  # noqa: BLE001 — ошибка API/ключа: остальные типы
            # дадут ту же ошибку, квоту и время не жжём — выходим сразу
            # (пустой УСПЕШНЫЙ ответ — не ошибка, следующий тип пробуем)
            break
        for it in (data.get("items") or []) if isinstance(data, dict) else []:
            if isinstance(it, dict):
                full = (it.get("imageUrl") or it.get("previewUrl") or "").strip()
                thumb = (it.get("previewUrl") or full).strip()
                if full:
                    fulls.append(full)
                    # превью нормализуем сразу: previewUrl бывает полным
                    # оригиналом (/orig) — ленте нужны лёгкие ~300px
                    thumbs.append(still_preview_url(thumb))
        if fulls:
            break  # первый непустой тип — хватит, квоту бережём
    # дедуп по ключу картинки: CDN отдаёт один кадр с разных хостов
    fulls = still_full_list(fulls)[:cfg.kp_extras_stills_max]
    thumbs = still_preview_list(thumbs)[:cfg.kp_extras_stills_max]
    if not fulls:
        log.warning("[kp-extras] кадры kp:%s пусты во всех типах (%s) — "
                    "если так у всех тайтлов, включите метод «Изображения» "
                    "у ключа на kinopoiskapiunofficial.tech", kp, ",".join(types))
    return thumbs[:cfg.kp_extras_stills_max], fulls[:cfg.kp_extras_stills_max]


async def _fetch_staff(provider, kp: str) -> list[dict]:
    cfg = get_settings()
    data = await asyncio.wait_for(provider.staff(kp), timeout=cfg.kp_extras_timeout)
    return [p for p in (data or []) if isinstance(p, dict)][:cfg.kp_extras_cast_max * 3]


async def _fetch_sequels(provider, kp: str) -> list[dict]:
    cfg = get_settings()
    return await asyncio.wait_for(provider.sequels(kp), timeout=cfg.kp_extras_timeout)


async def _fetch_similars(provider, kp: str) -> list[dict]:
    """Похожие тайтлы: v2.2 /films/{id}/similars (как api_kp_details
    старой версии — там similars сохранялись в детали карточки)."""
    cfg = get_settings()
    data = await asyncio.wait_for(provider.similars(kp), timeout=cfg.kp_extras_timeout)
    out: list[dict] = []
    for s in (data.get("items") or []) if isinstance(data, dict) else []:
        if not isinstance(s, dict):
            continue
        fid = str(s.get("filmId") or "").strip()
        if not fid:
            continue
        out.append({
            "kinopoisk_id": int(fid) if fid.isdigit() else fid,
            "name_ru": (s.get("nameRu") or "").strip() or None,
            "name_orig": (s.get("nameEn") or s.get("nameOriginal") or "").strip() or None,
            "poster": s.get("posterUrl") or s.get("posterUrlPreview") or None,
        })
    return out[:cfg.kp_similars_max]


async def _fetch_rating(provider, kp: str) -> dict:
    """Рейтинги тайтла: v2.2 /films/{id} — Кинопоиск первичным, IMDB рядом
    (как у карточек поиска). Используется для тайтлов, у которых
    денормализованный rating == 0/None, а на Кинопоиске рейтинг живой
    (замечание владельца: сайт показывал «0.0» при живом рейтинге КП)."""
    cfg = get_settings()
    f = await asyncio.wait_for(provider.film(kp), timeout=cfg.kp_extras_timeout)
    from app.providers.kinopoisk import KinopoiskProvider

    card = KinopoiskProvider.normalize_film(f if isinstance(f, dict) else {})
    return {
        "kp": card.get("rating_kp"),
        "kp_votes": int(card.get("rating_kp_votes") or 0),
        "imdb": card.get("rating_imdb"),
        "imdb_votes": int(card.get("rating_imdb_votes") or 0),
    }


def _persist_rating(title: Title, r: dict) -> bool:
    """Рейтинги КП/IMDB → extra["ratings"], Кинопоиск — в денормализованный
    rating (первичный источник карточек, см. catalog._rating).

    True — что-то записано; False — рейтингов нет вовсе (маркер n=0,
    перепроверим через kp_extras_retry_days: у только что вышедших
    тайтлов КП добирает голоса с задержкой)."""
    if not (r.get("kp") or r.get("imdb")):
        return False
    extra = dict(title.extra or {})
    ratings = dict(extra.get("ratings") or {})
    if r.get("kp") is not None:
        ratings["kp"] = r["kp"]
        ratings["kp_votes"] = int(r.get("kp_votes") or 0)
        title.rating = r["kp"]                     # Кинопоиск первичен
        if r.get("kp_votes") and not (title.vote_count or 0):
            title.vote_count = int(r["kp_votes"])  # порядок «популярных»
    if r.get("imdb") is not None:
        ratings["imdb"] = r["imdb"]
        ratings["imdb_votes"] = int(r.get("imdb_votes") or 0)
    extra["ratings"] = ratings
    title.extra = extra
    return True


async def _fetch_rating(provider, kp: str) -> dict:
    """Рейтинги тайтла: v2.2 /films/{id} — Кинопоиск первичным, IMDB рядом
    (как у карточек поиска). Для тайтлов, у которых денормализованный
    rating == 0/None, а на Кинопоиске рейтинг живой (замечание
    владельца: сайт показывал «0.0» при живом рейтинге КП)."""
    cfg = get_settings()
    f = await asyncio.wait_for(provider.film(kp), timeout=cfg.kp_extras_timeout)
    from app.providers.kinopoisk import KinopoiskProvider

    card = KinopoiskProvider.normalize_film(f if isinstance(f, dict) else {})
    return {
        "kp": card.get("rating_kp"),
        "kp_votes": int(card.get("rating_kp_votes") or 0),
        "imdb": card.get("rating_imdb"),
        "imdb_votes": int(card.get("rating_imdb_votes") or 0),
    }


def _persist_rating(title: Title, r: dict) -> bool:
    """Рейтинги КП/IMDB → extra["ratings"], Кинопоиск — в денормализованный
    rating (первичный источник карточек, см. catalog._rating).

    True — что-то записано; False — рейтингов нет вовсе (маркер n=0,
    перепроверим через kp_extras_retry_days: у только что вышедших
    тайтлов КП добирает голоса с задержкой)."""
    if not (r.get("kp") or r.get("imdb")):
        return False
    extra = dict(title.extra or {})
    ratings = dict(extra.get("ratings") or {})
    if r.get("kp") is not None:
        ratings["kp"] = r["kp"]
        ratings["kp_votes"] = int(r.get("kp_votes") or 0)
        title.rating = r["kp"]                     # Кинопоиск первичен
        if r.get("kp_votes") and not (title.vote_count or 0):
            title.vote_count = int(r["kp_votes"])  # порядок «популярных»
    if r.get("imdb") is not None:
        ratings["imdb"] = r["imdb"]
        ratings["imdb_votes"] = int(r.get("imdb_votes") or 0)
    extra["ratings"] = ratings
    title.extra = extra
    return True


async def _find_person(db: AsyncSession, staff_id: str, name_ru: str | None,
                       name_orig: str | None, prof_text: str | None = None) -> Person | None:
    """Существующая персона: по slug kp-person:<id>, затем по имени.

    Нашли по имени персону без kp-связи (перенос из старой базы
    import_legacy, созданная вручную) — восстанавливаем staffId прямо
    здесь: staff-ответ тайтла уже в руках, отдельный запрос не нужен."""
    if staff_id:
        p = await db.scalar(select(Person).where(Person.slug == f"kp-person:{staff_id}"))
        if p is not None:
            _reuse_staff_id(p, staff_id, prof_text)
            return p
    if name_ru:
        p = await db.scalar(select(Person).where(
            or_(Person.name_ru == name_ru, Person.name_ru == name_orig),
            Person.kind == "people"))
        if p is not None:
            _reuse_staff_id(p, staff_id, prof_text)
            return p
    return None


def _reuse_staff_id(p: Person, staff_id: str, prof_text: str | None) -> None:
    """Дописать персональную связь с Кинопоиском, если её нет.

    Без extra["kp_staff_id"] страница актёра не собирает фильмографию
    (нечего спросить у /v1/staff/{id}) — такие персоны остаются с лентой
    локальных тайтлов. JSON-колонку SQLAlchemy не видит мутаций —
    переставляем extra целиком."""
    if not staff_id:
        return
    extra = dict(p.extra or {})
    if extra.get("kp_staff_id") == staff_id:
        return
    if not extra.get("kp_staff_id"):
        extra["kp_staff_id"] = staff_id
    if prof_text and not extra.get("profession"):
        extra["profession"] = prof_text
    p.extra = extra


async def _persist_staff(db: AsyncSession, title: Title, staff: list[dict]) -> None:
    """Актёры → persons + roles (лента «Актёры и роли», страницы актёров).

    Замок: два тайтла, обогащающиеся параллельно, могут создать одну и ту
    же звезду дважды. Дедуп по slug kp-person:<staffId> и по имени.
    """
    async with _staff_lock:
        position = (await db.scalar(
            select(func.coalesce(func.max(Role.position), -1))
            .where(Role.title_id == title.id)
        ) or -1)
        known = set(await db.scalars(select(Role.person_id).where(Role.title_id == title.id)))
        for item in staff:
            prof = str(item.get("professionKey") or "").upper()
            if prof not in _CAST_PROFESSIONS:
                continue
            name_ru = (item.get("nameRu") or "").strip() or None
            name_orig = (item.get("nameEn") or "").strip() or None
            if not name_ru and not name_orig:
                continue
            person = await _find_person(db, str(item.get("staffId") or ""), name_ru, name_orig,
                                        (item.get("professionText") or "").strip() or None)
            if person is None:
                person = Person(
                    slug=_person_slug(str(item.get("staffId") or ""), name_ru or name_orig or "?"),
                    name_ru=name_ru or name_orig,
                    name_orig=name_orig,
                    kind="people",
                    photo_url=(item.get("posterUrl") or "").strip() or None,
                    # поисковый блоб — как у тайтлов (русский поиск без
                    # локали БД; им пользуется и админ-панель)
                    search_blob=build_search_blob(name_ru, name_orig),
                    extra={
                        "kp_staff_id": str(item.get("staffId") or "").strip() or None,
                        "profession": (item.get("professionText") or "").strip() or None,
                    },
                )
                db.add(person)
                await db.flush()
            if person.id in known:
                continue
            position += 1
            db.add(Role(
                title_id=title.id,
                person_id=person.id,
                # имя дублем: роль хранит его и для вывода без JOIN
                character_name=person.name_ru,
                # «Пол Атрейдес» — поле description у ACTOR; иначе профессия
                character_role=(item.get("description") or "").strip()
                or (item.get("professionText") or "").strip() or "Актёр",
                character_photo=person.photo_url,
                position=position,
                is_character=False,
            ))
            known.add(person.id)


def _person_slug(staff_id: str, name: str) -> str:
    if staff_id:
        return f"kp-person:{staff_id}"
    base = f"person:{normalize_title(name)[:80]}"
    return base or "person:unknown"


def _staff_facts(staff: list[dict]) -> dict[str, list[str]]:
    facts: dict[str, list[str]] = {}
    for key, field in _FACT_PROFESSIONS:
        names = []
        for item in staff:
            if str(item.get("professionKey") or "").upper() != key:
                continue
            name = (item.get("nameRu") or item.get("nameEn") or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            facts[field] = names[:6]
    return facts


async def _persist_sequels(db: AsyncSession, title: Title, seq: list[dict]) -> None:
    """Хронология: связанные тайтлы пишем в БД (полноценные карточки —
    страница, плееры по kp-id), цепочку сохраняем в extra["kp_chronology"]."""
    from app.services.kinopoisk_search import schedule_enrich, upsert_search_titles

    own_kp = title_kp_id(title)
    chain: list[dict] = []
    cards: list[dict] = []
    for item in seq:
        kp = str(item.get("kinopoisk_id") or "").strip()
        if not kp or kp == own_kp or any(e["kp"] == kp for e in chain):
            continue
        chain.append({"kp": kp, "rel": item.get("relation") or "SEQUEL"})
        cards.append({
            "kinopoisk_id": int(kp) if kp.isdigit() else kp,
            "name_ru": item.get("name_ru") or item.get("name_orig"),
            "name_orig": item.get("name_orig"),
            "poster": item.get("poster"),
            "kind": title.kind,  # сиквелы сериала — сериалы, фильма — фильмы
        })
    if cards:
        _, _, new_cards = await upsert_search_titles(db, cards)
        if new_cards:
            schedule_enrich(new_cards)  # фоном добираем полные карточки

    chain.append({"kp": own_kp, "rel": "CURRENT"})
    chain.sort(key=lambda e: _RELATION_ORDER.get(e.get("rel"), 9))
    if len(chain) > 1:  # пустая выдача не считается цепочкой — переспросим через retry_days
        extra = dict(title.extra or {})
        extra["kp_chronology"] = chain
        title.extra = extra


async def _persist_similars(db: AsyncSession, title: Title, sims: list[dict]) -> None:
    """Похожие тайтлы: пишем в БД (полноценные карточки — страница,
    плееры по kp-id), цепочку kp-id сохраняем в extra["kp_similars"].

    Формат — как у сиквелов: upsert_search_titles консервативно
    дозаполняет существующие и создаёт новые, полные карточки новых
    тайтлов добираются фоном (schedule_enrich).
    """
    from app.services.kinopoisk_search import schedule_enrich, upsert_search_titles

    own_kp = title_kp_id(title)
    kps: list[str] = []
    cards: list[dict] = []
    for item in sims:
        kp = str(item.get("kinopoisk_id") or "").strip()
        if not kp or kp == own_kp or kp in kps:
            continue
        kps.append(kp)
        cards.append({
            "kinopoisk_id": int(kp) if kp.isdigit() else kp,
            "name_ru": item.get("name_ru") or item.get("name_orig"),
            "name_orig": item.get("name_orig"),
            "poster": item.get("poster"),
            "kind": title.kind,  # похожее сериала — сериалы, фильма — фильмы
        })
    if cards:
        _, _, new_cards = await upsert_search_titles(db, cards)
        if new_cards:
            schedule_enrich(new_cards)  # фоном добираем полные карточки

    if kps:  # пустая выдача цепочкой не считается — переспросим через retry_days
        extra = dict(title.extra or {})
        extra["kp_similars"] = kps
        title.extra = extra


async def ensure_title_extras(db: AsyncSession, title: Title) -> set[str]:
    """Собрать недостающее для карточки тайтла (кадры/актёры/хронология/похожее).

    Идемпотентно: собранное хранится в БД, повторные вызовы почти бесплатны
    (маркеры в extra). Возвращает множество ДОБЫЧЛЕННЫХ частей — если среди
    них «staff», вызывающему стоит перезагрузить объект (roles уже в БД,
    но загруженная коллекция устарела). Ошибки не роняют страницу: нет
    кадров — секция просто скрыта.
    """
    cfg = get_settings()
    fetched: set[str] = set()
    if not cfg.kp_extras_enabled or title.id in _inflight:
        return fetched

    kp = title_kp_id(title)
    if not kp:
        return fetched

    from app.services.kinopoisk_search import get_provider

    provider = get_provider()
    if provider is None:
        return fetched

    extra = dict(title.extra or {})
    state: dict = dict(extra.get("kp_extras") or {})
    # кадры: собираем и повторно (v1 → v2), пока маркер не подтверждает
    # свежий формат — в отличие от остальных частей, старые кадры не
    # «готовы», пока не переложены превью-ссылками
    need_stills = not _marker_ok(state, "stills")
    need_staff = not await _has_roles(db, title.id) and not _marker_ok(state, "staff")
    need_seq = (not title.franchise_id and "kp_chronology" not in extra
                and not _marker_ok(state, "sequels"))
    need_sims = ("kp_similars" not in extra
                 and not _marker_ok(state, "similars"))
    # рейтинг КП: у части тайтлов денормализованный rating == 0/None
    # при живом рейтинге на Кинопоиске — карточки показывали «0.0»
    need_rating = (not (extra.get("ratings") or {}).get("kp")
                    and not _marker_ok(state, "rating"))
    if not (need_stills or need_staff or need_seq or need_sims or need_rating):
        return fetched

    _inflight.add(title.id)
    try:
        facts: dict | None = None
        stills_full: list | None = None   # полные ссылки кадров (лайтбокс)
        results = await asyncio.gather(
            _fetch_stills(provider, kp) if need_stills else _skip(),
            _fetch_staff(provider, kp) if need_staff else _skip([]),
            _fetch_sequels(provider, kp) if need_seq else _skip([]),
            _fetch_similars(provider, kp) if need_sims else _skip([]),
            _fetch_rating(provider, kp) if need_rating else _skip(None),
            return_exceptions=True,
        )

        if need_stills:
            res = results[0]
            if isinstance(res, BaseException):
                log.info("[kp-extras] кадры kp:%s не получены: %s", kp, res)
            elif isinstance(res, tuple):
                thumbs, fulls = res
                title.stills = thumbs
                stills_full = fulls
                _set_marker(state, "stills", len(fulls), v=_STILLS_FMT)
                fetched.add("stills")

        if need_staff:
            res = results[1]
            if isinstance(res, BaseException):
                log.info("[kp-extras] актёры kp:%s не получены: %s", kp, res)
            elif isinstance(res, list):
                await _persist_staff(db, title, res)
                _set_marker(state, "staff", len(res))
                fetched.add("staff")
                facts = _staff_facts(res)

        if need_seq:
            res = results[2]
            if isinstance(res, BaseException):
                log.info("[kp-extras] хронология kp:%s не получена: %s", kp, res)
            elif isinstance(res, list):
                try:
                    await _persist_sequels(db, title, res)
                    _set_marker(state, "sequels", len(res))
                    fetched.add("sequels")
                except Exception as ex:  # noqa: BLE001 — запись сиквелов не рушит остальное
                    log.info("[kp-extras] хронология kp:%s не записана: %s", kp, ex)

        if need_sims:
            res = results[3]
            if isinstance(res, BaseException):
                log.info("[kp-extras] похожее kp:%s не получено: %s", kp, res)
            elif isinstance(res, list):
                try:
                    await _persist_similars(db, title, res)
                    _set_marker(state, "similars", len(res))
                    fetched.add("similars")
                except Exception as ex:  # noqa: BLE001 — запись похожих не рушит остальное
                    log.info("[kp-extras] похожее kp:%s не записано: %s", kp, ex)

        if need_rating:
            res = results[4]
            if isinstance(res, BaseException):
                log.info("[kp-extras] рейтинг kp:%s не получен: %s", kp, res)
            elif isinstance(res, dict):
                try:
                    ok = _persist_rating(title, res)
                    _set_marker(state, "rating", 1 if ok else 0)
                    fetched.add("rating")
                except Exception as ex:  # noqa: BLE001 — запись рейтинга не рушит остальное
                    log.info("[kp-extras] рейтинг kp:%s не записан: %s", kp, ex)

        if fetched:
            # extra перечитываем: _persist_sequels мог дописать kp_chronology
            # в свою копию (не затираем её старым слепком)
            final = dict(title.extra or {})
            final["kp_extras"] = state
            if stills_full is not None:
                # полные кадры — рядом с превью в stills, для лайтбокса
                final["stills_full"] = stills_full
            if facts:
                merged = dict(final.get("facts") or {})
                merged.update(facts)
                final["facts"] = merged
            title.extra = final
            await db.commit()
            log.info("[kp-extras] kp:%s собрано: %s", kp, ", ".join(sorted(fetched)))
    finally:
        _inflight.discard(title.id)
    return fetched


async def _skip(value=None):
    """Заглушка для gather: часть не нужна."""
    return value


async def kp_chronology_items(
    db: AsyncSession, title: Title
) -> tuple[list[dict], list[Title]]:
    """Хронология из extra["kp_chronology"] — приквелы/сиквелы Кинопоиска,
    когда у тайтла нет франшизы (франшизы — для аниме-каталога).

    Возвращает ([{t: карточка, kind: «Сиквел», current: bool}], тайтлы
    цепочки): карточки рисует фронт как хронологию франшизы, тайтлы
    вызывающий добавляет в словарь выдачи (статусы «моего списка»).
    """
    chain = (title.extra or {}).get("kp_chronology") or []
    if not isinstance(chain, list):
        return [], []
    kps = [str(e.get("kp")) for e in chain if isinstance(e, dict) and e.get("kp")]
    kps = [k for k in kps if k]
    if not kps:
        return [], []

    rows = await db.execute(
        select(Title, ExternalId.value)
        .join(ExternalId, ExternalId.title_id == Title.id)
        .where(ExternalId.source == "kinopoisk", ExternalId.value.in_(kps))
        .options(selectinload(Title.genres), selectinload(Title.countries))
    )
    by_kp = {value: t for t, value in rows}

    from app.modules.catalog import title_card

    items: list[dict] = []
    chain_titles: list[Title] = []
    for entry in chain:
        if not isinstance(entry, dict):
            continue
        kp = str(entry.get("kp") or "")
        rel = str(entry.get("rel") or "")
        if rel == "CURRENT" or kp == title_kp_id(title):
            if not any(it["current"] for it in items):
                items.append({"t": title_card(title), "kind": None, "current": True})
            continue
        t = by_kp.get(kp)
        if t is None:
            continue  # связанный тайтл ещё не записан — не ломаем порядок
        chain_titles.append(t)
        items.append({
            "t": title_card(t),
            "kind": RELATION_RU.get(rel, "Связанное"),
            "current": False,
        })
    return items, chain_titles


async def kp_similar_items(db: AsyncSession, title: Title) -> list[Title]:
    """Похожие тайтлы из extra["kp_similars"] (Кинопоиск, /similars) —
    в порядке выдачи Кинопоиска. [] — коллекция ещё не собрана или
    Кинопоиск дал пусто: вызывающий откатывается на внутренний подбор
    (жанры/рейтинги из БД).
    """
    kps = (title.extra or {}).get("kp_similars") or []
    if not isinstance(kps, list):
        return []
    kps = [str(k).strip() for k in kps if k]
    if not kps:
        return []

    rows = await db.execute(
        select(Title, ExternalId.value)
        .join(ExternalId, ExternalId.title_id == Title.id)
        .where(ExternalId.source == "kinopoisk", ExternalId.value.in_(kps))
        .options(selectinload(Title.genres), selectinload(Title.countries))
    )
    by_kp = {value: t for t, value in rows}

    out: list[Title] = []
    seen: set[int] = set()
    for kp in kps:
        t = by_kp.get(kp)
        if t is not None and t.id not in seen:
            seen.add(t.id)
            out.append(t)
    return out


async def _resolve_staff_id(db: AsyncSession, person: Person, provider) -> str | None:
    """Восстановить staffId Кинопоиска у персоны без kp-связи.

    Персоны, перенесённые из старой базы (import_legacy --with-staff) и
    созданные вручную, не несут extra["kp_staff_id"] — фильмографию для
    них спросить не у кого, страница актёра показывает только локальные
    тайтлы. ID восстанавливаем через любую работу персоны: состав
    тайтла в Кинопоиске (v1 /staff?filmId=) содержит staffId каждого
    человека, совпадение ищем по имени. Максимум 3 тайтла на попытку
    (квота), неудача помнится сутки — чтобы не ходить в КП на каждый
    заход страницы актёра."""
    cfg = get_settings()
    names = {(person.name_ru or "").strip(), (person.name_orig or "").strip()}
    names.discard("")
    if not names:
        return None

    rows = (await db.execute(
        select(Title, ExternalId.value)
        .join(Role, Role.title_id == Title.id)
        .outerjoin(ExternalId, (ExternalId.title_id == Title.id)
                   & (ExternalId.source == "kinopoisk"))
        .where(Role.person_id == person.id)
        .order_by(Role.position)
        .limit(40)
    )).all()
    kp_list: list[str] = []
    for t, kp in rows:
        value = str(kp or "").strip()
        if not value.isdigit() and t.slug and t.slug.startswith("kp:") and t.slug[3:].isdigit():
            value = t.slug[3:]
        if value.isdigit() and value not in kp_list:
            kp_list.append(value)

    for kp in kp_list[:3]:
        try:
            staff = await asyncio.wait_for(provider.staff(kp), timeout=cfg.kp_extras_timeout)
        except Exception:  # noqa: BLE001 — зеркала КП бывают недоступны
            continue
        for item in staff or []:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("staffId") or "").strip()
            if not sid.isdigit():
                continue
            n_ru = (item.get("nameRu") or "").strip()
            n_en = (item.get("nameEn") or "").strip()
            if (n_ru and n_ru in names) or (n_en and n_en in names):
                extra = dict(person.extra or {})
                extra["kp_staff_id"] = sid
                extra.pop("kp_staff_try", None)
                person.extra = extra
                await db.commit()
                log.info("[kp-extras] персона #%s (%s): staff_id восстановлен по kp:%s",
                         person.id, person.name_ru, kp)
                return sid
    extra = dict(person.extra or {})
    extra["kp_staff_try"] = datetime.now(timezone.utc).isoformat()
    person.extra = extra
    await db.commit()
    return None


def _staff_try_recent(person: Person) -> bool:
    """Недавняя неудачная попытка восстановить staffId (кэш-«неделя зла
    кончилась» — сутки), чтобы не дёргать Кинопоиск на каждом заходе."""
    ts = (person.extra or {}).get("kp_staff_try")
    if not ts:
        return False
    try:
        dt = datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - dt < timedelta(days=1)


async def _person_has_kp_role(db: AsyncSession, person_id: int) -> bool:
    """Есть ли у персоны работа на тайтле с ID Кинопоиска (внешний ID или
    slug kp:<id>) — тогда staffId восстановим, а с ним и фильмографию."""
    row = await db.execute(
        select(Role.id)
        .join(Title, Title.id == Role.title_id)
        .outerjoin(ExternalId, (ExternalId.title_id == Title.id)
                   & (ExternalId.source == "kinopoisk"))
        .where(Role.person_id == person_id,
               or_(ExternalId.value.isnot(None), Title.slug.like("kp:%")))
        .limit(1)
    )
    return row.first() is not None


async def ensure_person_details(db: AsyncSession, person: Person) -> bool:
    """Карточка актёра: факты/рост/дата и место рождения + фильмография
    (v1 /staff/{id} — ответ уже содержит оба блока).

    Вызывается со страницы актёра, когда персона пришла из Кинопоиска.
    Данные остаются в БД (extra) — второй заход бесплатный: факты —
    до появления description, полная фильмография — extra["kp_films"]
    (список тайтлов с постерами и рейтингами, как на старой версии
    сайта: «спрашивали Кинопоиск список тайтлов актёра»).

    Персона без kp_staff_id (перенос из старой базы / создана вручную)
    получает его прямо здесь — _resolve_staff_id ищет ID по любой
    работе, дальше как обычно.
    """
    cfg = get_settings()
    if not cfg.kp_extras_enabled:
        return False

    from app.services.kinopoisk_search import get_provider

    provider = get_provider()
    if provider is None:
        return False

    if person.id in _inflight:
        return False   # уже собирается параллельным запросом — не дублируем
    staff_id = str((person.extra or {}).get("kp_staff_id") or "").strip()
    _inflight.add(person.id)
    try:
        if not staff_id:
            staff_id = await _resolve_staff_id(db, person, provider)
            if not staff_id:
                return False
        need_facts = not person.description
        # kp_films_v — версия формата: v2 приносит имена персонажей (desc).
        # Старые записи (без версии) переспрашиваем один раз — иначе
        # страницы актёров навсегда остались бы без ролей
        need_films = (person.extra or {}).get("kp_films_v") != KP_FILMS_V
        if not need_facts and not need_films:
            return False
        raw = await asyncio.wait_for(provider.person(staff_id), timeout=cfg.kp_extras_timeout)
    except Exception as ex:  # noqa: BLE001 — страница актёра не должна падать
        log.info("[kp-extras] персона staff:%s не получена: %s", staff_id, ex)
        return False
    finally:
        _inflight.discard(person.id)
    if not isinstance(raw, dict):
        return False

    extra = dict(person.extra or {})
    facts = [str(x).strip() for x in (raw.get("facts") or []) if str(x or "").strip()]
    if not person.description and facts:
        person.description = "\n\n".join(facts)[:4000]
    if not person.photo_url and raw.get("posterUrl"):
        person.photo_url = raw["posterUrl"]
    if raw.get("profession"):
        extra["profession"] = str(raw["profession"]).strip()
    if raw.get("birthDate"):
        extra["birth_date"] = _fmt_date(raw["birthDate"])
    if raw.get("deathDate"):
        extra["death_date"] = _fmt_date(raw["deathDate"])
    if raw.get("birthPlace"):
        places = raw["birthPlace"]
        if isinstance(places, list):
            places = ", ".join(str(x) for x in places if x)
        if str(places).strip():
            extra["birth_place"] = str(places).strip()
    if facts:
        extra["facts"] = facts
    if need_films and isinstance(raw.get("films"), list):
        extra["kp_films"] = _normalize_films(raw["films"])
        extra["kp_films_v"] = KP_FILMS_V
    person.extra = extra
    await db.commit()
    log.info("[kp-extras] персона staff:%s (%s) дозаполнена%s",
             staff_id, person.name_ru,
             " (+фильмография %d)" % len(extra.get("kp_films") or [])
             if "kp_films" in extra else "")
    return True


# сколько работ фильмографии храним (у плодовитых актёров счёт идёт
# на сотни — хватит с запасом; карточки-заглушки рисуются из этого списка)
_FILMS_MAX = 200

# версия формата extra["kp_films"]: v2 приносит desc — имя персонажа
# («Peter Parker / Spider-Man»). Бамп версии перезапускает сборку
# фильмографии для персон, уже заполненных по старому формату
KP_FILMS_V = 2

# порядок групп фильмографии на странице актёра: «Актёр» всегда
# первым, дальше — по частоте встречаемости у конкретного человека
PROFESSION_ORDER = [
    "Актёр", "В роли себя", "Озвучка", "Режиссёр", "Сценарист",
    "Продюсер", "Оператор", "Композитор", "Художник", "Монтажёр", "Перевод",
]

# русские подписи профессий Кинопоиска — подпись под карточкой тайтла
# в фильмографии, когда роль не известна
PROFESSION_RU = {
    "ACTOR": "Актёр", "HIMSELF": "В роли себя", "HERSELF": "В роли себя",
    "VOICE": "Озвучка", "DIRECTOR": "Режиссёр", "WRITER": "Сценарист",
    "PRODUCER": "Продюсер", "OPERATOR": "Оператор", "COMPOSER": "Композитор",
    "PAINTER": "Художник", "DESIGN": "Художник", "EDITOR": "Монтажёр",
    "TRANSLATOR": "Перевод",
}


def _film_rating(value) -> float | None:
    """Рейтинг фильма в фильмографии: Кинопоиск отдаёт число/строку/None."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if 0 < v <= 10 else None


def _normalize_films(films: list) -> list[dict]:
    """films из v1/staff/{id} → компактный список для extra["kp_films"].

    Оставляем только съёмочные работы (актёр/камео/озвучка/съёмочная
    группа — как на Кинопоиске, фильтруем «NONE»), у каждой — постер и
    рейтинг: карточки на странице актёра не выглядят пустыми, даже если
    тайтла ещё нет в каталоге.

    desc — имя персонажа из Кинопоиска («Peter Parker / Spider-Man»):
    подпись под карточкой в фильмографии и признак «играл роль», а не
    «числился в группе». У старых записей desc нет — их перезапускает
    ensure_person_details по версии kp_films_v."""
    out: list[dict] = []
    seen: set[str] = set()
    for f in films:
        if not isinstance(f, dict):
            continue
        fid = str(f.get("filmId") or "").strip()
        if not fid.isdigit() or fid in seen:
            continue
        name = (f.get("nameRu") or "").strip() or (f.get("nameEn") or "").strip()
        if not name:
            continue
        seen.add(fid)
        out.append({
            "kp": fid,
            "name": name,
            "orig": (f.get("nameEn") or "").strip() or None,
            "rating": _film_rating(f.get("rating")),
            "poster": (f.get("posterUrl") or "").strip() or None,
            "prof": str(f.get("professionKey") or "").strip().upper() or None,
            "desc": (f.get("description") or "").strip() or None,
        })
        if len(out) >= _FILMS_MAX:
            break
    return out


def _fmt_date(value) -> str | None:
    """«1976-06-04T00:00:00.000Z» → «04.06.1976»."""
    s = str(value or "").strip()
    if not s:
        return None
    parts = s[:10].split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        y, m, d = parts
        return f"{d}.{m}.{y}"
    return s[:10]


# ---------- страничный бюджет + фоновая досборка ----------
# Холодный сбор Кинопоиска бывает долгим (таймауты зеркал — до трёх
# запросов на кадры). Страница тайтла не должна ждать его целиком:
# space_title/space_person ждут сбор kp_extras_page_budget секунд, не
# успели — отдают что есть, досборка продолжается фоном (своя сессия БД),
# следующий заход уже с полными данными.

async def title_extras_pending(db: AsyncSession, title: Title) -> bool:
    """Есть ли что собирать по тайтлу (дёшево, только маркеры/БД)."""
    cfg = get_settings()
    if not cfg.kp_extras_enabled or title.id in _inflight:
        return False
    if not title_kp_id(title):
        return False
    extra = title.extra or {}
    state = extra.get("kp_extras") or {}
    if not (title.stills or []) and not _marker_ok(state, "stills"):
        return True
    # кадры старого формата (без превью) — тоже «не собраны»: маркер
    # сам вернёт False, пока v < 2 (одноразовая перекачка на странице)
    if not title.franchise_id and "kp_chronology" not in extra \
            and not _marker_ok(state, "sequels"):
        return True
    if "kp_similars" not in extra and not _marker_ok(state, "similars"):
        return True
    if not (extra.get("ratings") or {}).get("kp") and not _marker_ok(state, "rating"):
        return True
    return not await _has_roles(db, title.id) and not _marker_ok(state, "staff")


async def person_details_pending(db: AsyncSession, person: Person) -> bool:
    """Нужно ли добирать карточку персоны (дёшево, только БД).

    Фильмография — часть той же карточки: пока extra["kp_films"] нет,
    страница актёра досборку ждёт/запускает (см. space_person). Персона
    без kp_staff_id считается «на доборе», если у неё есть работа на
    тайтле с ID Кинопоиска: staffId восстановим по составу её тайтла
    (кроме случая, когда попытка недавно провалилась — сутки не тянем
    Кинопоиск повторно). Досборка в полёте — тоже pending: страница
    перезапросит пространство и дорисует ленту, когда данные лягут."""
    cfg = get_settings()
    if not cfg.kp_extras_enabled:
        return False
    if person.id in _inflight:
        return True
    staff_id = str((person.extra or {}).get("kp_staff_id") or "").strip()
    if staff_id:
        return not person.description or "kp_films" not in (person.extra or {})
    if _staff_try_recent(person):
        return False
    return await _person_has_kp_role(db, person.id)


def _bg_done(fut: asyncio.Future, what: str) -> None:  # noqa: ANN001 — Task
    """Лог необработанных ошибок фоновой досборки (не роняет воркер)."""
    try:
        exc = fut.exception()
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        return
    if exc is not None:
        log.info("[kp-extras] фоновая досборка %s не удалась: %s", what, exc)


async def _ensure_title_extras_bg(title_id: int) -> None:
    from app.core.db import get_sessionmaker

    async with get_sessionmaker()() as db:
        t = await db.get(Title, title_id)
        if t is None:
            return
        await ensure_title_extras(db, t)


def ensure_title_extras_bg(title_id: int) -> asyncio.Task:
    """Запустить досборку карточки тайтла в фоне (свои сессия/жизнь)."""
    task = asyncio.create_task(_ensure_title_extras_bg(title_id))
    task.add_done_callback(lambda f: _bg_done(f, f"title#{title_id}"))
    return task


async def _ensure_person_details_bg(person_id: int) -> None:
    from app.core.db import get_sessionmaker

    async with get_sessionmaker()() as db:
        p = await db.get(Person, person_id)
        if p is None:
            return
        await ensure_person_details(db, p)


def ensure_person_details_bg(person_id: int) -> asyncio.Task:
    """Запустить досборку карточки персоны в фоне."""
    task = asyncio.create_task(_ensure_person_details_bg(person_id))
    task.add_done_callback(lambda f: _bg_done(f, f"person#{person_id}"))
    return task
