"""Модуль catalog (ядро): тайтлы, фильтры каталога, хронология франшиз,
сезоны/серии, персоны, поиск, расписание, главная, resolve по внешним ID.

Формат карточки соответствует демо-слою фронта (kuvion-data.js):
  {id, title, alt, year, type, kind, genres[], rating, poster, wide, isNew, ongoing, pop, added, desc}
"""
import random

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import String, and_, asc, desc, func, or_, select, text
from sqlalchemy.orm import selectinload

from app.api.deps import DbDep, OptionalUser
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.pagination import Page
from app.models.catalog import (
    Country, Episode, ExternalId, Franchise, Genre, Person, Role, ScheduleSlot,
    Season, SimilarTitle, Title, TitleCountry, TitleGenre,
)
from app.models.manga import MANGA_KIND_RU, MangaTitle
from app.models.players import WatchProgress
from app.models.social import Collection, ListStatus
from app.services.normalize import normalize_title, score_name
from app.services.images import drop_tmdb_urls, is_tmdb_url
from app.services.kinopoisk_search import (
    kinopoisk_search_items, kp_id_from_query, schedule_enrich, upsert_search_titles,
)

router = APIRouter(tags=["catalog"])

KIND_RU = {"film": "Фильм", "serial": "Сериал", "anime": "Аниме", "cartoon": "Мультфильм"}


# ---------- карточки ----------

def _rating(t: Title) -> float | None:
    """Рейтинг карточки: Кинопоиск — первичный источник (решение владельца).

    У части тайтлов денормализованный rating == 0 при живом рейтинге на
    Кинопоиске — карточка показывала «0.0». Порядок теперь такой:
    рейтинг КП (extra.ratings.kp) → внутренний rating (> 0) → прочие
    источники (primary/shikimori). Ноль — «рейтинга нет», а не значение;
    рейтинг КП в extra пишет kinopoisk_extras (v2.2 /films/{id}).
    """
    r = (t.extra or {}).get("ratings") or {}
    kp = r.get("kp")
    if kp:
        return kp
    if t.rating:
        return t.rating
    return r.get("primary") or r.get("shikimori")


def title_card(t: Title) -> dict:
    # картинки — только с Кинопоиска (см. services/images): TMDB-ссылки
    # части посетителей не грузятся — не отдаём их вовсе
    wide = drop_tmdb_urls(t.wide_urls)
    return {
        "id": t.id,
        "title": t.name_ru,
        "alt": t.name_orig,
        "year": t.year,
        "type": KIND_RU.get(t.kind, t.kind),
        "kind": t.kind,
        "genres": [g.name_ru for g in t.genres],
        "country": [c.name_ru for c in t.countries],
        "rating": _rating(t) or 0,
        "poster": t.poster_url if not is_tmdb_url(t.poster_url) else None,
        "wide": wide[0] if wide else None,
        # первые кадры ленты «Кадры» — их показывает всплывающее
        # превью карточки (как на странице тайтла), без запросов к API
        "shots": (t.stills or [])[:4],
        "isNew": t.is_new,
        "ongoing": t.release_status == "ongoing",
        "pop": t.popularity,
        "added": t.created_at.date().isoformat() if t.created_at else None,
        "desc": t.description,
    }


def title_full(t: Title, status: dict | None = None, progress: dict | None = None) -> dict:
    wide = drop_tmdb_urls(t.wide_urls)
    ratings = (t.extra or {}).get("ratings") or {}
    ext = {e.source: e.value for e in t.external}
    return {
        **title_card(t),
        "wide": wide[0] if wide else None,
        "wideList": wide,
        "stills": t.stills or [],
        "trailer": t.trailer_url,
        "ratings": ratings,
        "externalIds": {"kp": ext.get("kinopoisk"), "shiki": ext.get("shikimori"),
                        "imdb": ext.get("imdb"), "anilibria": ext.get("anilibria"),
                        "kodik": ext.get("kodik")},
        "age": t.age_rating,
        "duration": t.duration_min,
        "endYear": t.end_year,
        "seasonNumber": t.season_number,     # аниме: номер сезона во франшизе
        "franchiseId": t.franchise_id,
        "status": status,                     # статус пользователя (mylist)
        "progress": progress,                 # «вы остановились»
    }


async def _user_status(db, user, title_id: int) -> dict | None:
    if user is None:
        return None
    row = await db.get(ListStatus, {"user_id": user.id, "title_id": title_id})
    if not row:
        return None
    return {"status": row.status, "score": row.score, "episodes": row.episodes_watched,
            "fav": row.favorite, "added": row.added_at.isoformat() if row.added_at else None}


async def _user_progress(db, user, title_id: int) -> dict | None:
    if user is None:
        return None
    row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title_id})
    if not row:
        return None
    return {"src": row.source_id, "season": row.season, "ep": row.episode,
            "voice": row.voice, "pct": round(row.position_pct, 3)}


# ---------- поиск: вспомогательное ----------

# кандидатов для скоринга в Python берём не больше этого (как LIMIT 300
# в старом каталоге — поисковый LIKE по блобу и так отсекает почти всё)
SEARCH_CANDIDATE_CAP = 400


def _name_score(nq: str, t: Title) -> int:
    """Лучший балл по всем названиям тайтла (рус/ориг/альтернативные)."""
    names = [t.name_ru, t.name_orig, *(t.alt_names or [])]
    return max((score_name(nq, normalize_title(n)) for n in names if n), default=0)


def _has_kinopoisk(t: Title) -> bool:
    return any(e.source == "kinopoisk" for e in (t.external or []))


def _trgm_fuzzy(db, col, nq: str):
    """Условие нечёткого поиска pg_trgm для колонки-блоба: None вне PostgreSQL.

    • col % nq  — similarity на весь блоб (все названия разом);
    • col %> nq — word_similarity: запрос против наилучшего «окна» блоба,
      т.е. одного названия внутри блоба. Пропущенная/лишняя буква
      («сверхестественное» без ъ) даёт word_similarity ~0.88 против
      ~0.26 у similarity — блоб из нескольких названий разжижает
      обычную похожесть, поэтому %> и ловит опечатки (как partial_ratio
      в старом каталоге).
    """
    bind = db.bind
    if bind is None or bind.dialect.name != "postgresql":
        return None
    return or_(col.op("%")(nq), col.op("%>")(nq))


async def _lower_word_sim_threshold(db) -> None:
    """Порог word_similarity 0.5 локально в текущей транзакции.

    Дефолтный 0.6 пропускает одну потерянную букву в коротких названиях;
    мусор всё равно отсекает Python-скоринг (score_name в _ranked).
    """
    await db.execute(
        text("SELECT set_config('pg_trgm.word_similarity_threshold', '0.5', true)")
    )


# Работает ли pg_trgm с кириллицей в ЭТОЙ базе (вердикт кэшируется на процесс).
# На C-локали (portable PostgreSQL с --locale=C) триграммы из кириллицы не
# извлекаются — similarity всегда 0 и SQL-фаза нечёткого поиска молча не
# находит опечатки. Тогда нужен Python-фолбэк (скорим все названия сами).
# НО: раньше фолбэк запускался по «trgm ничего не добавил», что верно для
# ЛЮБОГО нормального запроса без опечаток — и Python грузил всю таблицу
# (тайтлы+персоны+мангу, десятки тысяч строк) на каждый поиск. Отсюда
# тормоза. Теперь фолбэк включается только когда триграммы реально сломаны
# (проверка similarity('привет','привет') — один раз на процесс).
_TRGM_CYRILLIC_OK: bool | None = None


async def _trgm_cyrillic_works(db) -> bool:
    global _TRGM_CYRILLIC_OK
    if _TRGM_CYRILLIC_OK is None:
        try:
            val = await db.scalar(text("SELECT similarity('привет', 'привет')"))
            _TRGM_CYRILLIC_OK = bool(val) and float(val) > 0.9
        except Exception:  # noqa: BLE001 — нет pg_trgm вовсе
            _TRGM_CYRILLIC_OK = False
    return _TRGM_CYRILLIC_OK


def _fuzzy_scan_ids(rows: list, nq: str, cap: int) -> list[tuple[int, int]]:
    """Python-фолбэк нечёткого поиска: [(score, id)], лучший — первый.

    pg_trgm на C-локали (portable PostgreSQL с --locale=C) не извлекает
    триграммы из кириллицы — similarity/word_similarity всегда 0, и SQL-фаза
    нечёткого поиска молча не находит опечатки (на «правильных» локалях
    всё работает, поэтому тесты в песочнице зелёные). Делаем как старый
    каталог: скорим все названия score_name'ом — точное/префикс/подстрока,
    иначе допуск на опечатки через partial_ratio («сверхестественное»
    без ъ находит «сверхъестественное»).

    rows — [(id, (название, …))], альтернативные названия уже развёрнуты.
    Быстрый префильтр по общим символам отсекает заведомо чужое, не
    вычисляя difflib-похожесть для каждого названия.
    """
    if len(nq) < 2:
        return []
    nq_chars = set(nq)
    floor = max(2.0, len(nq_chars) * 0.6)
    out: list[tuple[int, int]] = []
    for tid, names in rows:
        best = 0
        for name in names:
            if not name:
                continue
            nn = normalize_title(name)
            if not nn or len(nq_chars & set(nn)) < floor:
                continue  # меньше 60% символов запроса — заведомо не то
            s = score_name(nq, nn)
            if s > best:
                best = s
            if best >= 100:
                break
        if best > 0:
            out.append((best, tid))
    out.sort(key=lambda p: (-p[0], p[1]))
    return out[:cap]


async def _fuzzy_titles_python(db, nq: str, cap: int = 40) -> list[Title]:
    """Кандидаты-тайтлы для нечёткого поиска без pg_trgm (C-локаль БД)."""
    rows = await db.execute(
        select(Title.id, Title.name_ru, Title.name_orig, Title.alt_names)
    )
    flat = [(tid, (nr, no, *(alt or []))) for tid, nr, no, alt in rows.all()]
    scored = _fuzzy_scan_ids(flat, nq, cap)
    if not scored:
        return []
    by_id = {
        t.id: t for t in await db.scalars(
            select(Title)
            .options(selectinload(Title.genres), selectinload(Title.countries))
            .where(Title.id.in_([tid for _, tid in scored]))
        )
    }
    return [by_id[tid] for _, tid in scored if tid in by_id]


async def _fuzzy_manga_python(db, nq: str, cap: int) -> list[MangaTitle]:
    """Кандидаты-манга для нечёткого поиска без pg_trgm (C-локаль БД)."""
    rows = await db.execute(select(MangaTitle.id, MangaTitle.name_ru, MangaTitle.name_orig))
    scored = _fuzzy_scan_ids([(mid, (nr, no)) for mid, nr, no in rows.all()], nq, cap)
    if not scored:
        return []
    by_id = {
        m.id: m for m in await db.scalars(
            select(MangaTitle).where(MangaTitle.id.in_([mid for _, mid in scored]))
        )
    }
    return [by_id[mid] for _, mid in scored if mid in by_id]


async def _fuzzy_persons_python(db, nq: str, cap: int) -> list[Person]:
    """Кандидаты-персоны для нечёткого поиска без pg_trgm (C-локаль БД)."""
    rows = await db.execute(select(Person.id, Person.name_ru, Person.name_orig))
    scored = _fuzzy_scan_ids([(pid, (nr, no)) for pid, nr, no in rows.all()], nq, cap)
    if not scored:
        return []
    by_id = {
        p.id: p for p in await db.scalars(
            select(Person).where(Person.id.in_([pid for _, pid in scored]))
        )
    }
    return [by_id[pid] for _, pid in scored if pid in by_id]


async def _match_genre_ids(db, wanted_lower: list[str]) -> list[int]:
    """id жанров, чьё имя/слаг совпадает с одним из wanted (в нижнем регистре).

    Сравнение в Python, а не в SQL lower(): portable PostgreSQL с --locale=C
    не умеет lower() для кириллицы — русский фильтр по жанрам молчал бы.
    """
    rows = await db.execute(select(Genre.id, Genre.name_ru, Genre.slug))
    return [
        gid for gid, name_ru, slug in rows
        if (name_ru or "").lower() in wanted_lower or (slug or "").lower() in wanted_lower
    ]


async def _match_country_ids(db, wanted_lower: list[str]) -> list[int]:
    rows = await db.execute(select(Country.id, Country.name_ru))
    return [cid for cid, name_ru in rows if (name_ru or "").lower() in wanted_lower]


# ---------- список тайтлов (каталог) ----------

@router.get("/titles")
async def list_titles(
    db: DbDep, user: OptionalUser,
    page: int = 1, limit: int = 24,
    kind: str = "", genre: str = "", exclude_genre: str = "",
    country: str = "", exclude_country: str = "",
    era: str = "", rating_min: int | None = None, rating_low: bool = False,
    status: str = "", q: str = "", sort: str = "pop",
    franchise: int | None = None, random_pick: int | None = None,
):
    """Фильтры каталога. kind: film|serial|anime|cartoon (через запятую).
    era: 2020|2010|2000|old. sort: pop|rating|new|year|alpha."""
    pg = Page(page, limit)
    conds = []

    if kind:
        kinds = [k.strip() for k in kind.split(",") if k.strip() in KIND_RU]
        if kinds:
            conds.append(Title.kind.in_(kinds))
    if genre:
        # несколько жанров — все должны быть у тайтла (AND), как в панели
        # фильтров каталога фронта; имя или слаг — без разницы.
        # Сопоставление имени — в Python (см. _match_genre_ids)
        for name in [g.strip().lower() for g in genre.split(",") if g.strip()]:
            g_ids = await _match_genre_ids(db, [name])
            if not g_ids:
                conds.append(Title.id < 0)  # жанр не найден — пусто
                continue
            conds.append(Title.id.in_(
                select(TitleGenre.title_id).where(TitleGenre.genre_id.in_(g_ids))
            ))
    if exclude_genre:
        names = [g.strip().lower() for g in exclude_genre.split(",") if g.strip()]
        g_ids = await _match_genre_ids(db, names)
        if g_ids:
            conds.append(~Title.id.in_(
                select(TitleGenre.title_id).where(TitleGenre.genre_id.in_(g_ids))
            ))
    if country:
        names = [c.strip().lower() for c in country.split(",") if c.strip()]
        c_ids = await _match_country_ids(db, names)
        if c_ids:
            conds.append(Title.id.in_(
                select(TitleCountry.title_id).where(TitleCountry.country_id.in_(c_ids))
            ))
        else:
            conds.append(Title.id < 0)  # страна не найдена — пусто
    if exclude_country:
        names = [c.strip().lower() for c in exclude_country.split(",") if c.strip()]
        c_ids = await _match_country_ids(db, names)
        if c_ids:
            conds.append(~Title.id.in_(
                select(TitleCountry.title_id).where(TitleCountry.country_id.in_(c_ids))
            ))

    if era:
        if era == "old":
            conds.append(or_(Title.year < 2000, Title.year.is_(None)))
        else:
            conds.append(Title.year >= int(era))
            upper = int(era) + 10
            conds.append(Title.year < upper)
    if rating_min:
        conds.append(Title.rating >= rating_min)
    if rating_low:
        conds.append(or_(Title.rating < 7, Title.rating.is_(None)))
    if status == "ongoing":
        conds.append(Title.release_status == "ongoing")
    elif status == "done":
        conds.append(Title.release_status == "done")
    if franchise:
        conds.append(Title.franchise_id == franchise)
    if q:
        # поиск по нормализованному блобу — не зависит от локали БД и учитывает
        # альтернативные названия (name_ru + name_orig + alt_names)
        like = f"%{normalize_title(q)}%"
        conds.append(Title.search_blob.like(like))

    # ---------- сортировка: как в старой версии (_SORT_SQL) ----------
    # COALESCE-схема старого каталога: NULL/пусто → 0 → В КОНЕЦ выдачи.
    # Поэтому тайтлы без рейтинга не вылезают первыми при «по рейтингу»,
    # а kodik-минималки без голосов (индийские сериалы и старые записи)
    # при «по популярности» уходят в самый конец. id в хвосте — стабильная
    # пагинация (как canonical_id в старой версии).
    voted = func.coalesce(Title.vote_count, 0)
    rated = func.coalesce(Title.rating, 0)
    order = {
        # «популярные» (дефолт): голоса TMDB, затем рейтинг, затем id
        "pop": [voted.desc(), rated.desc(), Title.id],
        # «по рейтингу»: рейтинг (без рейтинга — в конец), добор голосами
        "rating": [rated.desc(), voted.desc(), Title.id],
        # «сначала новые»: по дате появления записи в каталоге
        "new": [Title.created_at.desc(), Title.id],
        # «по году»: год (без года — в конец), добор голосами, id
        "year": [func.coalesce(Title.year, 0).desc(), voted.desc(), Title.id],
        "alpha": [func.lower(Title.name_ru), Title.id],
    }[sort if sort in ("pop", "rating", "new", "year", "alpha") else "pop"]

    stmt = select(Title).where(*conds) if conds else select(Title)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await db.scalars(stmt.order_by(*order).offset(pg.offset).limit(pg.limit))
    items = [title_card(t) for t in rows]
    if random_pick:
        rnd = await db.scalars(stmt.order_by(func.random()).limit(random_pick))
        return {"items": [title_card(t) for t in rnd]}
    return {"items": items, "meta": pg.meta(total or 0)}


@router.get("/titles/random")
async def random_title(db: DbDep, kind: str = ""):
    conds = [Title.kind == kind] if kind in KIND_RU else []
    row = await db.scalar(select(Title).where(*conds).order_by(func.random()).limit(1)) if conds \
        else await db.scalar(select(Title).order_by(func.random()).limit(1))
    if not row:
        raise ApiError("not_found", "Тайтлы не загружены", 404)
    return title_card(row)


# ---------- один тайтл ----------

async def _load_title(db, title_id: int) -> Title:
    t = await db.scalar(
        select(Title)
        .options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.id == title_id)
    )
    if not t:
        raise ApiError("not_found", "Тайтл не найден", 404)
    return t


@router.get("/titles/{title_id}")
async def get_title(title_id: int, db: DbDep, user: OptionalUser):
    t = await _load_title(db, title_id)

    # Кинопоиск: кадры/актёры/хронология — ленивый сбор с записью в БД
    # (тот же механизм, что у spaces/title — маркеры в extra не дают двойной работы)
    try:
        from app.services.kinopoisk_extras import ensure_title_extras

        await ensure_title_extras(db, t)
    except Exception:  # noqa: BLE001 — карточка не должна 500-ить
        pass
    return title_full(
        t,
        status=await _user_status(db, user, t.id),
        progress=await _user_progress(db, user, t.id),
    )


@router.get("/titles/{title_id}/chronology")
async def chronology(title_id: int, db: DbDep):
    """Хронология: франшиза (аниме-каталог) либо приквелы/сиквелы
    Кинопоиска (extra["kp_chronology"], собирает kinopoisk_extras).
    [{t: карточка, kind: «Сезон 1»|«Сиквел»|…, current: bool}]"""
    t = await _load_title(db, title_id)
    if not t.franchise_id:
        try:
            from app.services.kinopoisk_extras import kp_chronology_items

            items, _ = await kp_chronology_items(db, t)
            return {"franchise": None, "items": items}
        except Exception:  # noqa: BLE001
            return {"franchise": None, "items": []}
    rows = await db.scalars(
        select(Title)
        .options(selectinload(Title.genres))
        .where(Title.franchise_id == t.franchise_id)
        .order_by(asc(Title.timeline_position), asc(Title.season_number))
    )
    items = []
    for row in rows:
        items.append({
            "t": title_card(row),
            "kind": row.timeline_kind or (f"Сезон {row.season_number}" if row.season_number else None),
            "current": row.id == t.id,
        })
    fr = await db.get(Franchise, t.franchise_id)
    return {
        "franchise": {"id": fr.id, "title": fr.name_ru, "orig": fr.name_orig} if fr else None,
        "items": items,
    }


@router.get("/titles/{title_id}/similar")
async def similar(title_id: int, db: DbDep, limit: int = 12):
    """Похожие тайтлы: Кинопоиск (/similars, собирает kinopoisk_extras
    в extra["kp_similars"]) → фолбэк — ручной подбор из БД."""
    t = await _load_title(db, title_id)

    items: list[Title] = []
    try:  # похожее с Кинопоиска — как на старом сайте
        from app.services.kinopoisk_extras import kp_similar_items

        items = (await kp_similar_items(db, t))[:limit]
    except Exception:  # noqa: BLE001 — фолбэк на внутренний подбор
        items = []
    if not items:
        rows = await db.scalars(
            select(Title)
            .options(selectinload(Title.genres))
            .join(SimilarTitle, SimilarTitle.similar_id == Title.id)
            .where(SimilarTitle.title_id == title_id)
            .order_by(asc(SimilarTitle.position))
            .limit(limit)
        )
        items = list(rows)
    return {"items": [title_card(t) for t in items]}


@router.get("/titles/{title_id}/preview")
async def title_preview(title_id: int, db: DbDep):
    """Лёгкая карточка для всплывающего превью на карточках: кадры и
    широкий кадр. Только БД — внешние API не дёргаем (квоту Кинопоиска
    бережём), сбор кадров по-прежнему запускает открытие страницы тайтла."""
    t = await db.get(Title, title_id)
    if not t:
        raise ApiError("not_found", "Тайтл не найден", 404)
    wide = drop_tmdb_urls(t.wide_urls)
    return {
        "id": t.id,
        "title": t.name_ru,
        "wide": wide[0] if wide else None,
        "stills": (t.stills or [])[:8],
        "trailer": t.trailer_url,
    }


@router.get("/titles/{title_id}/seasons")
async def seasons(title_id: int, db: DbDep):
    """Сезоны и серии: [{n, year, tag, count, titles:[названия серий]}]"""
    await _load_title(db, title_id)
    rows = await db.scalars(
        select(Season)
        .options(selectinload(Season.episodes))
        .where(Season.title_id == title_id)
        .order_by(asc(Season.number))
    )
    return {"items": [{
        "n": s.number, "year": s.year, "tag": s.tag, "count": s.episode_count,
        "titles": [e.name_ru or f"Серия {e.number}" for e in s.episodes],
    } for s in rows]}


@router.get("/titles/{title_id}/people")
async def people(title_id: int, db: DbDep):
    """Персонажи (с сэйю) и актёры: {chars: [{name, role, va, vaId, img}],
    castPeople: [{name, role, id, img}]} — id/vaId — внутренние id персон,
    по ним открывается страница актёра/сэйю."""
    await _load_title(db, title_id)
    rows = await db.scalars(
        select(Role)
        .options(selectinload(Role.person))
        .where(Role.title_id == title_id)
        .order_by(asc(Role.position))
    )
    chars, cast = [], []
    for r in rows:
        person_name = r.person.name_ru if r.person else None
        if r.is_character:
            chars.append({"name": r.character_name, "role": r.character_role,
                          "va": person_name, "vaId": r.person_id,
                          "img": r.character_photo})
        else:
            cast.append({"name": person_name or r.character_name, "role": r.character_role,
                         "id": r.person_id,
                         "img": r.character_photo or (r.person.photo_url if r.person else None)})
    return {"chars": chars, "castPeople": cast}


@router.get("/titles/by-external/{source}/{value}")
async def by_external(source: str, value: str, db: DbDep):
    """Resolve тайтла по внешнему ID: kinopoisk|shikimori|imdb|kodik|anilibria|..."""
    row = await db.scalar(
        select(ExternalId).where(ExternalId.source == source, ExternalId.value == value)
    )
    if not row:
        raise ApiError("not_found", f"Тайтл с {source}={value} не найден", 404)
    t = await db.scalar(
        select(Title).options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.id == row.title_id)
    )
    return title_card(t)


@router.get("/titles/by-key/{key:path}")
async def by_key(key: str, db: DbDep, user: OptionalUser):
    """Resolve по любому ключу: числовой id, старый canonical_id (kp:258621,
    title:западня:1950), внешний ID или название. Для старых ссылок /t/{key}."""
    from app.services.identity import resolve_title

    key = key.strip().rstrip("/")
    t = await resolve_title(db, key)
    if not t:
        raise ApiError("not_found", f"Тайтл «{key}» не найден", 404)
    return title_full(
        t,
        status=await _user_status(db, user, t.id),
        progress=await _user_progress(db, user, t.id),
    )


# ---------- жанры и страны ----------

@router.get("/genres")
async def genres(db: DbDep, kind: str = "title"):
    rows = await db.execute(
        select(Genre.name_ru, func.count(TitleGenre.title_id))
        .join(TitleGenre, TitleGenre.genre_id == Genre.id)
        .where(Genre.kind == kind)
        .group_by(Genre.name_ru)
        .order_by(desc(func.count(TitleGenre.title_id)))
    )
    return {"items": [{"name": name, "count": cnt} for name, cnt in rows]}


@router.get("/countries")
async def countries(db: DbDep):
    rows = await db.execute(
        select(Country.name_ru, func.count(TitleCountry.title_id))
        .join(TitleCountry, TitleCountry.country_id == Country.id)
        .group_by(Country.name_ru)
        .order_by(desc(func.count(TitleCountry.title_id)))
    )
    return {"items": [{"name": name, "count": cnt} for name, cnt in rows]}


# ---------- поиск (единый: тайтлы + персоны + манга + подборки) ----------

@router.get("/search")
async def search(q: str, db: DbDep, user: OptionalUser, full: bool = False, page: int = 1):
    """Понимает: названия (рус/ориг/альтернативные, с опечатками), ссылки
    Кинопоиска/Shikimori, голые внешние ID, персоны, мангу, подборки.

    Схема как в старой версии: кандидаты — LIKE по нормализованному блобу
    всех названий (не зависит от локали БД; portable PostgreSQL с
    --locale=C не умеет lower() для кириллицы), дальше точная релевантность
    в Python (точное/префикс/подстрока, иначе допуск на опечатки).
    Возвращает группы, как движок поиска фронта.
    Формат группы единый: {"count": N, "items": [...]}, в т.ч. для пустого q.

    Полноценный поиск: если локально не нашлось — запрос уходит в Kinopoisk
    Unofficial (search-by-keyword), найденные тайтлы ЗАПИСЫВАЮТСЯ в БД —
    как /api/search/global старой версии. Без ключей/при ошибке внешнего
    API поиск молча работает по локальной БД.
    """
    q = q.strip()
    empty_groups = {
        "titles": {"count": 0, "items": []},
        "manga": {"count": 0, "items": []},
        "persons": {"count": 0, "items": []},
        "collections": {"count": 0, "items": []},
        "query": q,
    }
    if not q:
        return empty_groups

    nq = normalize_title(q)
    if not nq and not any(ch.isdigit() for ch in q):
        return empty_groups  # только пунктуация/пробелы

    like = f"%{nq}%"

    # внешние ID: «258687», «kinopoisk.ru/film/258687», «shikimori.one/animes/16498»
    digits = "".join(ch for ch in q if ch.isdigit())
    ext_conds = []
    if digits and (len(digits) >= 4 or q.strip().isdigit()):
        ext_conds.append(func.cast(ExternalId.value, String) == digits)
        if "shikimori" in q or "animes" in q or "mangas" in q:
            ext_conds = [ExternalId.source == "shikimori", ExternalId.value == digits]
        elif "kinopoisk" in q or "film" in q or "series" in q:
            ext_conds = [ExternalId.source == "kinopoisk", ExternalId.value == digits]

    # ---- тайтлы: кандидаты -> скоринг в Python ----
    t_conds = [Title.search_blob.like(like)]
    if ext_conds:
        t_conds.append(Title.id.in_(select(ExternalId.title_id).where(and_(*ext_conds))))

    stmt = select(Title).where(or_(*t_conds)).options(
        selectinload(Title.genres), selectinload(Title.countries)
    )
    total_titles = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    limit = 30 if full else 5
    candidates = list(await db.scalars(
        stmt.order_by(desc(Title.vote_count), desc(Title.popularity)).limit(SEARCH_CANDIDATE_CAP)
    ))

    def _ranked(rows: list[Title], by_ext_ids: set[int]) -> list[Title]:
        """Отсортировать по релевантности: балл > прямое совпадение по
        внешнему ID > наличие ID Кинопоиска (как в старом каталоге) > популярность."""
        ranked = []
        for t in rows:
            score = _name_score(nq, t) if nq else 0
            if not score and t.id not in by_ext_ids:
                continue
            rank = max(score, 96 if t.id in by_ext_ids else 0)
            ranked.append((rank, _has_kinopoisk(t), t.vote_count or 0, t))
        ranked.sort(key=lambda p: (p[0], p[1], p[2]), reverse=True)
        return [t for *_, t in ranked]

    ext_ids: set[int] = set()
    if ext_conds:
        ext_ids = set(await db.scalars(select(ExternalId.title_id).where(and_(*ext_conds))))

    # Нечёткие кандидаты добавляем к LIKE-подстрочным ВСЕГДА, а не только
    # при пустой выдаче. Иначе одна случайная точная подстрока глушит
    # нечёткий поиск целиком: «сверхестественное» (без ъ) LIKE'ом находит
    # «Сверх/Естественное» (там ъ нет в названии вообще), на этом
    # останавливается — и настоящий «Сверхъестественное» не попадает
    # в выдачу. Так делал и старый каталог: кандидаты по пересечению
    # триграмм + общий скоринг (см. catalog_search_sync).
    seen_ids = {t.id for t in candidates}

    def _merge(rows: list[Title]) -> bool:
        """Добавить кандидатов без дублей; True, если что-то новое есть."""
        added = False
        for t in rows:
            if t.id not in seen_ids:
                seen_ids.add(t.id)
                candidates.append(t)
                added = True
        return added

    # нечёткий поиск по триграммам (pg_trgm):
    # сначала word_similarity (опечатка в одном названии), добором — %
    fuzzy_cond = _trgm_fuzzy(db, Title.search_blob, nq) if nq else None
    trgm_added = False
    if fuzzy_cond is not None:
        try:
            await _lower_word_sim_threshold(db)
            fuzzy = list(await db.scalars(
                select(Title)
                .where(fuzzy_cond)
                .options(selectinload(Title.genres), selectinload(Title.countries))
                .order_by(desc(Title.vote_count), desc(Title.popularity))
                .limit(SEARCH_CANDIDATE_CAP)
            ))
            trgm_added = _merge(fuzzy)
        except Exception:  # noqa: BLE001 — нет pg_trgm: остаёмся без нечёткого поиска
            pass

    # фолбэк без pg_trgm: на C-локали (portable PostgreSQL с --locale=C)
    # pg_trgm не извлекает триграммы из кириллицы — similarity всегда 0
    # и SQL-фаза молча не находит опечатки. Скорим все названия в Python,
    # как делал старый каталог (score_name + partial_ratio). Запускаем
    # ТОЛЬКО если триграммы реально сломаны (C-локаль/нет расширения) —
    # раньше условием было «trgm ничего не добавил», что верно для любого
    # запроса без опечаток, и Python грузил всю таблицу на каждый поиск.
    if len(nq) >= 2 and not trgm_added and not await _trgm_cyrillic_works(db):
        try:
            _merge(await _fuzzy_titles_python(db, nq, cap=SEARCH_CANDIDATE_CAP))
        except Exception:  # noqa: BLE001
            pass

    title_rows = _ranked(candidates, ext_ids)

    # нечёткий поиск мог добавить больше, чем нашла LIKE-подстрока —
    # берём фактический размер выдачи, чтобы count не спорил с items
    # (фронт рисует «Показать все N»)
    total_titles = max(total_titles, len(title_rows))

    # ---- внешний поиск Кинопоиска: новые тайтлы сразу пишутся в БД ----
    # Перенос search/global старой версии: если локально не нашлось (или
    # нашлось мало) — спрашиваем Kinopoisk Unofficial (поиск по ключевому
    # слову, карточка по ID для ссылок kinopoisk.ru/film/…), результаты
    # upsert'ом пишем в БД (так у тайтла появляются страница, плееры,
    # mylist). Кэш в cache_entries бережёт квоту 500 запросов/сут.
    # kp-id/ссылка уже найдена локально — наружу не ходим.
    cfg = get_settings()
    if (
        cfg.search_external
        and len(q) >= cfg.search_external_min_len
        and not (ext_ids and kp_id_from_query(q))
    ):
        try:
            ext_items = await kinopoisk_search_items(q, db)
        except Exception:  # noqa: BLE001 — внешний поиск не роняет локальный
            ext_items = []
        if ext_items:
            ext_titles, created, new_cards = await upsert_search_titles(db, ext_items)
            if ext_titles:
                seen_ext = {t.id for t in title_rows}
                for t in ext_titles:  # в порядке релевантности Кинопоиска
                    if t.id not in seen_ext:
                        seen_ext.add(t.id)
                        title_rows.append(t)
                total_titles = max(total_titles, len(title_rows))
            if new_cards:
                schedule_enrich(new_cards)  # фоном добираем полные карточки

    start = (page - 1) * limit if full else 0
    page_titles = title_rows[start:start + limit]

    # ---- персоны ----
    p_stmt = select(Person).where(Person.search_blob.like(like)).order_by(desc(Person.id))
    p_total = await db.scalar(select(func.count()).select_from(p_stmt.subquery()))
    p_rows = list(await db.scalars(p_stmt.limit(20 if full else 2)))
    seen_p = {p.id for p in p_rows}

    def _merge_persons(rows: list[Person]) -> bool:
        added = False
        for p in rows:
            if p.id not in seen_p:
                seen_p.add(p.id)
                p_rows.append(p)
                added = True
        return added

    p_trgm_added = False
    if nq:
        p_fuzzy = _trgm_fuzzy(db, Person.search_blob, nq)
        if p_fuzzy is not None:
            try:
                await _lower_word_sim_threshold(db)
                p_trgm_added = _merge_persons(list(await db.scalars(
                    select(Person).where(p_fuzzy)
                    .order_by(desc(func.word_similarity(nq, Person.search_blob)), desc(Person.id))
                    .limit(20 if full else 2)
                )))
            except Exception:  # noqa: BLE001 — нет pg_trgm
                pass
    if len(nq) >= 2 and not p_trgm_added and not await _trgm_cyrillic_works(db):
        try:
            _merge_persons(await _fuzzy_persons_python(db, nq, 20 if full else 2))
        except Exception:  # noqa: BLE001
            pass
    p_total = max(p_total, len(p_rows))

    # ---- манга (манга/манхва/маньхуа) ----
    m_stmt = select(MangaTitle).where(MangaTitle.search_blob.like(like)).order_by(
        desc(MangaTitle.popularity)
    )
    m_total = await db.scalar(select(func.count()).select_from(m_stmt.subquery()))
    m_rows = list(await db.scalars(m_stmt.limit(20 if full else 3)))
    seen_m = {m.id for m in m_rows}

    def _merge_manga(rows: list[MangaTitle]) -> bool:
        added = False
        for m in rows:
            if m.id not in seen_m:
                seen_m.add(m.id)
                m_rows.append(m)
                added = True
        return added

    m_trgm_added = False
    if nq:
        m_fuzzy = _trgm_fuzzy(db, MangaTitle.search_blob, nq)
        if m_fuzzy is not None:
            try:
                await _lower_word_sim_threshold(db)
                m_trgm_added = _merge_manga(list(await db.scalars(
                    select(MangaTitle).where(m_fuzzy)
                    .order_by(desc(func.word_similarity(nq, MangaTitle.search_blob)),
                              desc(MangaTitle.popularity))
                    .limit(20 if full else 3)
                )))
            except Exception:  # noqa: BLE001 — нет pg_trgm
                pass
    if len(nq) >= 2 and not m_trgm_added and not await _trgm_cyrillic_works(db):
        try:
            _merge_manga(await _fuzzy_manga_python(db, nq, 20 if full else 3))
        except Exception:  # noqa: BLE001
            pass
    m_total = max(m_total, len(m_rows))

    # ---- подборки (публичные + свои, если авторизован) ----
    c_conds = [Collection.is_public.is_(True)]
    if user:
        c_conds.append(Collection.user_id == user.id)
    c_stmt = select(Collection).where(or_(*c_conds), func.lower(Collection.title).like(like))
    c_total = await db.scalar(select(func.count()).select_from(c_stmt.subquery()))
    c_rows = await db.scalars(c_stmt.limit(20 if full else 3))

    return {
        "titles": {"count": total_titles or 0, "items": [title_card(t) for t in page_titles]},
        "manga": {"count": m_total or 0, "items": [{
            "id": m.id, "title": m.name_ru, "alt": m.name_orig,
            "kind": m.kind, "kindRu": MANGA_KIND_RU.get(m.kind, m.kind),
            "year": m.year, "chapters": m.chapters,
            "rating": m.rating, "img": m.poster_url,
        } for m in m_rows]},
        "persons": {"count": p_total or 0, "items": [{
            "id": p.id, "title": p.name_ru, "alt": p.name_orig,
            "kind": p.kind, "img": p.photo_url,
        } for p in p_rows]},
        "collections": {"count": c_total or 0, "items": [{
            "id": c.id, "title": c.title, "author": c.user_id, "cover": c.cover_url,
        } for c in c_rows]},
        "query": q,
    }


# ---------- расписание ----------

@router.get("/schedule")
async def schedule(db: DbDep):
    """Сетка недели: [{id, wd (1=Пн..7=Вс), time, ep, fin, title: карточка}]"""
    rows = await db.execute(
        select(ScheduleSlot, Title)
        .join(Title, Title.id == ScheduleSlot.title_id)
        .options(selectinload(Title.genres))
        .order_by(asc(ScheduleSlot.weekday), asc(ScheduleSlot.time))
    )
    items = []
    for slot, t in rows:
        items.append({
            "id": t.id, "wd": slot.weekday, "time": slot.time,
            "ep": slot.episode, "fin": slot.is_final, "title": title_card(t),
        })
    return {"items": items}


@router.get("/schedule/anilibria")
async def schedule_anilibria(db: DbDep):
    """Расписание AniLiberty: неделя Пн–Вс, формат как в старой версии
    (/api/anime/home → schedule): {days: [{key, label, date, isToday,
    items}], yesterday, today, tomorrow}.

    items[i] — поля релиза (title, poster, year, genres, episode,
    next_episode, publish_time, …) + matchedId (наш titles.id, если релиз
    склеен с каталогом по shikimori/anilibria ID) + card (карточка каталога
    или заглушка с id «anilibria:<id>»). Кэш — anilibria_cache_ttl_min.
    """
    from app.services.schedule import anilibria_week_cached

    week = await anilibria_week_cached(db)
    if week is None:
        return {"days": [], "yesterday": [], "today": [], "tomorrow": []}
    # во внешний ответ _schedule-поля карточек не отдаём
    for day in week.get("days") or []:
        for item in day.get("items") or []:
            card = item.get("card")
            if isinstance(card, dict):
                item["card"] = {k: v for k, v in card.items() if k != "_schedule"}
    return week


# ---------- главная ----------

@router.get("/home")
async def home(db: DbDep, user: OptionalUser):
    """Hero + ряды (как /spaces/home, но списками; у авторизованных
    первым рядом — «Продолжить просмотр»)."""
    popular = await db.scalars(
        select(Title).options(selectinload(Title.genres), selectinload(Title.countries))
        .where(Title.vote_count > 0)
        .order_by(desc(Title.vote_count), desc(Title.rating), Title.id).limit(12)
    )
    pop_items = [title_card(t) for t in popular]
    hero = pop_items[0] if pop_items else None

    rows = []
    if user:
        cont = await db.scalars(
            select(Title)
            .options(selectinload(Title.genres), selectinload(Title.countries))
            .join(WatchProgress, WatchProgress.title_id == Title.id)
            .where(WatchProgress.user_id == user.id)
            .order_by(desc(WatchProgress.updated_at)).limit(10)
        )
        cont_items = []
        for t in cont:
            prog = await db.get(WatchProgress, {"user_id": user.id, "title_id": t.id})
            card = title_card(t)
            card["progress"] = {"season": prog.season, "ep": prog.episode, "pct": prog.position_pct}
            cont_items.append(card)
        if cont_items:
            rows.append({"key": "continue", "title": "Продолжить просмотр", "items": cont_items})
    if pop_items:
        rows.append({"key": "popular", "title": "Популярное", "items": pop_items[:10]})
    new_items = await db.scalars(
        select(Title).options(selectinload(Title.genres))
        .order_by(desc(Title.created_at)).limit(10)
    )
    rows.append({"key": "new", "title": "Новинки", "items": [title_card(t) for t in new_items]})
    return {"hero": hero, "rows": rows}


# ---------- персоны ----------

@router.get("/persons/{person_id}")
async def get_person(person_id: int, db: DbDep):
    p = await db.get(Person, person_id)
    if not p:
        raise ApiError("not_found", "Персона не найдена", 404)

    # карточка актёра из Кинопоиска (факты, рост, день рождения) — лениво,
    # один раз на персону; дальше — из БД
    try:
        from app.services.kinopoisk_extras import ensure_person_details

        await ensure_person_details(db, p)
    except Exception:  # noqa: BLE001 — страница персоны не должна падать
        pass

    roles = await db.scalars(
        select(Role)
        .options(selectinload(Role.person))
        .where(or_(Role.person_id == p.id, Role.character_name == p.name_ru))
        .order_by(asc(Role.position))
    )
    titles = []
    for r in roles:
        t = await db.scalar(
            select(Title).options(selectinload(Title.genres)).where(Title.id == r.title_id)
        )
        if t:
            titles.append(title_card(t))
    return {
        "id": p.id, "title": p.name_ru, "alt": p.name_orig, "kind": p.kind,
        "img": p.photo_url, "desc": p.description, "titles": titles,
    }
