#!/usr/bin/env python3
"""Наполнить каталог из TMDB вручную (те же списки, что на главной).

Используется, чтобы обновить каталог/главную без ожидания: сеялка
идемпотентна — существующие карточки не перезаписываются.

Запуск (из корня kuvion-api, при настроенном .env/keys.json):
  python -m scripts.seed_tmdb                # списки по 20 карточек
  python -m scripts.seed_tmdb --limit 40     # крупнее выборка
  python -m scripts.seed_tmdb --bridge 0     # без IMDb/KP-моста (быстрее)
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.db import create_all  # noqa: E402
from app.services.tmdb_seed import seed_from_tmdb  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Наполнить каталог kuvion-api из TMDB")
    parser.add_argument("--limit", type=int, default=20,
                        help="карточек в каждом списке (тренды/популярное/…)")
    parser.add_argument("--bridge", type=int, default=60,
                        help="скольким карточкам тянуть external_ids (Kinobox-мост)")
    args = parser.parse_args()

    await create_all()
    stats = await seed_from_tmdb(limit=max(1, min(args.limit, 100)),
                                 bridge=max(0, min(args.bridge, 200)))
    print("\n=== Итог ===")
    for key, value in stats.items():
        print(f"  {key:10} {value}")


if __name__ == "__main__":
    asyncio.run(main())
