#!/usr/bin/env python3
"""Публикация публичного адреса API в репозиторий фронтенда (GitHub Pages).

Фронт (kuvion.github.io) при загрузке читает /api-url.json и узнаёт, куда
слать запросы. Этот модуль обновляет файл через GitHub Contents API.

Используется двумя способами:
  1) из GUI-лаунчера (launcher.pyw) — функция publish_api_url();
  2) из командной строки:
       python scripts/publish_url.py https://xxx.trycloudflare.com \
           [--repo Kuvion/kuvion.github.io] [--token ghp_...] [--branch main]

Токен берётся (по приоритету): аргумент -> .env (GITHUB_TOKEN) -> переменная
окружения GITHUB_TOKEN. Формат файла:
  {"apiUrl": "https://...", "updatedAt": "ISO", "version": 1}

Только стандартная библиотека — модуль импортируется GUI-лаунчером, где нет
httpx/asyncio-окружения бэкенда.
"""
import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GITHUB_API = "https://api.github.com"


def read_env(path: Path | None = None) -> dict:
    """Минимальный парсер .env (KEY=VALUE, комментарии #). Без зависимостей."""
    path = path or (ROOT / ".env")
    values: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    except (OSError, UnicodeDecodeError):
        pass
    return values


def publish_api_url(url: str, repo: str = "", token: str = "",
                    branch: str = "main", path: str = "api-url.json",
                    message: str = "") -> tuple[bool, str]:
    """Обновляет api-url.json в репозитории фронта.

    Возвращает (ok, человекочитаемый результат). Ошибки НЕ бросает —
    вызывающий код (GUI) показывает текст пользователю.
    """
    url = (url or "").strip()
    env = read_env()
    repo = repo or env.get("FRONTEND_REPO") or "Kuvion/kuvion.github.io"
    branch = branch or env.get("FRONTEND_BRANCH") or "main"
    token = token or env.get("GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN", "")

    if not url:
        return False, "Пустой адрес — нечего публиковать"
    if not token:
        return False, ("Нет GitHub-токена: заполните поле в лаунчере "
                       "или GITHUB_TOKEN в .env")

    payload = {
        "apiUrl": url,
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "version": 1,
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "kuvion-launcher",
    }

    api_url = f"{GITHUB_API}/repos/{repo}/contents/{path}?ref={branch}"
    try:
        # текущий sha файла (если уже существует)
        sha = None
        try:
            with urllib.request.urlopen(
                urllib.request.Request(api_url, headers=headers), timeout=20
            ) as r:
                sha = json.load(r).get("sha")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return False, f"GitHub API: {e.code} {e.reason}"

        body = {
            "message": message or "chore: update api-url.json (backend tunnel)",
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": branch,
        }
        if sha:
            body["sha"] = sha
        req = urllib.request.Request(
            api_url, data=json.dumps(body).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"}, method="PUT",
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            json.load(r)
        return True, f"Опубликовано: {url} (сайт обновится в течение ~1 минуты)"
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.load(e).get("message", "")
        except Exception:
            pass
        return False, f"GitHub API {e.code}: {detail or e.reason}"
    except (urllib.error.URLError, OSError) as e:
        return False, f"Сеть недоступна: {e}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Опубликовать адрес API в api-url.json репозитория фронта")
    parser.add_argument("url", help="публичный адрес, например https://xxx.trycloudflare.com")
    parser.add_argument("--repo", default="", help="репозиторий (по умолчанию из .env)")
    parser.add_argument("--token", default="", help="GitHub-токен (по умолчанию из .env)")
    parser.add_argument("--branch", default="", help="ветка (по умолчанию main)")
    args = parser.parse_args()

    ok, message = publish_api_url(args.url, repo=args.repo, token=args.token,
                                  branch=args.branch)
    print(("[OK] " if ok else "[FAIL] ") + message)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
