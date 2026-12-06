#!/usr/bin/env python3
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
    (
        '            [str(VENV_PY), "-c", "import pydantic_settings, uvicorn, fastapi"],\n            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n            creationflags=hidden_creationflags(),\n        )\n',
        '            [str(VENV_PY), "-c", "import pydantic_settings, uvicorn, fastapi"],\n            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n            timeout=30,\n            creationflags=hidden_creationflags(),\n        )\n',
    ),
    (
        '        )\n        return r.returncode == 0\n    except OSError:\n        return False\n\n',
        '        )\n        return r.returncode == 0\n    except (OSError, subprocess.TimeoutExpired):\n        return False\n\n',
    ),
    (
        '    log("SETUP", "Ставлю зависимости в .venv (до 3 минут, один раз)...")\n    cmd = [str(VENV_PY), "-m", "pip", "install", "-q", "-r", str(REQUIREMENTS)]\n    proc = subprocess.Popen(\n        cmd,\n        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n        stdin=subprocess.DEVNULL,\n        text=True, encoding="utf-8", errors="replace",\n        cwd=str(BASE_DIR), creationflags=hidden_creationflags(),\n    )\n    for line in proc.stdout or []:\n        line = line.strip()\n        if line:\n            log("SETUP", line[:200])\n    code = proc.wait()\n    if code != 0:\n        # pypi.org из РФ бывает недоступен — пробуем зеркало Яндекса\n        log("SETUP", "pip упал с кодом " + str(code) + ", пробую зеркало mirror.yandex.ru…")\n        mirror = cmd + ["-i", "https://mirror.yandex.ru/mirrors/pypi/simple",\n                        "--trusted-host", "mirror.yandex.ru"]\n        proc = subprocess.Popen(\n            mirror,\n            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n            stdin=subprocess.DEVNULL,\n',
        '    log("SETUP", "Ставлю зависимости в .venv (до 3 минут, один раз)...")\n    cmd = [str(VENV_PY), "-m", "pip", "install", "-q", "-r", str(REQUIREMENTS)]\n\n    def _run_pip(pip_cmd: list) -> int:\n        """pip с таймаутом: вечное ожидание исключено."""\n        proc = subprocess.Popen(\n            pip_cmd,\n            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n            stdin=subprocess.DEVNULL,\n',
    ),
    (
        '            if line:\n                log("SETUP", line[:200])\n        code = proc.wait()\n        if code != 0:\n            log("ERROR", f"pip install завершился с кодом {code}.")\n',
        '            if line:\n                log("SETUP", line[:200])\n        try:\n            return proc.wait(timeout=900)  # 15 минут максимум\n        except subprocess.TimeoutExpired:\n            proc.kill()\n            proc.wait()\n            log("ERROR", "pip завис на 15 минут — остановлен (проблемы с сетью?).")\n            return -1\n\n    code = _run_pip(cmd)\n    if code != 0:\n        # pypi.org из РФ бывает недоступен — пробуем зеркало Яндекса\n        log("SETUP", "pip упал с кодом " + str(code) + ", пробую зеркало mirror.yandex.ru…")\n        mirror = cmd + ["-i", "https://mirror.yandex.ru/mirrors/pypi/simple",\n                        "--trusted-host", "mirror.yandex.ru"]\n        code = _run_pip(mirror)\n        if code != 0:\n            log("ERROR", f"pip install завершился с кодом {code}.")\n',
    ),
    (
        '    if not VENV_PY.exists():\n        log("SETUP", ".venv не найден — создаю (один раз)...")\n        r = subprocess.run(\n            [sys.executable, "-m", "venv", str(BASE_DIR / ".venv")],\n            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n            text=True, encoding="utf-8", errors="replace",\n            cwd=str(BASE_DIR), creationflags=hidden_creationflags(),\n        )\n        if not VENV_PY.exists():\n            tail = (r.stdout or "")[-400:].strip()\n',
        '    if not VENV_PY.exists():\n        log("SETUP", ".venv не найден — создаю (один раз)...")\n        try:\n            r = subprocess.run(\n                [sys.executable, "-m", "venv", str(BASE_DIR / ".venv")],\n                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n                text=True, encoding="utf-8", errors="replace",\n                cwd=str(BASE_DIR), creationflags=hidden_creationflags(),\n                timeout=600,\n            )\n        except subprocess.TimeoutExpired:\n            log("ERROR", "Создание .venv зависло (10 мин) — остановлено.")\n            return False\n        if not VENV_PY.exists():\n            tail = (r.stdout or "")[-400:].strip()\n',
    ),
    (
        '            "или проверь DATABASE_URL в .env.")\n        return False\n    r = subprocess.run(\n        [str(PG_CTL), "-D", str(PG_DATA), "-l", str(PG_SERVER_LOG),\n         "-t", "30", "-w", "start"],\n        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n        text=True, encoding="utf-8", errors="replace",\n        cwd=str(BASE_DIR), creationflags=hidden_creationflags(),\n    )\n    tail = ((r.stdout or "") or "").strip()[-400:]\n    if tail:\n',
        '            "или проверь DATABASE_URL в .env.")\n        return False\n    log("SETUP", f"Запускаю pg_ctl: {PG_CTL.name} -D local\\\\pgdata start (до 90 сек)...")\n    try:\n        r = subprocess.run(\n            [str(PG_CTL), "-D", str(PG_DATA), "-l", str(PG_SERVER_LOG),\n             "-t", "30", "-w", "start"],\n            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,\n            text=True, encoding="utf-8", errors="replace",\n            cwd=str(BASE_DIR), creationflags=hidden_creationflags(),\n            timeout=90,  # без таймаута pg_ctl мог зависнуть навсегда и «подготовка» никогда не заканчивалась\n        )\n    except subprocess.TimeoutExpired:\n        log("ERROR", "pg_ctl завис на 90 сек — убиваю. Смотри local\\\\pgdata\\\\server.log "\n            "(частая причина — кириллица в пути к папке проекта).")\n        return False\n    tail = ((r.stdout or "") or "").strip()[-400:]\n    if tail:\n',
    ),
    (
        '    if tail:\n        log("SETUP", tail)\n    if not tcp_open(host, port):\n        log("ERROR", f"PostgreSQL не поднялся. Лог: {PG_SERVER_LOG}")\n        return False\n',
        '    if tail:\n        log("SETUP", tail)\n    log("SETUP", f"pg_ctl завершился с кодом {r.returncode}.")\n    if not tcp_open(host, port, timeout=3):\n        log("ERROR", f"PostgreSQL не поднялся. Лог: {PG_SERVER_LOG}")\n        return False\n',
    ),
    (
        '\n    def _bootstrap_and_start(self):\n        """Фоновая подготовка .venv и базы, затем запуск сервера."""\n        self._bootstrapping = True\n        ok = False\n',
        '\n    def _bootstrap_and_start(self):\n        """Фоновая подготовка .venv и базы, затем запуск сервера.\n\n        Всё тело обёрнуто: любое исключение в потоке пишется в лог и в\n        manager_crash.log — раньше поток умирал молча (.pyw без консоли,\n        stderr в никуда) и «подготовка» висела навсегда без единой строчки.\n        """\n        import traceback\n\n        self._bootstrapping = True\n        ok = False\n',
    ),
    (
        '        try:\n            try:\n                venv_ok = ensure_venv(self.log)\n            except Exception as e:\n                venv_ok = False\n                self.log("ERROR", f"Подготовка .venv: {e}")\n            try:\n                db_ok = ensure_database(self.log)\n            except Exception as e:\n                db_ok = False\n                self.log("ERROR", f"Подготовка базы данных: {e}")\n            ok = venv_ok and db_ok\n            if not venv_ok:\n',
        '        try:\n            try:\n                self.log("SETUP", "Шаг 1/2: проверяю .venv и зависимости...")\n                venv_ok = ensure_venv(self.log)\n                self.log("SETUP", f".venv: {\'готов\' if venv_ok else \'ОШИБКА\'}.")\n            except Exception as e:\n                venv_ok = False\n                self.log("ERROR", f"Подготовка .venv: {e}\\n{traceback.format_exc()}")\n            try:\n                self.log("SETUP", "Шаг 2/2: проверяю базу данных...")\n                db_ok = ensure_database(self.log)\n                self.log("SETUP", f"База данных: {\'готова\' if db_ok else \'ОШИБКА\'}.")\n            except Exception as e:\n                db_ok = False\n                self.log("ERROR", f"Подготовка базы данных: {e}\\n{traceback.format_exc()}")\n            ok = venv_ok and db_ok\n            if not venv_ok:\n',
    ),
    (
        '                self.log("ERROR", "Без базы данных сервер не запускаем — "\n                         "иначе он падал бы по кругу.")\n        finally:\n            self._bootstrapping = False\n',
        '                self.log("ERROR", "Без базы данных сервер не запускаем — "\n                         "иначе он падал бы по кругу.")\n        except Exception:\n            crash_log(traceback.format_exc())\n            self.log("ERROR", "Подготовка окружения упала с исключением — "\n                     "подробности в manager_crash.log.")\n        finally:\n            self._bootstrapping = False\n',
    ),
    (
        '\ndef main():\n    app = KuvionServerApp()\n    sys.exit(app.qt_app.exec())\n',
        '\ndef main():\n    # .pyw запускается без консоли: stderr (и любые необработанные\n    # исключения в потоках) иначе теряются — пишем их в файл.\n    try:\n        stderr_path = BASE_DIR / "launcher-stderr.log"\n        stderr_path.write_text(\n            f"kuvion launcher stderr, запуск {time.strftime(\'%Y-%m-%d %H:%M:%S\')}\\n",\n            encoding="utf-8",\n        )\n        sys.stderr = stderr_path.open("a", encoding="utf-8", buffering=1)\n\n        import traceback\n\n        def _thread_excepthook(args):\n            text = traceback.format_exception(\n                args.exc_type, args.exc_value, args.exc_traceback\n            )\n            text = "".join(text)\n            sys.stderr.write(text)\n            sys.stderr.flush()\n            crash_log(text)\n\n        threading.excepthook = _thread_excepthook\n    except Exception:\n        pass\n\n    app = KuvionServerApp()\n    sys.exit(app.qt_app.exec())\n',
    ),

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
