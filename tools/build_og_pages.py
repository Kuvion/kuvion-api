#!/usr/bin/env python3
"""Prerender OG-заглушек тайтлов для kuvion.github.io.

GitHub Pages — статический хостинг: он не может отдавать разные og:* для
адресов вида /title/?id=… (это один и тот же HTML). Поэтому для шаринга
используется красивый адрес /title/<id>: под него собирается маленькая
страница-заглушка с настоящими og:title/og:description/og:image
(название, описание, постер) и мгновенным переходом на /title/?id=<id>.
Мессенджеры и соцсети читают заглушку и показывают карточку с постером.

Скрипт берёт каталог из живого API (адрес — из api-url.json фронта),
сортирует по популярности и пишет заглушки для первых --limit тайтлов
(по умолчанию 2000 — это все популярные позиции; длинный хвост каталога
в 57k тайтлов остаётся без заглушек, ссылки на него работают через
404.html-переход). Повторный запуск безопасен: существующие заглушки
не перезаписываются без --force.

Запуск из корня kuvion-api:
    python tools/build_og_pages.py --front ../kuvion.github.io [--limit 2000]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

SITE = "https://kuvion.github.io"
DEFAULT_IMG = f"{SITE}/assets/og/og-default.png"
PAGE = 100


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=" prerender OG-заглушек тайтлов")
    p.add_argument("--front", required=True, help="каталог репозитория kuvion.github.io")
    p.add_argument("--limit", type=int, default=2000, help="сколько тайтлов обработать")
    p.add_argument("--api", default="", help="адрес API (по умолчанию из api-url.json)")
    p.add_argument("--force", action="store_true", help="переписать существующие заглушки")
    return p.parse_args()


def api_base(front: Path, explicit: str) -> str:
    if explicit:
        return explicit.rstrip("/")
    cfg = front / "api-url.json"
    try:
        return json.loads(cfg.read_text("utf-8"))["apiUrl"].rstrip("/")
    except Exception as ex:  # noqa: BLE001
        raise SystemExit(f"не удалось прочитать {cfg}: {ex}") from None


def get_json(base: str, path: str) -> dict:
    req = urllib.request.Request(
        base + path, headers={"User-Agent": "kuvion-og-builder", "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def clean(text: str | None, limit: int = 200) -> str:
    if not text:
        return ""
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def description(card: dict) -> str:
    desc = clean(card.get("desc"), 200)
    if desc:
        return desc
    parts = []
    if card.get("type"):
        parts.append(str(card["type"]))
    if card.get("year"):
        parts.append(str(card["year"]))
    genres = ", ".join(card.get("genres") or [])
    head = ", ".join(p for p in parts if p)
    if genres:
        return clean(f"{head}. Жанры: {genres}. Смотрите онлайн на Kuvion.", 200)
    return "Смотрите онлайн на Kuvion — фильмы, сериалы, аниме и манга в одном месте."


def og_type(card: dict) -> str:
    return "video.movie" if card.get("kind") == "film" else "video.tv_show"


def stub_html(card: dict) -> str:
    tid = str(card.get("id", "")).strip()
    title = clean(card.get("title") or "Тайтл", 120) or "Тайтл"
    desc = description(card)
    img = (card.get("poster") or DEFAULT_IMG).strip()
    year = card.get("year")
    title_tag = f"{title} ({year}) — Kuvion" if year else f"{title} — Kuvion"
    e = html.escape
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>{e(title_tag)}</title>
<meta name="description" content="{e(desc)}">
<link rel="canonical" href="{SITE}/title/?id={tid}">
<meta property="og:type" content="{og_type(card)}">
<meta property="og:site_name" content="Kuvion">
<meta property="og:locale" content="ru_RU">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:image" content="{e(img, quote=True)}">
<meta property="og:image:alt" content="Постер «{e(title)}»">
<meta property="og:url" content="{SITE}/title/{tid}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{e(title)} — Kuvion">
<meta name="twitter:description" content="{e(desc)}">
<meta name="twitter:image" content="{e(img, quote=True)}">
<script>location.replace('/title/?id={tid}');</script>
<meta http-equiv="refresh" content="0; url=/title/?id={tid}">
</head>
<body style="margin:0;background:#0b0b0e;color:#fff;font-family:system-ui,-apple-system,sans-serif;display:grid;place-items:center;height:100vh">
<p style="font-size:16px"><a href="/title/?id={tid}" style="color:#fff">Открыть «{e(title)}» на Kuvion</a></p>
</body>
</html>
"""


def main() -> None:
    args = parse_args()
    front = Path(args.front).resolve()
    base = api_base(front, args.api)
    limit = max(1, args.limit)
    written = skipped = 0

    page = 1
    fetched = 0
    while fetched < limit:
        data = get_json(base, f"/api/v1/titles?page={page}&limit={PAGE}&sort=pop")
        items = data.get("items") or []
        if not items:
            break
        for card in items:
            if fetched >= limit:
                break
            fetched += 1
            tid = str(card.get("id", "")).strip()
            if not tid.isdigit():
                continue
            target = front / "title" / tid / "index.html"
            if target.exists() and not args.force:
                skipped += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(stub_html(card), encoding="utf-8")
            written += 1
        page += 1

    print(f"OK: заглушек записано {written}, пропущено {skipped}, "
          f"обработано тайтлов {fetched} (лимит {limit})")


if __name__ == "__main__":
    sys.exit(main())
