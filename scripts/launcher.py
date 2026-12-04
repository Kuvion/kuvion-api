#!/usr/bin/env python3
"""Kuvion launcher (консольный): бэкенд + Cloudflare Tunnel + публикация api-url.json.

Самонастраивающееся окружение:
  0. Если запущен НЕ из .venv — создаёт .venv, ставит зависимости
     (pip install -r requirements.txt) и перезапускает себя из него.
     База: если PostgreSQL из DATABASE_URL не отвечает, поднимает
     портативный кластер local\\pgsql16 (pg_ctl), а на выходе гасит его.

Что делает:
  1. Поднимает quick-tunnel Cloudflare (cloudflared tunnel --url ...) и получает
     случайный публичный URL https://xxx.trycloudflare.com
  2. Запускает uvicorn с PUBLIC_API_URL=<адрес туннеля> (нужен для OAuth redirect)
  3. Публикует адрес в файл api-url.json репозитория фронта (GitHub API)
     — фронт читает его при старте и знает, куда слать запросы.
  4. Следит за туннелем: упал — перезапускает и обновляет api-url.json.

Формат api-url.json: {"apiUrl": "https://...", "updatedAt": "ISO", "version": 1}

Запуск:  python scripts/launcher.py          (.env не обязателен — создастся из примера)
"""
import asyncio
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

# True, если портативный PostgreSQL подняли мы (тогда погасим на выходе)
DB_STARTED_BY_US = False


def log(msg: str) -> None:
    print(f"[launcher {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _tcp_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _venv_python() -> Path:
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return ROOT / ".venv" / sub


def bootstrap_venv() -> None:
    """Гарантирует, что скрипт работает из .venv с зависимостями проекта.

    Если .venv нет — создаёт текущим Python; если зависимостей нет — ставит
    из requirements.txt; если запущены не из .venv — перезапускает себя.
    Без этого uvicorn стартует системным Python без pydantic_settings и падает.
    """
    venv_py = _venv_python()
    in_venv = (
        venv_py.exists()
        and Path(sys.executable).resolve() == venv_py.resolve()
    )

    if not venv_py.exists():
        log(".venv не найден — создаю (один раз)...")
        subprocess.run(
            [sys.executable, "-m", "venv", str(ROOT / ".venv")], check=True
        )

    try:
        r = subprocess.run(
            [str(venv_py), "-c",
             "import pydantic_settings, uvicorn, fastapi, httpx, sqlalchemy"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deps_ok = r.returncode == 0
    except OSError:
        deps_ok = False

    if not deps_ok:
        log("Ставлю зависимости в .venv (до 3 минут, один раз)...")
        # без -q: прогресс установки виден в консоли (при ошибке pip
        # печатает причины — их видно сразу, а не «упало и почему — неизвестно»)
        r = subprocess.run(
            [str(venv_py), "-m", "pip", "install", "-r",
             str(ROOT / "requirements.txt")],
        )
        if r.returncode != 0:
            sys.exit(f"ОШИБКА: pip install завершился с кодом {r.returncode} — "
                     "см. сообщения выше (частые причины: нет интернета, "
                     "путь с не-ASCII символами, старый pip — попробуй "
                     f'"{venv_py} -m pip install -U pip" и повтори запуск')

    if not in_venv:
        log(f"Перезапускаюсь из .venv: {venv_py}")
        os.execv(str(venv_py),
                 [str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])


def ensure_env_file() -> None:
    """.env нет — создаём из .env.example (первый запуск в новой папке)."""
    env, example = ROOT / ".env", ROOT / ".env.example"
    if env.exists() or not example.exists():
        return
    shutil.copyfile(example, env)
    log("ВНИМАНИЕ: .env создан из .env.example — проверь DATABASE_URL, "
        "SECRET_KEY и PORT, если что-то не заведётся")


def ensure_database() -> bool:
    """True — база из DATABASE_URL доступна.

    Если локальный PostgreSQL не отвечает, поднимаем портативный кластер
    local\\pgsql16 (как start-kuvion.cmd / launcher.pyw).
    """
    global DB_STARTED_BY_US
    url = get_settings().database_url
    if url.startswith("sqlite"):
        return True
    m = re.match(r"^[a-zA-Z+]+://[^/@]+@([^/:]+):(\d+)", url)
    if not m:
        return True  # не разобрать — пусть бэкенд сам разбирается
    host, port = m.group(1), int(m.group(2))
    if _tcp_open(host, port):
        return True

    exe = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
    pg_ctl = ROOT / "local" / "pgsql16" / "pgsql" / "bin" / exe
    pgdata = ROOT / "local" / "pgdata"

    if not (pg_ctl.exists() and pgdata.exists()):
        log(f"ОШИБКА: БД {host}:{port} не отвечает, а портативный "
            "PostgreSQL (local\\pgsql16) не найден.")
        log("         Подними базу (README: Вариант A/B/C) или проверь "
            "DATABASE_URL в .env")
        return False

    log(f"БД {host}:{port} не отвечает — поднимаю портативный PostgreSQL...")
    subprocess.run(
        [str(pg_ctl), "-D", str(pgdata), "-l", str(pgdata / "server.log"),
         "-t", "30", "-w", "start"],
        check=False,
    )
    if not _tcp_open(host, port):
        log(f"ОШИБКА: PostgreSQL не поднялся — см. {pgdata / 'server.log'}")
        return False
    DB_STARTED_BY_US = True
    log("PostgreSQL запущен (данные: local\\pgdata)")
    return True


def stop_database() -> None:
    """Гасим портативный PostgreSQL, только если поднимали его сами."""
    global DB_STARTED_BY_US
    if not DB_STARTED_BY_US:
        return
    exe = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
    pg_ctl = ROOT / "local" / "pgsql16" / "pgsql" / "bin" / exe
    pgdata = ROOT / "local" / "pgdata"
    subprocess.run(
        [str(pg_ctl), "-D", str(pgdata), "-m", "fast", "stop"], check=False
    )
    log("PostgreSQL остановлен (данные в local\\pgdata целы)")
    DB_STARTED_BY_US = False


# --- важно: вызывается ДО импорта httpx/app — им нужны зависимости из .venv ---
bootstrap_venv()

import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402


def find_cloudflared() -> str:
    cfg = get_settings()
    if cfg.cloudflared_path and Path(cfg.cloudflared_path).exists():
        return cfg.cloudflared_path
    found = shutil.which("cloudflared")
    if not found:
        print(
            "cloudflared не найден. Установка:\n"
            "  Windows: скачать https://github.com/cloudflare/cloudflared/releases\n"
            "  Linux:   curl -L https://github.com/cloudflare/cloudflared/releases/latest/"
            "download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared && chmod +x ...\n"
            "  macOS:   brew install cloudflared",
            file=sys.stderr,
        )
        sys.exit(1)
    return found


async def start_tunnel(cloudflared: str, port: int) -> tuple[subprocess.Popen, str]:
    """Запускает quick-tunnel, ждёт URL в выводе (обычно 3-6 секунд)."""
    proc = subprocess.Popen(
        [cloudflared, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    deadline = time.time() + 60
    url = None
    while time.time() < deadline:
        line = proc.stdout.readline() if proc.stdout else ""
        if line:
            m = TUNNEL_RE.search(line)
            if m:
                url = m.group(0)
                break
        if proc.poll() is not None:
            raise RuntimeError("cloudflared завершился раньше времени")
        await asyncio.sleep(0.2)
    if not url:
        proc.kill()
        raise RuntimeError("Не дождались адреса туннеля (60 сек)")
    log(f"туннель поднят: {url}")
    return proc, url


async def publish_api_url(url: str) -> None:
    """Обновляет api-url.json в репозитории фронта (общий модуль scripts/publish_url)."""
    cfg = get_settings()
    if not cfg.github_token:
        log("GITHUB_TOKEN не задан — api-url.json не публикуется (продолжаем без публикации)")
        return
    from scripts.publish_url import publish_api_url as do_publish

    ok, message = await asyncio.to_thread(
        do_publish, url, cfg.frontend_repo, cfg.github_token, cfg.frontend_branch)
    if ok:
        log(f"api-url.json опубликован: {url}")
    else:
        log(f"ошибка публикации api-url.json: {message}")


async def wait_health(port: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    async with httpx.AsyncClient(timeout=3) as client:
        while time.time() < deadline:
            try:
                r = await client.get(f"http://127.0.0.1:{port}/api/v1/health")
                if r.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    return False


async def main() -> None:
    ensure_env_file()
    cfg = get_settings()
    port = cfg.port

    if not ensure_database():
        sys.exit(1)

    cloudflared = find_cloudflared()

    # 1) туннель (бэкенда ещё нет — cloudflared будет отдавать 502, это нормально)
    tunnel_proc, public_url = await start_tunnel(cloudflared, port)

    # 2) бэкенд с PUBLIC_API_URL (OAuth redirect_uri)
    env = {**os.environ, "PUBLIC_API_URL": public_url}
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env,
    )
    log(f"бэкенд запускается на 127.0.0.1:{port} ...")
    if not await wait_health(port):
        log("ВНИМАНИЕ: бэкенд не ответил /api/v1/health за 60 сек — проверь логи")
    log("бэкенд готов")

    # 3) публикация адреса для фронта
    await publish_api_url(public_url)
    print("\n" + "=" * 62)
    print(f"  Kuvion API:  {public_url}")
    print(f"  Документация: {public_url}/api/docs")
    print("=" * 62 + "\n")

    # 4) следим за процессами; туннель упал — перезапуск
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        while not stopping:
            await asyncio.sleep(2)
            if tunnel_proc.poll() is not None:
                log("туннель упал — перезапускаю")
                tunnel_proc, public_url = await start_tunnel(cloudflared, port)
                await publish_api_url(public_url)
            if backend.poll() is not None:
                log("бэкенд упал — завершаю работу")
                break
    finally:
        log("остановка...")
        for p in (backend, tunnel_proc):
            if p.poll() is None:
                p.terminate()
        await asyncio.sleep(1)
        for p in (backend, tunnel_proc):
            if p.poll() is None:
                p.kill()
        stop_database()
        log("остановлено")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
