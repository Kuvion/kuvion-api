#!/usr/bin/env python3
"""Бэкфилл vote_count из старого catalog.db (для уже перенесённой базы).

Колонка titles.vote_count (голоса TMDB) — драйвер сортировки «популярные»
и рядов главной, как vote_count_tmdb в старой версии. При переносе базы
ДО её появления у всех записей vote_count = 0: тайтлы не выстраиваются
по популярности, kodik-минималки не уходят в конец каталога.

Скрипт читает старый SQLite-каталог и проставляет голоса по совпадению
slug = canonical_id (import_legacy переносит старый ключ один-в-один).
Идемпотентен: повторный запуск просто перезапишет те же значения.

Запуск (из корня kuvion-api, при настроенном .env):
  python -m scripts.backfill_vote_count --db "F:\\сайт\\anime-site\\catalog.db"
  python -m scripts.backfill_vote_count --db catalog.db --dry-run   # без записи
"""
import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import os  # noqa: E402

os.environ.setdefault("SECRET_KEY", "backfill")
os.environ.setdefault("MODULES", "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus")

from sqlalchemy import update  # noqa: E402

from app.core.db import get_sessionmaker  # noqa: E402
from app.models.catalog import Title  # noqa: E402


def load_legacy_votes(db_path: str) -> dict[str, int]:
    """canonical_id → vote_count_tmdb из старого каталога (только > 0)."""
    if not os.path.exists(db_path):
        print(f"!! файл не найден: {db_path}")
        sys.exit(1)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT canonical_id, vote_count_tmdb FROM title_catalog "
            "WHERE vote_count_tmdb IS NOT NULL AND vote_count_tmdb > 0"
        ).fetchall()
    finally:
        conn.close()
    votes = {}
    for canonical_id, count in rows:
        try:
            votes[str(canonical_id)] = max(int(count), 0)
        except (TypeError, ValueError):
            continue
    return votes


async def main() -> None:
    parser = argparse.ArgumentParser(description="Бэкфилл titles.vote_count из старого catalog.db")
    parser.add_argument("--db", required=True, help="путь к старому catalog.db (SQLite)")
    parser.add_argument("--batch", type=int, default=1000, help="размер батча обновлений")
    parser.add_argument("--dry-run", action="store_true", help="без записи в БД (проверка)")
    args = parser.parse_args()

    votes = load_legacy_votes(args.db)
    print(f"старый каталог: записей с голосами {len(votes)}")

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        # slug (= старый canonical_id) → id; обновляем батчами по первичному
        # ключу — ORM bulk update требует id в каждой записи
        todo: list[tuple[int, int]] = []
        slugs = sorted(votes)
        for start in range(0, len(slugs), args.batch):
            chunk = slugs[start:start + args.batch]
            rows = (await db.execute(
                Title.__table__.select().where(Title.slug.in_(chunk))
            )).fetchall()
            todo.extend((r.id, votes[r.slug]) for r in rows if r.slug in votes)
        print(f"совпадений в новой базе: {len(todo)}")

        for start in range(0, len(todo), args.batch):
            await db.execute(
                update(Title),
                [{"id": tid, "vote_count": count}
                 for tid, count in todo[start:start + args.batch]],
            )
        if args.dry_run:
            await db.rollback()
            print("dry-run: изменения отменены")
        else:
            await db.commit()
            print(f"готово: обновлено {len(todo)} записей")


if __name__ == "__main__":
    asyncio.run(main())
