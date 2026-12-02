#!/usr/bin/env python3
"""Kuvion launcher: бэкенд + Cloudflare Tunnel + публикация api-url.json.

Что делает:
  1. Поднимает quick-tunnel Cloudflare (cloudflared tunnel --url ...) и получает
     случайный публичный URL https://xxx.trycloudflare.com
  2. Запускает uvicorn с PUBLIC_API_URL=<адрес туннеля> (нужен для OAuth redirect)
  3. Публикует адрес в файл api-url.json репозитория фронта (GitHub API)
     — фронт читает его при старте и знает, куда слать запросы.
  4. Следит за туннелем: упал — перезапускает и обновляет api-url.json.

Формат api-url.json: {"apiUrl": "https://...", "updatedAt": "ISO", "version": 1}

Запуск:  python scripts/launcher.py          (нужен .env, см. .env.example)
"""
import asyncio
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402

TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def log(msg: str) -> None:
    print(f"[launcher {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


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
    """Обновляет api-url.json в репозитории фронта через GitHub Contents API."""
    cfg = get_settings()
    if not cfg.github_token:
        log("GITHUB_TOKEN не задан — api-url.json не публикуется (продолжаем без публикации)")
        return
    api = "https://api.github.com"
    headers = {
        "Authorization": f"Bearer {cfg.github_token}",
        "Accept": "application/vnd.github+json",
    }
    path_url = f"{api}/repos/{cfg.frontend_repo}/contents/api-url.json?ref={cfg.frontend_branch}"
    payload = {
        "apiUrl": url,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "version": 1,
    }
    content = base64.b64encode(json.dumps(payload, ensure_ascii=False, indent=2).encode()).decode()
    async with httpx.AsyncClient(timeout=20) as client:
        sha = None
        r = await client.get(path_url, headers=headers)
        if r.status_code == 200:
            sha = r.json().get("sha")
        body = {
            "message": "chore: update api-url.json (backend tunnel)",
            "content": content,
            "branch": cfg.frontend_branch,
        }
        if sha:
            body["sha"] = sha
        r = await client.put(path_url, headers=headers, json=body)
        if r.status_code in (200, 201):
            log(f"api-url.json опубликован: {url}")
        else:
            log(f"ошибка публикации api-url.json: {r.status_code} {r.text[:200]}")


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
    cfg = get_settings()
    port = cfg.port
    cloudflared = find_cloudflared()

    # 1) туннель (бэкенда ещё нет — cloudflared будет отдавать 502, это нормально)
    tunnel_proc, public_url = await start_tunnel(cloudflared, port)

    # 2) бэкенд с PUBLIC_API_URL (OAuth redirect_uri)
    env = {**os.environ, "PUBLIC_API_URL": public_url}
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=Path(__file__).resolve().parent.parent, env=env,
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
        log("остановлено")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
