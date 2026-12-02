"""Правила слияния записей — перенос старого _merge_records / _find_merge_entry.

Слияние консервативно: существующие данные не затираются, пустые поля
заполняются, списки объединяются, рейтинги обновляются, конфликты внешних ID
не разрешаются молча, а возвращаются вызывающему (в БД это match_candidate).
"""
from app.services.normalize import best_description, union_lists, years_compatible


def merge_external(current: dict[str, str], incoming: dict[str, str]) -> tuple[dict, list[dict]]:
    """Слияние внешних ID.

    current/incoming: {source: value}. Правила:
      • пустой источник у существующего → берём входящий;
      • значение совпадает → ничего;
      • значение отличается → конфликт (не затираем!),
        конфликт = {'source', 'current', 'incoming'}.
    """
    merged = dict(current)
    conflicts = []
    for source, value in (incoming or {}).items():
        if not value:
            continue
        if not merged.get(source):
            merged[source] = value
        elif merged[source] != value:
            conflicts.append({"source": source, "current": merged[source], "incoming": value})
    return merged, conflicts


def merge_fields(current: dict, incoming: dict) -> dict:
    """Слияние скалярных полей карточки по правилам старого каталога.

    current/incoming — плоские dict с полями Title. Возвращает обновлённый
    словарь (копию current). Рейтинги перезаписываются входящими (свежее
    данные), тексты — длиннейшим, названия/год — только если пусто.
    """
    out = dict(current)
    fill_only = (
        "name_ru", "name_orig", "year", "end_year", "poster_url", "trailer_url",
        "age_rating", "duration_min", "episode_count", "franchise_id",
        "season_number", "timeline_kind", "timeline_position",
    )
    for field in fill_only:
        if not out.get(field) and incoming.get(field):
            out[field] = incoming[field]

    # описания: остаётся более длинное
    out["description"] = best_description(out.get("description"), incoming.get("description"))
    if not out.get("short_description"):
        out["short_description"] = incoming.get("short_description")

    # рейтинги: свежий источник перезаписывает
    for field in ("rating",):
        if incoming.get(field) is not None:
            out[field] = incoming[field]

    # списки: объединяем
    out["alt_names"] = union_lists(out.get("alt_names"), incoming.get("alt_names"))
    out["genres"] = union_lists(out.get("genres"), incoming.get("genres"))
    out["countries"] = union_lists(out.get("countries"), incoming.get("countries"))

    # обложки-«wide»
    out["wide_urls"] = union_lists(out.get("wide_urls"), incoming.get("wide_urls"))
    out["stills"] = union_lists(out.get("stills"), incoming.get("stills"))

    return out


def can_merge(a: dict, b: dict) -> bool:
    """Можно ли вообще сливать две записи (грубая проверка, как в старом коде):
    совместимый год (±1) и совместимые категории (аниме и мультфильм — да,
    фильм и сериал — нет)."""
    kind_a, kind_b = a.get("kind"), b.get("kind")
    if kind_a and kind_b:
        compat = {
            "anime": {"anime", "cartoon", "serial"},
            "cartoon": {"cartoon", "anime", "film"},
            "serial": {"serial", "anime"},
            "film": {"film", "cartoon"},
        }
        if kind_b not in compat.get(kind_a, {kind_a}):
            return False
    return years_compatible(a.get("year"), b.get("year"))
