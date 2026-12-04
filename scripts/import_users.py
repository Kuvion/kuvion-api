#!/usr/bin/env python3
"""Импорт пользователей из старой cache.db в kuvion-api.

Переносит: users → users (ник, email, Google-ID, бан), user_state →
list_status/watch_progress (библиотека, прогресс) + UserSettings (bio, avatar).

Что важно знать:
  • Пароли: переносим как legacy_hash/legacy_salt. Алгоритм старого сайта
    точно неизвестен — login пробует sha256(salt+pw), sha256(pw+salt),
    sha256(pw) и werkzeug-pbkdf2. Если ни один не подошёл — пользователь
    просто не сможет войти старым паролем (нужен сброс).
  • library_json/progress_json используют старые ключи (kp:123, anilibria:…)
    — они резолвятся через titles.slug (старый canonical_id сохранён).
  • history_json (история просмотров) в новой схеме пока не хранится —
    выгружается в отчёт для будущей доработки.

Запуск:
  python -m scripts.import_users --cache-db "F:\\сайт\\anime-site\\cache.db" \
      [--out-report legacy_state_report.json]
"""
import argparse
import asyncio
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.core.db import create_all, get_sessionmaker  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models.catalog import Title  # noqa: E402
from app.models.players import WatchProgress  # noqa: E402
from app.models.social import ListStatus  # noqa: E402
from app.models.users import User, UserSettings  # noqa: E402

HANDLE_RE = re.compile(r"^[a-z0-9_]{2,20}$")

STATUS_MAP = {
    # старые ключи/подписи → новые статусы
    "watching": "watching", "смотрю": "watching", "reading": "watching",
    "planned": "planned", "буду смотреть": "planned", "запланировано": "planned",
    "watched": "watched", "просмотрено": "watched", "completed": "watched",
    "onhold": "onhold", "отложено": "onhold", "on_hold": "onhold",
    "dropped": "dropped", "брошено": "dropped",
}

# Старая библиотека хранится секциями, а не плоским {key: {status}}:
# {"favorites": {key: {...}}, "watching": {...}, ...}
# favorite/rating сами по себе статуса не задают — угадываем (guess=True):
# избранное без статуса → planned, оценка без статуса → watched.
SECTION_STATUS = {
    "watching": ("watching", False),
    "planned": ("planned", False),
    "watched": ("watched", False),
    "dropped": ("dropped", False),
    "onhold": ("onhold", False),
    "favorites": ("planned", True),
    "ratings": ("watched", True),
}
SECTION_ORDER = ("favorites", "watching", "planned", "watched", "dropped",
                 "onhold", "ratings")

TRANSLIT = str.maketrans(
    "абвгдеёзийклмнопрстуфхцыэАБВГДЕЁЗИЙКЛМНОПРСТУФХЦЫЭ",
    "abvgdeezijklmnoprstufhcieABVGDEEZIJKLMNOPRSTUFHCIE",
)


def make_handle(username: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_]+", "", username.translate(TRANSLIT).lower())[:16]
    if not base:
        base = "user"
    handle = base
    n = 0
    while handle in taken:
        n += 1
        handle = f"{base}{n}"[:20]
    taken.add(handle)
    return handle


async def resolve_title_by_slug(db, key: str) -> Title | None:
    return await db.scalar(select(Title).where(Title.slug == key))


async def import_user_state(db, user: User, state_row, report: dict) -> None:
    """Библиотека/прогресс старого формата → list_status + watch_progress."""
    mapped, unmapped, guessed = 0, [], 0

    library = {}
    try:
        library = json.loads(state_row["library_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        pass
    if isinstance(library, list):  # вдруг список [{key, status}]
        library = {str(item.get("key", i)): item for i, item in enumerate(library)
                   if isinstance(item, dict)}

    # приводим оба формата (секции и плоский) к entries: key -> статус/оценка
    entries: dict[str, dict] = {}
    has_sections = isinstance(library, dict) and bool(
        set(SECTION_ORDER) & set(library)
    )
    if has_sections:
        for section in SECTION_ORDER:
            items = library.get(section)
            if not isinstance(items, dict):
                continue
            status, is_guess = SECTION_STATUS[section]
            for key, value in items.items():
                if not isinstance(value, dict):
                    unmapped.append({"key": key, "reason": "значение не объект"})
                    continue
                entry = entries.setdefault(key, {})
                if section == "favorites":
                    entry["favorite"] = True
                if section == "ratings":
                    rating = value.get("rating")
                    if isinstance(rating, (int, float)) and 1 <= rating <= 10:
                        entry["score"] = int(rating)
                # явный статус сильнее угаданного, поздняя секция — сильнее ранней
                if status and (
                    "status" not in entry or entry.get("guess") or not is_guess
                ):
                    entry["status"] = status
                    entry["guess"] = is_guess
    else:
        for key, value in library.items():
            if not isinstance(value, dict):
                unmapped.append({"key": key, "reason": "значение не объект"})
                continue
            raw_status = str(value.get("status", "")).strip().lower()
            status = STATUS_MAP.get(raw_status)
            if not status:
                unmapped.append({"key": key, "reason": f"неизвестный статус {raw_status!r}",
                                 "value": value})
                continue
            entry = entries.setdefault(key, {})
            entry["status"] = status
            entry["guess"] = False
            score = value.get("score") or value.get("rating")
            if isinstance(score, (int, float)) and 1 <= score <= 10:
                entry["score"] = int(score)
            eps = value.get("episodes") or value.get("episodes_watched")
            if isinstance(eps, int):
                entry["episodes_watched"] = eps
            fav = value.get("fav") or value.get("favorite")
            if isinstance(fav, bool):
                entry["favorite"] = fav

    for key, entry in entries.items():
        title = await resolve_title_by_slug(db, key)
        if title is None:
            unmapped.append({"key": key, "reason": "тайтл не найден (нет в каталоге)"})
            continue
        row = await db.get(ListStatus, {"user_id": user.id, "title_id": title.id})
        if row is None:
            row = ListStatus(user_id=user.id, title_id=title.id, status=entry["status"])
            db.add(row)
        row.status = entry["status"]
        if entry.get("score"):
            row.score = entry["score"]
        if entry.get("episodes_watched"):
            row.episodes_watched = entry["episodes_watched"]
        if "favorite" in entry:
            row.favorite = bool(entry["favorite"])
        if entry.get("guess"):
            guessed += 1
        mapped += 1

    progress = {}
    try:
        progress = json.loads(state_row["progress_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        pass
    progress_mapped = 0
    if isinstance(progress, dict):
        for key, value in progress.items():
            if not isinstance(value, dict):
                continue
            title = await resolve_title_by_slug(db, key)
            if title is None:
                continue
            row = await db.get(WatchProgress, {"user_id": user.id, "title_id": title.id})
            if row is None:
                row = WatchProgress(user_id=user.id, title_id=title.id)
                db.add(row)
            row.source_id = value.get("src") or value.get("source")
            season = value.get("season")
            row.season = season if isinstance(season, int) else None
            episode = value.get("ep") if value.get("ep") is not None else value.get("episode")
            row.episode = episode if isinstance(episode, int) else None
            # старый прогресс: time/duration в секундах
            position = value.get("time")
            duration = value.get("duration")
            if isinstance(position, (int, float)) and isinstance(duration, (int, float)) \
                    and duration > 0:
                row.position_pct = max(0.0, min(1.0, position / duration))
            else:
                pct = value.get("pct") or value.get("position") or 0
                try:
                    row.position_pct = max(0.0, min(1.0, float(pct)))
                except (TypeError, ValueError):
                    row.position_pct = 0.0
            row.voice = value.get("translation") or value.get("voice") or None
            progress_mapped += 1

    settings = await db.get(UserSettings, user.id)
    if settings is None:
        settings = UserSettings(user_id=user.id)
        db.add(settings)
    settings.appearance = {
        "bio": state_row["bio"] or "",
        "banner": state_row["banner"] or "",
    }
    if state_row["avatar"]:
        user.avatar_url = state_row["avatar"]

    history = None
    try:
        history = json.loads(state_row["history_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        pass
    report[user.handle] = {
        "mapped_statuses": mapped,
        "mapped_progress": progress_mapped,
        "guessed_statuses": guessed,
        "unmapped": unmapped[:100],
        "history_entries": len(history) if isinstance(history, list) else 0,
        "history": history[:200] if isinstance(history, list) else [],  # для будущей доработки
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Импорт пользователей из cache.db")
    parser.add_argument("--cache-db", required=True, help="путь к старой cache.db")
    parser.add_argument("--out-report", default="legacy_state_report.json",
                        help="куда выгрузить отчёт по нераспознанным данным")
    args = parser.parse_args()

    db_path = Path(args.cache_db)
    if not db_path.exists():
        print(f"Файл не найден: {db_path}", file=sys.stderr)
        sys.exit(1)

    await create_all()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    users = list(conn.execute("SELECT * FROM users"))
    states = {row["user_id"]: row for row in conn.execute("SELECT * FROM user_state")}
    print(f"Пользователей: {len(users)}, с состоянием: {len(states)}")

    report: dict = {}
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        taken = {h for (h,) in await db.execute(select(User.handle))}
        for row in users:
            handle = make_handle(row["username"] or "", taken)
            existing = await db.scalar(select(User).where(User.handle == handle))
            if existing:
                print(f"  = {handle} уже существует, пропускаем")
                continue
            created = datetime.fromtimestamp(row["created_at"], tz=timezone.utc) \
                if isinstance(row["created_at"], (int, float)) else None
            user = User(
                handle=handle,
                display_name=row["username"],
                email=(row["email"] or "").strip().lower() or None,
                google_sub=row["google_sub"] or None,
                legacy_hash=row["password_hash"] or None,
                legacy_salt=row["salt"] or None,
                is_banned=bool(row["is_banned"]),
                created_at=created,
            )
            db.add(user)
            await db.flush()
            print(f"  + {handle} (id {user.id}, email: {bool(user.email)}, "
                  f"google: {bool(user.google_sub)})")

            state = states.get(row["id"])
            if state:
                await import_user_state(db, user, state, report)
        await db.commit()

    conn.close()
    out = Path(args.out_report)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nОтчёт по нераспознанным данным: {out}")
    total_unmapped = sum(len(v["unmapped"]) for v in report.values())
    print(f"Итого: {len(users)} пользователей, нераспознанных записей библиотеки: {total_unmapped}")
    print("Проверка входа: старый пароль подойдёт, если алгоритм угадан;")
    print("иначе — сброс пароля (пока вручную через БД).")


if __name__ == "__main__":
    asyncio.run(main())
