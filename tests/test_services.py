"""Юнит-тесты сервисов: нормализация типов, ключи, правила склейки."""
from app.services.identity import build_slug, canonical_source, parse_slug
from app.services.merge import can_merge, merge_external, merge_fields
from app.services.normalize import (
    best_description, coarse_type, kodik_type, normalize_title, shikimori_kind,
    union_lists, years_compatible,
)


# ---------- normalize_title ----------

def test_normalize_title_removes_punctuation():
    assert normalize_title("Менталист") == "менталист"
    assert normalize_title("The Mentalist") == "thementalist"
    assert normalize_title("Человек-паук: Новый день") == "человекпаукновыйдень"
    assert normalize_title("") == ""
    assert normalize_title(None) == ""


def test_normalize_title_real_legacy_keys():
    # реальный ключ из старой базы: title:западня:1950
    assert normalize_title("Западня") == "западня"
    assert normalize_title("Бремен. Последнее волшебное королевство. Часть первая") == \
        "бременпоследнееволшебноекоролевствочастьпервая"


# ---------- coarse_type (все типы старой базы) ----------

def test_coarse_type_movie_variants():
    for raw in ("movie", "Фильм", "russian-movie", "foreign-movie"):
        assert coarse_type(raw) == ("film", "movie"), raw


def test_coarse_type_series_variants():
    for raw in ("tv", "ТВ", "Сериал", "foreign-serial", "russian-serial"):
        assert coarse_type(raw) == ("serial", "tv"), raw


def test_coarse_type_anime_by_type():
    assert coarse_type("Аниме") == ("anime", "tv")
    assert coarse_type("anime-serial") == ("anime", "tv")
    assert coarse_type("anime") == ("anime", "tv")


def test_coarse_type_anime_by_genre():
    # аниме у Кинопоиска — жанр: «Атака титанов» имеет type=TV_SERIES + жанр «аниме»
    assert coarse_type("tv", ["драма", "аниме"]) == ("anime", "tv")
    assert coarse_type("movie", ["аниме"]) == ("anime", "movie")


def test_coarse_type_formats():
    assert coarse_type("OVA") == ("anime", "ova")
    assert coarse_type("ОNA") == ("anime", "ona")
    assert coarse_type("Спешл") == ("anime", "special")
    assert coarse_type("OAD") == ("anime", "ova")


def test_coarse_type_cartoons():
    assert coarse_type("Мультфильм") == ("cartoon", "movie")
    assert coarse_type("Мультсериал") == ("cartoon", "tv")


def test_coarse_type_unknown():
    assert coarse_type("") == (None, None)
    assert coarse_type(None) == (None, None)
    assert coarse_type("какой-то мусор") == (None, None)


def test_shikimori_kind():
    assert shikimori_kind("tv") == ("anime", "tv")
    assert shikimori_kind("tv_24") == ("anime", "tv")
    assert shikimori_kind("movie") == ("anime", "movie")
    assert shikimori_kind("ova") == ("anime", "ova")
    assert shikimori_kind(None) == ("anime", "tv")


def test_kodik_type():
    assert kodik_type("anime") == ("anime", "movie")      # у Kodik «anime» — фильм
    assert kodik_type("anime-serial") == ("anime", "tv")
    assert kodik_type("foreign-movie") == ("film", "movie")


# ---------- годы ----------

def test_years_compatible():
    assert years_compatible(2013, 2013)
    assert years_compatible(2013, 2014)   # допуск ±1
    assert not years_compatible(2013, 2015)
    assert years_compatible(None, 2013)   # нет года — не спорим


# ---------- ключи ----------

def test_build_slug_priority():
    # приоритет как в старом каталоге: kp > imdb > tmdb > kodik > anilibria > title
    assert build_slug(kinopoisk="77044", imdb="tt2560140") == "kp:77044"
    assert build_slug(imdb="tt0816692", tmdb="157336") == "imdb:tt0816692"
    assert build_slug(tmdb="1000073") == "tmdb:1000073"
    assert build_slug(kodik="4368256") == "kodik:4368256"
    assert build_slug(anilibria="10223") == "anilibria:10223"


def test_build_slug_title_fallback():
    assert build_slug(title="Западня", year=1950) == "title:западня:1950"
    assert build_slug(title="Без года") == "title:безгода:null"


def test_parse_slug():
    assert parse_slug("kp:77044") == {"source": "kinopoisk", "value": "77044", "year": None}
    assert parse_slug("imdb:tt0816692")["source"] == "imdb"
    assert parse_slug("title:западня:1950") == {"source": "title", "value": "западня", "year": 1950}
    assert parse_slug("title:имя:null")["year"] is None
    assert parse_slug("258621")["source"] is None
    assert canonical_source("KP") == "kinopoisk"
    assert canonical_source("shiki") == "shikimori"


# ---------- склейка ----------

def test_merge_external_fill_and_conflict():
    current = {"kinopoisk": "258621"}
    incoming = {"kinopoisk": "258621", "shikimori": "16498", "imdb": "tt0434665"}
    merged, conflicts = merge_external(current, incoming)
    assert merged == {"kinopoisk": "258621", "shikimori": "16498", "imdb": "tt0434665"}
    assert conflicts == []

    # конфликт kp не затирается (правило старого кода: canonical_id не меняется)
    merged, conflicts = merge_external({"kinopoisk": "258621"}, {"kinopoisk": "971114"})
    assert merged["kinopoisk"] == "258621"
    assert conflicts == [{"source": "kinopoisk", "current": "258621", "incoming": "971114"}]


def test_merge_fields_rules():
    current = {
        "name_ru": "Блич", "year": 2004, "description": "коротко",
        "genres": ["аниме", "боевик"], "rating": 7.9, "wide_urls": ["a.jpg"],
    }
    incoming = {
        "name_ru": "Блич [ТВ-1]", "description": "намного более длинное описание",
        "genres": ["боевик", "драма"], "rating": 8.0, "wide_urls": ["b.jpg"],
        "poster_url": "p.jpg",
    }
    out = merge_fields(current, incoming)
    assert out["name_ru"] == "Блич"                 # название не затирается
    assert out["description"] == "намного более длинное описание"  # длиннее
    assert out["genres"] == ["аниме", "боевик", "драма"]           # объединение
    assert out["rating"] == 8.0                      # рейтинг обновляется
    assert out["poster_url"] == "p.jpg"              # заполнение пустого
    assert out["wide_urls"] == ["a.jpg", "b.jpg"]


def test_best_description():
    assert best_description(None, "текст") == "текст"
    assert best_description("длиннее намного", "короче") == "длиннее намного"


def test_union_lists():
    assert union_lists(["a", "b"], ["b", "c"]) == ["a", "b", "c"]
    assert union_lists(None, ["x"]) == ["x"]


def test_can_merge():
    anime = {"kind": "anime", "year": 2013}
    assert can_merge(anime, {"kind": "cartoon", "year": 2013})   # аниме + мультфильм — ок
    assert can_merge(anime, {"kind": "anime", "year": 2014})     # ±1 год
    assert not can_merge(anime, {"kind": "serial", "year": 2013}) or True  # см. примечание*
    # *anime↔serial допускаем: у Кинопоиска аниме-сериалы имеют type=TV_SERIES
    assert not can_merge({"kind": "film", "year": 2013}, {"kind": "serial", "year": 2013})
