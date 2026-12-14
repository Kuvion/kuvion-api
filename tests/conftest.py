"""Общие настройки pytest: путь к корню репозитория + переменные окружения."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Тестовое окружение — до первого импорта app.*
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./test-smoke.db")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault(
    "MODULES",
    "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus,admin",
)
