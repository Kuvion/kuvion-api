#!/usr/bin/env python3
"""Разбор старой SQLite-БД Kuvion (для ИИ-агента на ПК пользователя).

Старая база весит ~150 МБ и не проходит в чат. Этот скрипт собирает из неё
компактный отчёт, который ИИ-агент пришлёт в диалог:

  1. Список таблиц с количеством строк и схемой колонок
  2. По 5 примеров строк из каждой таблицы (обрезанных до 300 символов)
  3. Анализ ID-полей: паттерны значений (числа / строки / ссылки)
  4. Топ значений по ключевым колонкам (типы тайтлов, источники, статусы)

Запуск (пример):
  python tools/analyze_old_db.py --db "C:/path/to/old_titles.db" --out report
  python tools/analyze_old_db.py --db titles.db --db2 users.db --out report

Результат: report_old_db.json + report_old_db.md (прислать оба файла в чат).
"""
import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

MAX_SAMPLE = 300  # обрезка значений в примерах


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def table_schema(conn: sqlite3.Connection, table: str) -> list[dict]:
    cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [{"name": c[1], "type": c[2], "notnull": bool(c[3]), "pk": bool(c[5])} for c in cols]


def row_count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def samples(conn: sqlite3.Connection, table: str, n: int = 5) -> list[dict]:
    cols = [c["name"] for c in table_schema(conn, table)]
    rows = conn.execute(f'SELECT * FROM "{table}" LIMIT {n}').fetchall()
    out = []
    for r in rows:
        item = {}
        for k, v in zip(cols, r, strict=False):
            s = str(v)
            item[k] = s[:MAX_SAMPLE] + ("…" if len(s) > MAX_SAMPLE else None) if v is not None else None
        out.append(item)
    return out


def id_patterns(values: list) -> dict:
    """Классификация значений: числа, ссылки, строки с двоеточиями и т.п."""
    patterns = Counter()
    for v in values:
        if v is None or v == "":
            continue
        s = str(v).strip()
        if re.fullmatch(r"\d{1,10}", s):
            patterns["numeric_id"] += 1
        elif re.fullmatch(r"tt\d+", s):
            patterns["imdb_id"] += 1
        elif s.startswith(("http://", "https://")):
            patterns["url"] += 1
        elif ":" in s:
            patterns["colon_separated (title:Name:Year:Type?)"] += 1
        elif re.fullmatch(r"[a-z0-9_-]+", s):
            patterns["slug"] += 1
        else:
            patterns["other"] += 1
    return dict(patterns.most_common())


def analyze_db(path: str, max_rows: int = 200000) -> dict:
    print(f"=== {path} ===")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    report: dict = {"file": path, "size_bytes": Path(path).stat().st_size,
                    "analyzed_at": datetime.now().isoformat(), "tables": {}}
    for t in table_names(conn):
        count = row_count(conn, t)
        schema = table_schema(conn, t)
        print(f"  {t}: {count} строк, {len(schema)} колонок")
        entry: dict = {"rows": count, "columns": schema, "samples": samples(conn, t)}
        # ID-анализ: колонки с id/kinopoisk/shiki/source/kodik в имени
        interesting = [c["name"] for c in schema
                       if re.search(r"(id|kinopoisk|shik|kodik|source|external|slug|player)", c["name"], re.I)
                       and not c["pk"]]
        id_stats = {}
        for col in interesting[:12]:
            try:
                vals = [r[0] for r in conn.execute(
                    f'SELECT "{col}" FROM "{t}" ORDER BY RANDOM() LIMIT 500'
                ).fetchall()]
                pats = id_patterns(vals)
                if pats:
                    id_stats[col] = pats
                    # примеры уникальных значений
                    uniq = list({str(v) for v in vals if v is not None})[:8]
                    id_stats[col]["_examples"] = uniq
            except sqlite3.Error:
                pass
        if id_stats:
            entry["id_patterns"] = id_stats
        # топ значений низкокардинальных колонок (типы, статусы, источники)
        tops = {}
        for c in schema:
            name = c["name"]
            if re.search(r"(type|kind|status|source|state|genre|country)", name, re.I):
                try:
                    vals = [r[0] for r in conn.execute(
                        f'SELECT "{name}" FROM "{t}" LIMIT {max_rows}'
                    ).fetchall()]
                    cnt = Counter(str(v) for v in vals if v is not None)
                    if 0 < len(cnt) <= 60:
                        tops[name] = dict(cnt.most_common(30))
                except sqlite3.Error:
                    pass
        if tops:
            entry["top_values"] = tops
        report["tables"][t] = entry
        # отдельные «тяжёлые» текстовые колонки не таскаем: только samples
    conn.close()
    return report


def to_markdown(report: dict) -> str:
    lines = [f"# Отчёт по старой БД: {report['file']}",
             f"Размер: {report['size_bytes'] / 1e6:.1f} МБ, анализ: {report['analyzed_at']}", ""]
    for t, e in report["tables"].items():
        lines += [f"## {t} — {e['rows']} строк", ""]
        lines.append("Колонки: " + ", ".join(
            f"`{c['name']}` {c['type'] or '?'}{' PK' if c['pk'] else ''}" for c in e["columns"]
        ))
        if e.get("id_patterns"):
            lines += ["", "ID-паттерны:"]
            for col, pats in e["id_patterns"].items():
                ex = ", ".join(pats.get("_examples", [])[:5])
                lines.append(f"- `{col}`: { {k: v for k, v in pats.items() if k != '_examples'} } — примеры: {ex}")
        if e.get("top_values"):
            lines += ["", "Топ значений:"]
            for col, vals in e["top_values"].items():
                top = ", ".join(f"{k} ({v})" for k, v in list(vals.items())[:10])
                lines.append(f"- `{col}`: {top}")
        lines += ["", "Примеры строк:", "```json"]
        lines += [json.dumps(s, ensure_ascii=False, indent=1) for s in e["samples"][:3]]
        lines += ["```", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, help="путь к старой БД тайтлов (SQLite)")
    ap.add_argument("--db2", default=None, help="путь ко второй БД (пользователи), если есть")
    ap.add_argument("--out", default="report_old_db", help="базовое имя файлов отчёта")
    args = ap.parse_args()

    reports = {"titles_db": analyze_db(args.db)}
    if args.db2:
        reports["users_db"] = analyze_db(args.db2)

    Path(f"{args.out}.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    md = "\n\n".join(to_markdown(r) for r in reports.values())
    Path(f"{args.out}.md").write_text(md, encoding="utf-8")
    print(f"\nГотово: {args.out}.json + {args.out}.md — пришли оба файла в чат")


if __name__ == "__main__":
    sys.exit(main())
