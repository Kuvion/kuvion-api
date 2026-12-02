#!/usr/bin/env python3
"""Проба внешних источников: какие ID и поля возвращает каждый источник.

Выполняется ИИ-агентом на ПК пользователя (нужен интернет). Для каждого
источника ищем одинаковый набор известных аниме/фильмов и записываем,
какие идентификаторы и поля приходят — из этого строится карта склейки
kinopoisk ↔ shikimori ↔ kodik ↔ anilibria.

Источники:
  shikimori  — без ключа (User-Agent)
  anilibria  — без ключа (api.anilibria.tv/v3)
  kodik      — нужен KODIK_TOKEN (в .env или переменной окружения)
  kinopoisk  — нужен KINOPOISK_TOKEN (Unofficial API)

Запуск:  python tools/probe_sources.py
Результат: probe_report.json (+ probe_report.md) — прислать в чат.
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx

TEST_ANIME = [
    # (русское название, ожидаемый shikimori_id, ожидаемый kinopoisk_id если известен)
    ("Атака титанов", 16498, 77044),
    ("Магическая битва", 113415, 1312532),
    ("Ван Пис", 21, 404888),
    ("Тетрадь смерти", 1535, 83374),
    ("Клинок, рассекающий демонов", 38000, 1198462),
    ("Человек-бензопила", 44511, 1377809),
    ("Стальной алхимик: Братство", 5114, 508161),
    ("Твоё имя", 19103, 853532),
]
TEST_FILMS = [
    ("Интерстеллар", 258687),
    ("Дюна: Часть вторая", 4540126),
    ("Аркейн", 4445150),
]

UA = {"User-Agent": "Kuvion/0.1 (probe; github.com/Kuvion/kuvion.github.io)"}


async def probe_shikimori(client: httpx.AsyncClient, report: dict) -> None:
    out = []
    for name, shiki_id, _kp in TEST_ANIME:
        try:
            r = await client.get("https://shikimori.one/api/animes",
                                 params={"search": name, "limit": 3}, headers=UA)
            data = r.json()
            out.append({
                "query": name, "found": len(data),
                "first": {k: data[0].get(k) for k in
                          ("id", "name", "russian", "year", "kind", "score", "status")}
                if data else None,
                "id_type": "int (shikimori_id)",
            })
        except Exception as e:  # noqa: BLE001
            out.append({"query": name, "error": str(e)[:200]})
    report["shikimori"] = {
        "auth": "нет (User-Agent)", "search": "GET /api/animes?search=",
        "fields": "id, name, russian, year, kind, score, status, ...",
        "results": out,
    }


async def probe_kodik(client: httpx.AsyncClient, report: dict) -> None:
    token = os.environ.get("KODIK_TOKEN", "")
    if not token:
        # попробуем .env
        env = Path(".env")
        if env.exists():
            for line in env.read_text().splitlines():
                if line.startswith("KODIK_TOKEN="):
                    token = line.split("=", 1)[1].strip()
    if not token:
        report["kodik"] = {"skipped": "KODIK_TOKEN не задан"}
        return
    out = []
    for name, shiki_id, kp_id in TEST_ANIME[:5]:
        try:
            r = await client.get("https://kodikapi.com/search", params={
                "token": token, "shikimori_id": shiki_id, "limit": 3,
                "with_episodes": "true", "with_material_data": "true",
            }, headers=UA)
            data = r.json()
            results = data.get("results", [])
            out.append({
                "query": f"shikimori_id={shiki_id}", "found": data.get("total", 0),
                "first": {
                    "title": results[0].get("title"),
                    "shikimori_id": results[0].get("shikimori_id"),
                    "kinopoisk_id": results[0].get("kinopoisk_id"),
                    "imdb_id": results[0].get("imdb_id"),
                    "link": results[0].get("link"),
                    "translations": (results[0].get("translations") or [{}])[0]
                    if results[0].get("translations") else None,
                } if results else None,
            })
        except Exception as e:  # noqa: BLE001
            out.append({"query": name, "error": str(e)[:200]})
    # контрольная склейка: тот же тайтл по kinopoisk_id
    try:
        r = await client.get("https://kodikapi.com/search", params={
            "token": token, "kinopoisk_id": TEST_ANIME[0][2], "limit": 3,
        }, headers=UA)
        kp_data = r.json()
        out.append({"query": f"kinopoisk_id={TEST_ANIME[0][2]} (склейка)",
                    "found": kp_data.get("total", 0)})
    except Exception as e:  # noqa: BLE001
        out.append({"query": "kinopoisk cross-check", "error": str(e)[:200]})
    report["kodik"] = {
        "auth": "KODIK_TOKEN", "search": "GET /search?shikimori_id=|kinopoisk_id=",
        "results": out,
    }


async def probe_anilibria(client: httpx.AsyncClient, report: dict) -> None:
    out = []
    for name, shiki_id, _kp in TEST_ANIME[:5]:
        try:
            r = await client.get("https://api.anilibria.tv/v3/title/search", params={
                "query": name, "limit": 3,
                "filter": "id,code,names,franchises,season,player,blocked_info",
            }, headers=UA)
            data = r.json().get("list", [])
            first = data[0] if data else None
            out.append({
                "query": name, "found": len(data),
                "first": {
                    "id": first.get("id"), "code": first.get("code"),
                    "names": first.get("names"),
                    "franchises": first.get("franchises"),
                    "player_keys": list((first.get("player") or {}).get("playlist", {}).keys())[:6]
                    if (first.get("player") or {}).get("playlist") else None,
                    "has_hls": bool((first.get("player") or {}).get("hls")),
                } if first else None,
            })
        except Exception as e:  # noqa: BLE001
            out.append({"query": name, "error": str(e)[:200]})
    report["anilibria"] = {
        "auth": "нет", "search": "GET /v3/title/search?query=",
        "note": "смотрим: по чему склеивать (code/-names/franchises), есть ли hls",
        "results": out,
    }


async def probe_kinopoisk(client: httpx.AsyncClient, report: dict) -> None:
    token = os.environ.get("KINOPOISK_TOKEN", "")
    env = Path(".env")
    if not token and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("KINOPOISK_TOKEN="):
                token = line.split("=", 1)[1].strip()
    if not token:
        report["kinopoisk"] = {"skipped": "KINOPOISK_TOKEN не задан"}
        return
    headers = {**UA, "X-API-KEY": token}
    out = []
    for name, _s, kp_id in TEST_ANIME[:3] + [(n, None, k) for n, k in TEST_FILMS[:2]]:
        try:
            r = await client.get(f"https://kinopoiskapiunofficial.tech/api/v2.2/films/{kp_id}",
                                 headers=headers)
            if r.status_code == 200:
                d = r.json()
                out.append({
                    "query": f"kp_id={kp_id}", "ok": True,
                    "fields": {k: d.get(k) for k in
                               ("kinopoiskId", "imdbId", "nameRu", "nameEn", "nameOriginal",
                                "year", "type", "ratingKinopoisk", "posterUrl", "genres")},
                })
            else:
                out.append({"query": f"kp_id={kp_id}", "status": r.status_code})
        except Exception as e:  # noqa: BLE001
            out.append({"query": name, "error": str(e)[:200]})
    report["kinopoisk"] = {"auth": "KINOPOISK_TOKEN (X-API-KEY)", "results": out}


async def main() -> None:
    report = {"generated_at": datetime.now().isoformat(), "sources": {}}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        await probe_shikimori(client, report["sources"])
        await probe_kodik(client, report["sources"])
        await probe_anilibria(client, report["sources"])
        await probe_kinopoisk(client, report["sources"])

    Path("probe_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    md = ["# Probe источников", f"_сгенерировано {report['generated_at']}_", ""]
    for src, data in report["sources"].items():
        md += [f"## {src}", "```json", json.dumps(data, ensure_ascii=False, indent=1)[:4000], "```", ""]
    Path("probe_report.md").write_text("\n".join(md), encoding="utf-8")
    print("Готово: probe_report.json / probe_report.md — пришли файлы в чат")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
