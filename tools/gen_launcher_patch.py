#!/usr/bin/env python3
"""Генератор патчера launcher.pyw: строит tools/patch_launcher_v4.py из git diff.

Каждое изменение превращается в пару (старый_фрагмент, новый_фрагмент)
с 2 строками контекста. Патчер применяется последовательными replace()
и проверяется: HEAD + патчер == текущий рабочий файл (байт-в-байт).
"""
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "launcher.pyw"
OUT = ROOT / "tools" / "patch_launcher_v4.py"

CONTEXT = 2  # строк контекста вокруг каждого изменения


def gen_pairs() -> list[tuple[str, str]]:
    old = subprocess.run(
        ["git", "show", "HEAD:launcher.pyw"],
        capture_output=True, check=True, cwd=ROOT,
    ).stdout.decode("utf-8")
    new = TARGET.read_text(encoding="utf-8")

    a = old.splitlines(keepends=True)
    b = new.splitlines(keepends=True)
    sm = SequenceMatcher(None, a, b, autojunk=False)

    # регионы изменений, расширенные на CONTEXT строк; близкие — склеиваем
    regions = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        regions.append((i1, i2, j1, j2))
    if not regions:
        return []

    merged = [regions[0]]
    for r in regions[1:]:
        pi1, pi2, pj1, pj2 = merged[-1]
        if r[0] <= pi2 + CONTEXT:  # перекрываются с учётом контекста — склеиваем
            merged[-1] = (pi1, max(pi2, r[1]), pj1, max(pj2, r[3]))
        else:
            merged.append(r)

    pairs = []
    for i1, i2, j1, j2 in merged:
        s = max(0, i1 - CONTEXT)
        e = min(len(a), i2 + CONTEXT)
        ns = max(0, j1 - CONTEXT)
        ne = min(len(b), j2 + CONTEXT)
        old_frag = "".join(a[s:e])
        new_frag = "".join(b[ns:ne])
        if old_frag != new_frag:
            pairs.append((old_frag, new_frag))
    return pairs


def make_patcher(pairs: list[tuple[str, str]]) -> str:
    header = '''#!/usr/bin/env python3
"""Патч launcher.pyw (v4): таймауты, логирование подготовки, поимка падений.

Чинит «Подготовка (.venv / база) ещё идёт», которая висела навсегда:
- pg_ctl start запускался без таймаута и мог зависнуть навсегда;
- падения фонового потока подготовки были невидимы (.pyw без консоли);
- pip/venv тоже без таймаутов.

Теперь: таймауты (pg_ctl 90 сек, pip 15 мин, venv 10 мин), каждый шаг
подготовки пишется в лог, падения потока — в manager_crash.log и
launcher-stderr.log (stderr лаунчера дублируется в файл).

Запуск (после git pull, из корня репозитория):
    python tools/patch_launcher_v4.py

Идемпотентно: уже применённые фрагменты пропускаются.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "launcher.pyw"

PAIRS = [
'''
    body = ""
    for old, new in pairs:
        body += "    (\n"
        body += "        " + repr(old) + ",\n"
        body += "        " + repr(new) + ",\n"
        body += "    ),\n"
    footer = '''
]

def main() -> int:
    if not LAUNCHER.exists():
        print("[patch] не найден launcher.pyw в", ROOT)
        return 1
    src = LAUNCHER.read_text(encoding="utf-8")
    applied = skipped = 0
    for i, (old, new) in enumerate(PAIRS, 1):
        if old in src:
            if src.count(old) != 1:
                print(f"[patch] фрагмент {i}: найден {src.count(old)} раз — пропускаю")
                return 1
            src = src.replace(old, new)
            applied += 1
        elif new in src:
            skipped += 1  # уже применён
        else:
            print(f"[patch] фрагмент {i} не найден — launcher.pyw отличается от ожидаемого")
            print("[patch] возьми launcher.pyw из ветки fix/search-launcher-keys (git pull)")
            return 1
    LAUNCHER.write_text(src, encoding="utf-8", newline="\\n")
    print(f"[patch] готово: применено {applied}, уже было {skipped}")
    import py_compile
    py_compile.compile(str(LAUNCHER), doraise=True)
    print("[patch] синтаксис launcher.pyw проверен")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    return header + body + footer


def verify(pairs: list[tuple[str, str]]) -> None:
    """HEAD + пары == рабочий файл? (моделируем работу патчера)"""
    old = subprocess.run(
        ["git", "show", "HEAD:launcher.pyw"],
        capture_output=True, check=True, cwd=ROOT,
    ).stdout.decode("utf-8")
    src = old
    for old_frag, new_frag in pairs:
        assert src.count(old_frag) == 1, f"фрагмент не уникален: {old_frag[:60]!r}"
        src = src.replace(old_frag, new_frag)
    current = TARGET.read_text(encoding="utf-8")
    if src != current:
        # найти первое расхождение
        for i, (x, y) in enumerate(zip(src, current)):
            if x != y:
                print("РАСХОЖДЕНИЕ на позиции", i)
                print("patched:", repr(src[max(0, i-80):i+80]))
                print("current:", repr(current[max(0, i-80):i+80]))
                break
        print(f"длины: patched={len(src)} current={len(current)}")
        sys.exit(1)
    print(f"ПРОВЕРКА OK: {len(pairs)} фрагментов, байт-в-байт")


if __name__ == "__main__":
    pairs = gen_pairs()
    total = sum(len(o) + len(n) for o, n in pairs)
    print(f"фрагментов: {len(pairs)}, суммарный размер: {total} байт")
    verify(pairs)
    patcher = make_patcher(pairs)
    OUT.write_text(patcher, encoding="utf-8", newline="\n")
    print(f"записан {OUT} ({len(patcher)} байт)")
