# launcher.pyw
# Kuvion Server Manager (GUI)
#
# Управляет:
#   - портативным PostgreSQL (local\pgsql16): старт/стоп сам, без консоли;
#   - окружением .venv: создаёт и ставит зависимости при необходимости;
#   - бэкендом kuvion-api (uvicorn app.main:app — всегда из .venv);
#   - cloudflared (Quick Tunnel или именованный туннель)
#   - публикацией адреса в api-url.json репозитория фронта (GitHub Pages)
#   - живыми логами, системным треем, автозапуском с Windows
#
# Что умеет:
#   - при первом запуске САМ прописывает себя в автозагрузку Windows
#     (HKCU\Run, права администратора не нужны);
#   - после перезагрузки стартует скрыто в трей и сам поднимает
#     сервер и туннель;
#   - настройки — в manager_settings.json рядом со скриптом (в git не попадает);
#   - именованный Cloudflare Tunnel — постоянная ссылка;
#   - защита от двойного запуска; иконка в треи меняет цвет;
#   - карточка статуса БД (пингует PostgreSQL из DATABASE_URL);
#   - как только Quick Tunnel выдал ссылку — сам публикует её в
#     api-url.json репозитория kuvion.github.io (сайт подхватывает адрес).
#
# Запуск: двойной клик по launcher.pyw (Python с PySide6, см. requirements.txt)

import os
import re
import sys
import json
import time
import socket
import signal
import shutil
import threading
import subprocess
import webbrowser
from collections import deque
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None  # не Windows

try:
    from PySide6.QtCore import Qt, QTimer, Signal, QObject
    from PySide6.QtGui import QAction, QIcon, QPixmap, QPainter, QColor, QFont
    from PySide6.QtWidgets import (
        QApplication, QWidget, QMainWindow, QLabel, QPushButton, QLineEdit,
        QVBoxLayout, QHBoxLayout, QFormLayout, QFrame, QTextEdit, QMessageBox,
        QSystemTrayIcon, QMenu, QCheckBox, QComboBox, QGroupBox, QScrollArea
    )
except ImportError:
    # PySide6 нет в текущем Python. PySide6 входит в requirements.txt,
    # поэтому пробуем перезапустить себя из .venv (его создаёт
    # start-kuvion.cmd или сам лаунчер при подготовке окружения).
    _base = Path(__file__).resolve().parent
    _venv_pyw = _base / ".venv" / "Scripts" / "pythonw.exe"
    _venv_py = _base / ".venv" / "Scripts" / "python.exe"
    if "--from-venv" not in sys.argv and (
            _venv_pyw.exists() or _venv_py.exists()):
        _exe = str(_venv_pyw if _venv_pyw.exists() else _venv_py)
        subprocess.Popen(
            [_exe, str(Path(__file__).resolve()), "--from-venv"] + sys.argv[1:],
            creationflags=0x08000000 if sys.platform.startswith("win") else 0,
        )
        raise SystemExit(0)

    _msg = (
        "Нет PySide6 — окно лаунчера не откроется.\n\n"
        "Запусти один раз start-kuvion.cmd (он создаст .venv со всеми "
        "зависимостями) или выполни:\n"
        "    python -m pip install PySide6"
    )
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, _msg, "Kuvion Server Manager", 0x10)
    except Exception:
        print(_msg)
    raise SystemExit(1)

try:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    HAVE_QTNETWORK = True
except ImportError:
    HAVE_QTNETWORK = False

# ============================================================
# НАСТРОЙКИ ПО УМОЛЧАНИЮ
# ============================================================

APP_NAME = "Kuvion Server Manager"
SITE_URL = "https://kuvion.github.io"

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000          # переопределяется из .env (PORT)

CLOUDFLARED_LOCAL = "cloudflared.exe"

MAX_LOG_LINES = 3000

AUTOSTART_SERVER = True
AUTOSTART_CLOUDFLARE = True

RECOVER_DELAY = 5
# Защита от цикла падений: если сервер умирает CRASH_LOOP_MAX раз
# за CRASH_LOOP_WINDOW секунд — автоперезапуск останавливается
# (каждые 5 секунд поднимать заведомо падающий сервер бессмысленно,
# это скрывало причину: нет зависимостей, занят порт, недоступна БД)
CRASH_LOOP_MAX = 3
CRASH_LOOP_WINDOW = 90
DB_CHECK_INTERVAL_MS = 15000

AUTOSTART_REG_NAME = "KuvionServerManager"
INSTANCE_KEY = "KuvionServerManagerSingleInstance"

# ============================================================
# ПУТИ
# ============================================================

def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE_DIR = base_dir()
APP_MAIN_PATH = BASE_DIR / "app" / "main.py"
ENV_PATH = BASE_DIR / ".env"
LOCAL_CLOUDFLARED = BASE_DIR / CLOUDFLARED_LOCAL
ICON_PATH = BASE_DIR / "favicon.ico"
SVG_ICON_PATH = BASE_DIR / "favicon.svg"

SETTINGS_PATH = BASE_DIR / "manager_settings.json"

# --- Портативный PostgreSQL (local\pgsql16) и .venv — см. LOCAL_RUN.md ---
PG_BIN_DIR = BASE_DIR / "local" / "pgsql16" / "pgsql" / "bin"
PG_CTL = PG_BIN_DIR / "pg_ctl.exe"
PG_DATA = BASE_DIR / "local" / "pgdata"
PG_SERVER_LOG = PG_DATA / "server.log"

VENV_PY = BASE_DIR / ".venv" / "Scripts" / "python.exe"
REQUIREMENTS = BASE_DIR / "requirements.txt"


# ============================================================
# .ENV (минимальный парсер — без внешних зависимостей)
# ============================================================

def read_env_values(path: Path | None = None) -> dict:
    path = path or ENV_PATH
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


ENV = read_env_values()
try:
    SERVER_PORT = int(ENV.get("PORT") or SERVER_PORT)
except ValueError:
    pass
SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"


def db_target():
    """(host, port) из DATABASE_URL. None — SQLite/не разобрать."""
    url = ENV.get("DATABASE_URL", "")
    if not url or url.startswith("sqlite"):
        return None
    m = re.match(r"^[a-zA-Z+]+://[^/@]+@([^/:]+):(\d+)", url)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def check_db() -> tuple[str, str]:
    """(текст, состояние) для карточки БД."""
    target = db_target()
    if target is None:
        url = ENV.get("DATABASE_URL", "")
        if url.startswith("sqlite"):
            return ("SQLite (локальный файл)", "running")
        return ("БД не настроена (.env)", "stopped")
    host, port = target
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return (f"PostgreSQL {host}:{port}", "running")
    except OSError:
        return (f"PostgreSQL {host}:{port} недоступен", "error")


# ============================================================
# .VENV + ПОРТАТИВНЫЙ POSTGRESQL: подготовка к запуску сервера
# ============================================================

def tcp_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def port_busy(host: str, port: int) -> bool:
    """Занят ли порт, на котором uvicorn будет слушать."""
    s = socket.socket()
    try:
        s.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def server_python() -> Path:
    """Интерпретатор для бэкенда: всегда .venv, если он есть.

    GUI может быть запущен любым Python (например, системным, где нет
    зависимостей проекта) — бэкенду это мешать не должно.
    """
    if VENV_PY.exists():
        return VENV_PY
    return Path(sys.executable)


# --- Маркер «.venv проверен и готов» --------------------------------
# Полная проверка .venv — subprocess-импорт pydantic/sqlalchemy/… —
# на Windows с антивирусом занимает 10–60 секунд и выполнялась при
# КАЖДОМ запуске лаунчера, причём в потоке окна («старт стал слишком
# долгим»). Теперь после успешной проверки пишем маркер с отпечатком
# requirements.txt (mtime+size); пока зависимости не менялись,
# .venv считается готовым мгновенно, без subprocess.

def _venv_stamp_path() -> Path:
    return BASE_DIR / ".venv" / ".kuvion_ready"


def _venv_stamp_value() -> str:
    try:
        st = REQUIREMENTS.stat()
        return f"{int(st.st_mtime_ns)}:{st.st_size}"
    except OSError:
        return ""


def _venv_stamp_ok() -> bool:
    value = _venv_stamp_value()
    if not value:
        return False
    try:
        return _venv_stamp_path().read_text(
            encoding="utf-8").strip() == value
    except OSError:
        return False


def _venv_stamp_write() -> None:
    try:
        value = _venv_stamp_value()
        if value:
            _venv_stamp_path().write_text(value, encoding="utf-8")
    except OSError:
        pass


def venv_ready(log=None) -> bool:
    """Быстрая проверка: .venv есть и ВСЕ зависимости бэкенда на месте.

    Проверяем полный набор из requirements.txt (без PySide6 — он для
    GUI, и без тестовых пакетов). Раньше проверялись только три модуля:
    .venv без sqlalchemy считался «готовым», uvicorn мгновенно падал с
    ModuleNotFoundError, защита от цикла падений глушила автоперезапуск
    — выглядело как «сервер не запускается без start-kuvion.cmd».
    Теперь несоответствие видно в логе и чинится pip install'ом здесь же.

    ВАЖНО: pip-пакет PyJWT ставится как модуль jwt — импортируем jwt
    (раньше проверяли «import pyjwt», которого не существует, и .venv
    вечно считался «неполным»: ложная установка зависимостей при каждом
    запуске).

    Маркер .venv/.kuvion_ready: пока requirements.txt не менялся с
    последней успешной проверки, повторный subprocess не запускаем —
    старт лаунчера мгновенный.
    """
    if not VENV_PY.exists():
        return False
    if _venv_stamp_ok():
        return True
    try:
        r = subprocess.run(
            [str(VENV_PY), "-c",
             "import pydantic_settings, uvicorn, fastapi, sqlalchemy,"
             " asyncpg, httpx, jwt, bcrypt"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=hidden_creationflags(),
            timeout=60,
        )
        if r.returncode == 0:
            _venv_stamp_write()
            return True
        if log:
            tail = (r.stdout or b"").decode("utf-8", errors="replace").strip()[-300:]
            if tail:
                log("SETUP", f".venv не хватает зависимостей: {tail}")
        return False
    except subprocess.TimeoutExpired:
        if log:
            log("ERROR", "Проверка .venv не уложилась в 60 секунд — "
                "считаю окружение не готовым.")
        return False
    except OSError:
        return False


def ensure_env_file(log) -> bool:
    """Нет .env — создаём из .env.example (первый запуск в новой папке)."""
    if ENV_PATH.exists():
        return True
    example = BASE_DIR / ".env.example"
    if not example.exists():
        log("ERROR", "Нет ни .env, ни .env.example — нечего создавать.")
        return False
    try:
        shutil.copyfile(example, ENV_PATH)
    except OSError as e:
        log("ERROR", f"Не удалось создать .env: {e}")
        return False
    log("WARNING", ".env создан из .env.example. Проверь DATABASE_URL, "
        "SECRET_KEY и PORT (например, PORT=8010), затем нажми «Перезапустить».")
    return True


def _pip_install(log) -> bool:
    log("SETUP", "Ставлю зависимости в .venv (до 3 минут, один раз; "
        "прогресс — в логе)...")
    # без -q: видно, какой пакет ставится и на чём pip упал
    cmd = [str(VENV_PY), "-m", "pip", "install", "-r", str(REQUIREMENTS)]

    def _run_pip(pip_cmd: list) -> int:
        """pip с таймаутом: вечное ожидание исключено."""
        proc = subprocess.Popen(
            pip_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            cwd=str(BASE_DIR), creationflags=hidden_creationflags(),
        )
        for line in proc.stdout or []:
            line = line.strip()
            if line:
                log("SETUP", line[:200])
        try:
            return proc.wait(timeout=900)  # 15 минут максимум
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            log("ERROR", "pip завис на 15 минут — остановлен (проблемы с сетью?).")
            return -1

    code = _run_pip(cmd)
    if code != 0:
        # pypi.org из РФ бывает недоступен — пробуем зеркало Яндекса
        log("SETUP", "pip упал с кодом " + str(code) + ", пробую зеркало mirror.yandex.ru…")
        mirror = cmd + ["-i", "https://mirror.yandex.ru/mirrors/pypi/simple",
                        "--trusted-host", "mirror.yandex.ru"]
        code = _run_pip(mirror)
        if code != 0:
            log("ERROR", f"pip install завершился с кодом {code}.")
            return False
    log("SETUP", "Зависимости установлены.")
    _venv_stamp_write()
    return True


def ensure_venv(log) -> bool:
    """.venv есть и работает? Нет — создаём и ставим зависимости."""
    if venv_ready():
        return True
    if not VENV_PY.exists():
        log("SETUP", ".venv не найден — создаю (один раз)...")
        try:
            r = subprocess.run(
                [sys.executable, "-m", "venv", str(BASE_DIR / ".venv")],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                cwd=str(BASE_DIR), creationflags=hidden_creationflags(),
                timeout=600,
            )
        except subprocess.TimeoutExpired:
            log("ERROR", "Создание .venv зависло (10 мин) — остановлено.")
            return False
        if not VENV_PY.exists():
            tail = (r.stdout or "")[-400:].strip()
            log("ERROR", f"Не удалось создать .venv. {tail}")
            return False
    return _pip_install(log)


def ensure_database(log) -> bool:
    """БД из DATABASE_URL доступна? Нет — поднимаем портативный PostgreSQL."""
    target = db_target()
    if target is None:
        return True  # SQLite или не разобрать — сервер разберётся сам
    host, port = target
    if tcp_open(host, port):
        return True
    log("SETUP", f"БД {host}:{port} не отвечает — поднимаю портативный PostgreSQL...")
    if not (PG_CTL.exists() and PG_DATA.exists()):
        log("ERROR", "local\\pgsql16 не найден. Подними БД по LOCAL_RUN.md "
            "или проверь DATABASE_URL в .env.")
        return False
    log("SETUP", f"Запускаю pg_ctl: {PG_CTL.name} -D local\\pgdata start (до 90 сек)...")
    # ВАЖНО: pg_ctl запускаем БЕЗ пайпов. На Windows pg_ctl порождает
    # postgres.exe, и тот наследует дескриптор пайпа. После выхода pg_ctl
    # пайп не закрывается, и subprocess.run() вечно ждёт EOF внутри
    # communicate(): таймаут срабатывает, но затем run() делает второй
    # communicate() уже БЕЗ таймаута — поток подготовки зависал навсегда,
    # и API так и не запускался (в логе — тишина после «Запускаю pg_ctl»).
    # Поэтому вывод pg_ctl пишем в файл и ждём только завершения pg_ctl.
    pgctl_out = PG_DATA / "pgctl-last-run.log"
    rc = None
    try:
        with open(pgctl_out, "w", encoding="utf-8", errors="replace") as out:
            proc = subprocess.Popen(
                [str(PG_CTL), "-D", str(PG_DATA), "-l", str(PG_SERVER_LOG),
                 "-t", "30", "-w", "start"],
                stdout=out, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True, cwd=str(BASE_DIR),
                creationflags=hidden_creationflags(),
            )
            try:
                rc = proc.wait(timeout=90)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                log("ERROR", "pg_ctl завис на 90 сек — убиваю. Смотри "
                    "local\\pgdata\\server.log (частая причина — кириллица "
                    "в пути к папке проекта).")
                return False
    except OSError as e:
        log("ERROR", f"Не удалось запустить pg_ctl: {e}")
        return False
    tail = ""
    try:
        tail = pgctl_out.read_text(
            encoding="utf-8", errors="replace"
        ).strip()[-400:]
    except OSError:
        pass
    if tail:
        log("SETUP", tail)
    log("SETUP", f"pg_ctl завершился с кодом {rc}.")
    if not tcp_open(host, port, timeout=3):
        log("ERROR", f"PostgreSQL не поднялся. Лог: {PG_SERVER_LOG}")
        return False
    log("SETUP", "PostgreSQL запущен (данные: local\\pgdata).")
    return True


def shutdown_database(log) -> None:
    """Остановить портативный PostgreSQL (при выходе из лаунчера)."""
    target = db_target()
    if target is None:
        return
    host, port = target
    if host not in ("127.0.0.1", "localhost"):
        return  # не наш локальный кластер — не трогаем
    if not (PG_CTL.exists() and PG_DATA.exists()):
        return
    if not tcp_open(host, port):
        return
    log("LAUNCHER", "Останавливаю PostgreSQL...")
    try:
        subprocess.run(
            [str(PG_CTL), "-D", str(PG_DATA), "-m", "fast", "stop"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=30, creationflags=hidden_creationflags(),
        )
        if tcp_open(host, port):
            log("WARNING", "Похоже, на этом порту работает не наш PostgreSQL "
                "— оставил его работать.")
        else:
            log("LAUNCHER", "PostgreSQL остановлен. Данные в local\\pgdata целы.")
    except Exception as e:
        log("WARNING", f"Не удалось остановить PostgreSQL: {e}")


# ============================================================
# СОХРАНЯЕМЫЕ НАСТРОЙКИ (manager_settings.json)
# ============================================================

DEFAULT_SETTINGS = {
    # запускать Manager вместе с Windows
    "autostart_windows": True,
    # при запуске самой Windows (--autorun) сразу прятаться в трей
    "start_minimized": True,
    # автоматически поднимать упавшие процессы
    "auto_recover": True,

    # "quick" — Quick Tunnel, временная ссылка trycloudflare.com
    # "named" — именованный туннель, ПОСТОЯННАЯ ссылка (нужен домен на Cloudflare)
    "tunnel_mode": "quick",
    # постоянный адрес, например "https://media.ваш-домен.ру"
    "tunnel_hostname": "",
    # имя или UUID туннеля (то, что указывал в "cloudflared tunnel create")
    "tunnel_name": "",
    # путь к файлу <UUID>.json — необязательно, если он лежит в ~/.cloudflared
    "tunnel_cred_file": "",
    # токен туннеля из веб-панели — необязательно (альтернатива имени+cred)
    "tunnel_token": "",

    # --- публикация api-url.json на GitHub Pages ---
    # автоматически публиковать ссылку туннеля в репозиторий сайта
    "publish_enabled": True,
    # GitHub-токен с правом записи в репозиторий фронта.
    # Пусто — берётся GITHUB_TOKEN из .env
    "github_token": "",
    "frontend_repo": "Kuvion/kuvion.github.io",
    "frontend_branch": "main",
    # последний опубликованный адрес (чтобы не публиковать один и тот же дважды)
    "last_published_url": "",
}


def load_settings() -> dict:
    try:
        if SETTINGS_PATH.exists():
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = dict(DEFAULT_SETTINGS)
                for key in DEFAULT_SETTINGS:
                    if key in data:
                        merged[key] = data[key]
                for key in ("autostart_windows", "start_minimized",
                            "auto_recover", "publish_enabled"):
                    merged[key] = bool(merged[key])
                for key in ("tunnel_hostname", "tunnel_name",
                            "tunnel_cred_file", "tunnel_token",
                            "github_token", "frontend_repo",
                            "frontend_branch", "last_published_url"):
                    merged[key] = str(merged[key]).strip()
                if merged["tunnel_mode"] not in ("quick", "named"):
                    merged["tunnel_mode"] = "quick"
                return merged
    except Exception:
        pass
    return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict):
    try:
        SETTINGS_PATH.write_text(
            json.dumps(settings, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


SETTINGS = load_settings()
AUTO_RECOVER = SETTINGS["auto_recover"]

# True, когда Manager запустила сама Windows (в автозагрузке прописан флаг).
CLI_AUTORUN = "--autorun" in sys.argv

# ============================================================
# СЛУЖЕБНОЕ
# ============================================================

def crash_log(text: str):
    try:
        (BASE_DIR / "manager_crash.log").write_text(text, encoding="utf-8")
    except Exception:
        pass


def find_cloudflared():
    """Ищет cloudflared рядом с приложением и в PATH."""
    candidates = [
        LOCAL_CLOUDFLARED,
        BASE_DIR / "cloudflared-windows-amd64.exe",
        BASE_DIR / "cloudflared-windows-386.exe",
    ]

    for p in candidates:
        if p.exists():
            return str(p)

    found = shutil.which("cloudflared")
    if found:
        return found

    return None


def is_windows():
    return sys.platform.startswith("win")


def hidden_creationflags():
    if not is_windows():
        return 0
    return 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


# ============================================================
# АВТОЗАПУСК WINDOWS
# ============================================================

# Текст последней ошибки автозапуска (для показа пользователю).
AUTOSTART_ERROR = ""


def build_autostart_command() -> str:
    """Команда, которую Windows выполнит при входе в систему."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --autorun'

    pythonw = Path(sys.executable)

    # Если запущено через python.exe — берём pythonw.exe,
    # чтобы после перезагрузки не открывалось чёрное консольное окно.
    if pythonw.name.lower() == "python.exe":
        candidate = pythonw.with_name("pythonw.exe")
        if candidate.exists():
            pythonw = candidate

    script = Path(__file__).resolve()
    return f'"{pythonw}" "{script}" --autorun'


def get_windows_autostart_command():
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_REG_NAME)
            return value
    except Exception:
        return None


def enable_windows_autostart(enabled: bool) -> bool:
    """Автозапуск без администратора через HKCU\\Run.

    Возвращает True при успехе. При ошибке её текст кладётся
    в AUTOSTART_ERROR, чтобы показать пользователю настоящую причину.
    """
    global AUTOSTART_ERROR
    AUTOSTART_ERROR = ""

    if winreg is None:
        AUTOSTART_ERROR = "winreg недоступен (не Windows)"
        return False

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            key_path,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                # ВАЖНО: первый аргумент — открытый ключ реестра.
                winreg.SetValueEx(
                    key,
                    AUTOSTART_REG_NAME,
                    0,
                    winreg.REG_SZ,
                    build_autostart_command(),
                )
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        AUTOSTART_ERROR = f"{type(e).__name__}: {e}"
        return False


def is_windows_autostart_enabled() -> bool:
    return get_windows_autostart_command() is not None


# ============================================================
# ИКОНКИ
# ============================================================

def make_status_icon(state="stopped", size=64):
    """Простая иконка для трея, не требует внешних файлов."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)

    colors = {
        "running": QColor("#2ecc71"),
        "partial": QColor("#f39c12"),
        "stopped": QColor("#7f8c8d"),
        "error": QColor("#e74c3c"),
    }

    color = colors.get(state, colors["stopped"])

    painter.setBrush(color)
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(4, 4, size - 8, size - 8)

    painter.setBrush(QColor("#ffffff"))

    if state == "running":
        painter.drawRect(22, 22, 20, 20)
    elif state == "partial":
        points = [
            (32, 16),
            (45, 32),
            (32, 48),
            (19, 32),
        ]
        from PySide6.QtGui import QPolygon
        from PySide6.QtCore import QPoint
        painter.drawPolygon(QPolygon([QPoint(x, y) for x, y in points]))
    elif state == "error":
        painter.setPen(QColor("#ffffff"))
        painter.setFont(QFont("Segoe UI", 26, QFont.Bold))
        painter.drawText(0, 7, size, size - 7, Qt.AlignCenter, "!")
    else:
        from PySide6.QtGui import QPolygon
        from PySide6.QtCore import QPoint
        painter.drawPolygon(
            QPolygon([
                QPoint(27, 20),
                QPoint(27, 44),
                QPoint(44, 32),
            ])
        )

    painter.end()
    return QIcon(pix)


def load_app_icon():
    if ICON_PATH.exists():
        icon = QIcon(str(ICON_PATH))
        if not icon.isNull():
            return icon

    if SVG_ICON_PATH.exists():
        icon = QIcon(str(SVG_ICON_PATH))
        if not icon.isNull():
            return icon

    return make_status_icon("stopped")


# ============================================================
# SIGNALS
# ============================================================

class LogSignals(QObject):
    line = Signal(str, str)  # source, text
    process_state = Signal(str, bool, int)  # source, running, returncode
    public_url = Signal(str)
    publish_result = Signal(bool, str, str)  # ok, message, url
    error = Signal(str)


# ============================================================
# PROCESS MANAGER
# ============================================================

class ProcessManager:
    def __init__(self, signals: LogSignals):
        self.signals = signals

        self.server_process = None
        self.cloudflare_process = None

        self.server_manual_stop = False
        self.cloudflare_manual_stop = False

        self.cloudflare_url = ""

        self.log_history = deque(maxlen=MAX_LOG_LINES)
        self.log_lock = threading.Lock()
        self._bootstrapping = False
        # защита от цикла падений (см. CRASH_LOOP_* в настройках)
        self._crash_times: list[float] = []
        self._server_started_at = 0.0

    # --------------------------------------------------------
    # ЛОГИ
    # --------------------------------------------------------

    def log(self, source, text):
        line = f"[{source}] {text}"
        with self.log_lock:
            self.log_history.append(line)
        self.signals.line.emit(source, text)

    def get_logs(self):
        with self.log_lock:
            return list(self.log_history)

    # --------------------------------------------------------
    # СОСТОЯНИЕ
    # --------------------------------------------------------

    def server_running(self):
        return (
            self.server_process is not None
            and self.server_process.poll() is None
        )

    def cloudflare_running(self):
        return (
            self.cloudflare_process is not None
            and self.cloudflare_process.poll() is None
        )

    # --------------------------------------------------------
    # ЧТЕНИЕ STDOUT
    # --------------------------------------------------------

    def _read_stream(self, proc, source):
        stream = proc.stdout

        try:
            for raw in iter(stream.readline, b""):
                if not raw:
                    break

                try:
                    text = raw.decode("utf-8", errors="replace").rstrip()
                except Exception:
                    text = str(raw).rstrip()

                if not text:
                    continue

                self.log(source, text)

                if source == "CLOUDFLARE":
                    self._detect_cloudflare_url(text)

        except Exception as e:
            self.log(source, f"Ошибка чтения вывода: {e}")
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _detect_cloudflare_url(self, text):
        # Quick Tunnel обычно печатает:
        # https://xxxx.trycloudflare.com
        match = re.search(
            r"https://[a-zA-Z0-9.-]+\.trycloudflare\.com",
            text,
            re.IGNORECASE,
        )

        if not match:
            return

        url = match.group(0).rstrip(".,);]")

        if url != self.cloudflare_url:
            self.cloudflare_url = url
            self.signals.public_url.emit(url)
            self.log("LAUNCHER", f"Публичная ссылка получена: {url}")

    # --------------------------------------------------------
    # SERVER
    # --------------------------------------------------------

    def start_server(self, _from_bootstrap=False):
        if self.server_running():
            self.log("LAUNCHER", "Сервер уже запущен.")
            return

        if not APP_MAIN_PATH.exists():
            self.log("ERROR", f"Не найден app/main.py в {BASE_DIR}")
            self.signals.error.emit(
                f"Не найден файл app/main.py.\n\nОжидаемый путь:\n{APP_MAIN_PATH}"
            )
            return

        if not ensure_env_file(self.log):
            self.signals.error.emit(
                "Не найден .env и не удалось создать его из .env.example.\n\n"
                f"Ожидаемый путь:\n{ENV_PATH}"
            )
            return

        # Подготовка (.venv и БД) — всегда в фоновом потоке. Раньше
        # проверка .venv (subprocess-импорт всех зависимостей — до 60
        # секунд на Windows с антивирусом) выполнялась в потоке окна:
        # лаунчер подвисал и «старт был слишком долгим». Теперь проверка
        # всегда идёт в рабочем потоке; при готовом окружении (маркер
        # .venv/.kuvion_ready) она почти мгновенная.
        if self._bootstrapping:
            self.log("LAUNCHER", "Подготовка (.venv / база) ещё идёт — подожди.")
            return
        if not _from_bootstrap:
            self._bootstrapping = True
            self.log("LAUNCHER", "Проверяю окружение: .venv и база данных…")
            threading.Thread(
                target=self._bootstrap_and_start, daemon=True
            ).start()
            return

        if port_busy(SERVER_HOST, SERVER_PORT):
            msg = (
                f"Порт {SERVER_PORT} занят.\n\n"
                "Поменяй PORT в .env (например, PORT=8010) "
                "и нажми «Перезапустить»."
            )
            self.log("ERROR", f"Порт {SERVER_PORT} занят — сервер не запущен.")
            self.signals.error.emit(msg)
            return

        self.server_manual_stop = False

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        # внешний адрес для OAuth redirect_uri, если туннель уже поднят
        if self.cloudflare_url:
            env["PUBLIC_API_URL"] = self.cloudflare_url

        kwargs = dict(
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            creationflags=hidden_creationflags(),
        )

        try:
            self.server_process = subprocess.Popen(
                [str(server_python()), "-u", "-m", "uvicorn", "app.main:app",
                 "--host", SERVER_HOST, "--port", str(SERVER_PORT)],
                **kwargs,
            )
        except Exception as e:
            self.log("ERROR", f"Не удалось запустить сервер: {e}")
            self.signals.error.emit(str(e))
            return

        pid = self.server_process.pid
        self._server_started_at = time.monotonic()

        threading.Thread(
            target=self._read_stream,
            args=(self.server_process, "SERVER"),
            daemon=True,
        ).start()

        threading.Thread(
            target=self._watch_server,
            args=(self.server_process,),
            daemon=True,
        ).start()

        self.log("LAUNCHER", f"Kuvion API запущен. PID={pid}")
        self.signals.process_state.emit("server", True, 0)

    def _watch_server(self, proc):
        code = proc.wait()

        if proc is not self.server_process:
            return

        self.server_process = None

        if self.server_manual_stop:
            self.log("LAUNCHER", "Kuvion API остановлен.")
        else:
            if code == 0:
                self.log("LAUNCHER", "Kuvion API завершился (код 0).")
            else:
                self.log("ERROR", f"Kuvion API завершился с кодом {code}.")

        self.signals.process_state.emit("server", False, code)

        if AUTO_RECOVER and not self.server_manual_stop:
            # ---- защита от цикла падений ----
            # сервер, проживший >CRASH_LOOP_WINDOW секунд, считается
            # «нормальным»: его падение начинает счёт заново
            ran_long = (time.monotonic() - self._server_started_at) > CRASH_LOOP_WINDOW
            if ran_long:
                self._crash_times = []
            self._crash_times.append(time.monotonic())
            self._crash_times = [
                t for t in self._crash_times
                if time.monotonic() - t <= CRASH_LOOP_WINDOW
            ]
            if len(self._crash_times) >= CRASH_LOOP_MAX:
                self.log(
                    "ERROR",
                    f"Сервер падает {len(self._crash_times)} раза подряд — "
                    "автоперезапуск ОСТАНОВЛЕН. Причину видно в логе выше "
                    "(обычно: не хватает зависимостей, занят порт или "
                    "недоступна база). Исправь и нажми «Перезапустить».",
                )
                self._crash_times = []
                return
            self.log(
                "LAUNCHER",
                f"Автовосстановление сервера через {RECOVER_DELAY} сек. "
                f"(падение {len(self._crash_times)}/{CRASH_LOOP_MAX} за "
                f"{CRASH_LOOP_WINDOW} сек)",
            )
            threading.Thread(
                target=self._delayed_restart_server,
                daemon=True,
            ).start()

    def _delayed_restart_server(self):
        time.sleep(RECOVER_DELAY)
        if not self.server_manual_stop and not self.server_running():
            self.start_server()

    def stop_server(self):
        self.server_manual_stop = True

        proc = self.server_process
        if not proc or proc.poll() is not None:
            self.server_process = None
            self.signals.process_state.emit("server", False, 0)
            return

        self.log("LAUNCHER", "Остановка Kuvion API...")

        self._kill_process_tree(proc)

        self.server_process = None
        self.signals.process_state.emit("server", False, 0)

    def restart_server(self):
        self.log("LAUNCHER", "Перезапуск Kuvion API...")
        self._crash_times = []   # ручной перезапуск сбрасывает счётчик падений
        self.stop_server()
        time.sleep(1)
        self.start_server()

    # --------------------------------------------------------
    # ПОДГОТОВКА ОКРУЖЕНИЯ (.venv + БД)
    # --------------------------------------------------------

    def _bootstrap_and_start(self):
        """Фоновая подготовка .venv и базы, затем запуск сервера.

        Всё тело обёрнуто: любое исключение в потоке пишется в лог и в
        manager_crash.log — раньше поток умирал молча (.pyw без консоли,
        stderr в никуда) и «подготовка» висела навсегда без единой строчки.
        """
        import traceback

        self._bootstrapping = True
        ok = False
        try:
            try:
                self.log("SETUP", "Шаг 1/2: проверяю .venv и зависимости...")
                venv_ok = ensure_venv(self.log)
                self.log("SETUP", f".venv: {'готов' if venv_ok else 'ОШИБКА'}.")
            except Exception as e:
                venv_ok = False
                self.log("ERROR", f"Подготовка .venv: {e}\n{traceback.format_exc()}")
            try:
                self.log("SETUP", "Шаг 2/2: проверяю базу данных...")
                db_ok = ensure_database(self.log)
                self.log("SETUP", f"База данных: {'готова' if db_ok else 'ОШИБКА'}.")
            except Exception as e:
                db_ok = False
                self.log("ERROR", f"Подготовка базы данных: {e}\n{traceback.format_exc()}")
            ok = venv_ok and db_ok
            if not venv_ok:
                self.log("ERROR", "Без .venv сервер не запустить (нет зависимостей).")
            if not db_ok:
                self.log("ERROR", "Без базы данных сервер не запускаем — "
                         "иначе он падал бы по кругу.")
        except Exception:
            crash_log(traceback.format_exc())
            self.log("ERROR", "Подготовка окружения упала с исключением — "
                     "подробности в manager_crash.log.")
        finally:
            self._bootstrapping = False
        if ok:
            self.start_server(_from_bootstrap=True)
        else:
            self.signals.error.emit(
                "Не удалось подготовить окружение.\n\n"
                "Подробности — в логах (кнопка «Открыть логи»)."
            )

    def stop_database(self):
        """Остановить локальный PostgreSQL (выход из лаунчера)."""
        shutdown_database(self.log)

    # --------------------------------------------------------
    # CLOUDFLARE
    # --------------------------------------------------------

    def start_cloudflare(self):
        if self.cloudflare_running():
            self.log("LAUNCHER", "Cloudflare Tunnel уже запущен.")
            return

        cloudflared = find_cloudflared()

        if not cloudflared:
            message = (
                "cloudflared.exe не найден.\n\n"
                "Сделай одно из двух:\n\n"
                "1. Положи cloudflared.exe рядом с launcher.pyw\n"
                "или\n"
                "2. Установи cloudflared в PATH.\n\n"
                "Официальная страница загрузки:\n"
                "https://developers.cloudflare.com/cloudflare-one/"
                "connections/connect-networks/downloads/"
            )
            self.log("ERROR", "cloudflared.exe не найден.")
            self.signals.error.emit(message)
            return

        named_mode = SETTINGS.get("tunnel_mode") == "named"

        # ---- сборка команды ---------------------------------------
        if named_mode:
            hostname = SETTINGS.get("tunnel_hostname", "")
            token = SETTINGS.get("tunnel_token", "")
            name = SETTINGS.get("tunnel_name", "")
            cred = SETTINGS.get("tunnel_cred_file", "")

            if not hostname:
                self.log("ERROR", "Не задан постоянный адрес туннеля.")
                self.signals.error.emit(
                    "Включён режим именованного туннеля, но не указан "
                    "постоянный адрес.\n\n"
                    "Заполни поле «Постоянный адрес» в разделе "
                    "«Туннель Cloudflare»."
                )
                return

            if not token and not name:
                self.log("ERROR", "Не заданы ни токен, ни имя туннеля.")
                self.signals.error.emit(
                    "Включён режим именованного туннеля, но не указаны ни "
                    "токен, ни имя/UUID туннеля.\n\n"
                    "Заполни соответствующие поля в разделе "
                    "«Туннель Cloudflare»."
                )
                return

            if token:
                cmd = [
                    cloudflared, "tunnel", "--no-autoupdate",
                    "run", "--token", token,
                ]
            else:
                cmd = [
                    cloudflared, "tunnel", "--no-autoupdate", "run",
                    "--url", SERVER_URL,
                ]
                if cred:
                    cmd += ["--cred-file", cred]
                cmd.append(name)
        else:
            cmd = [
                cloudflared, "tunnel", "--no-autoupdate",
                "--url", SERVER_URL,
            ]

            # Если в стандартной папке .cloudflared есть config.yml,
            # Quick Tunnel может не запуститься.
            user_profile = Path(
                os.environ.get("USERPROFILE", str(Path.home()))
            )
            config = user_profile / ".cloudflared" / "config.yml"
            if config.exists():
                self.log(
                    "WARNING",
                    f"Обнаружен {config}. Quick Tunnel может быть "
                    "несовместим с существующим config.yml.",
                )

        if not self.server_running():
            self.log(
                "WARNING",
                "Kuvion API не запущен. Сначала запускаю его."
            )
            self.start_server()
            time.sleep(1)

        self.cloudflare_manual_stop = False
        if named_mode:
            self.cloudflare_url = SETTINGS.get("tunnel_hostname", "")
        else:
            self.cloudflare_url = ""
        self.signals.public_url.emit(self.cloudflare_url)

        env = os.environ.copy()

        kwargs = dict(
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            creationflags=hidden_creationflags(),
        )

        try:
            self.cloudflare_process = subprocess.Popen(cmd, **kwargs)
        except Exception as e:
            self.log("ERROR", f"Не удалось запустить Cloudflare: {e}")
            self.signals.error.emit(str(e))
            return

        pid = self.cloudflare_process.pid

        threading.Thread(
            target=self._read_stream,
            args=(self.cloudflare_process, "CLOUDFLARE"),
            daemon=True,
        ).start()

        threading.Thread(
            target=self._watch_cloudflare,
            args=(self.cloudflare_process,),
            daemon=True,
        ).start()

        self.log("LAUNCHER", f"Cloudflare Tunnel запущен. PID={pid}")

        if named_mode:
            self.log("LAUNCHER", f"Постоянная ссылка: {self.cloudflare_url}")

        self.signals.process_state.emit("cloudflare", True, 0)

    def _watch_cloudflare(self, proc):
        code = proc.wait()

        if proc is not self.cloudflare_process:
            return

        self.cloudflare_process = None

        if self.cloudflare_manual_stop:
            self.log("LAUNCHER", "Cloudflare Tunnel остановлен.")
        else:
            if code == 0:
                self.log("LAUNCHER", "Cloudflare Tunnel завершился.")
            else:
                self.log(
                    "ERROR",
                    f"Cloudflare Tunnel завершился с кодом {code}."
                )
                if SETTINGS.get("tunnel_mode") == "named":
                    self.log(
                        "LAUNCHER",
                        "Проверь имя туннеля, cred-файл и то, что туннель "
                        "создан командой 'cloudflared tunnel create'."
                    )

        self.signals.process_state.emit("cloudflare", False, code)

        if AUTO_RECOVER and not self.cloudflare_manual_stop:
            self.log(
                "LAUNCHER",
                f"Автовосстановление Cloudflare через {RECOVER_DELAY} сек."
            )
            threading.Thread(
                target=self._delayed_restart_cloudflare,
                daemon=True,
            ).start()

    def _delayed_restart_cloudflare(self):
        time.sleep(RECOVER_DELAY)
        if (
            not self.cloudflare_manual_stop
            and not self.cloudflare_running()
        ):
            self.start_cloudflare()

    def stop_cloudflare(self):
        self.cloudflare_manual_stop = True

        proc = self.cloudflare_process
        if not proc or proc.poll() is not None:
            self.cloudflare_process = None
            self.cloudflare_url = ""
            self.signals.public_url.emit("")
            self.signals.process_state.emit("cloudflare", False, 0)
            return

        self.log("LAUNCHER", "Остановка Cloudflare Tunnel...")

        self._kill_process_tree(proc)

        self.cloudflare_process = None
        self.cloudflare_url = ""
        self.signals.public_url.emit("")
        self.signals.process_state.emit("cloudflare", False, 0)

    def restart_cloudflare(self):
        if SETTINGS.get("tunnel_mode") == "named":
            self.log("LAUNCHER", "Перезапуск Cloudflare Tunnel...")
        else:
            self.log(
                "LAUNCHER",
                "Перезапуск Cloudflare. Ссылка будет изменена (Quick Tunnel)."
            )
        self.stop_cloudflare()
        time.sleep(1)
        self.start_cloudflare()

    # --------------------------------------------------------
    # PROCESS KILL
    # --------------------------------------------------------

    def _kill_process_tree(self, proc):
        try:
            pid = proc.pid

            if is_windows():
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=0x08000000,
                    timeout=10,
                )
            else:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()

        except Exception as e:
            self.log("ERROR", f"Ошибка остановки процесса: {e}")

    # --------------------------------------------------------
    # ВСЁ
    # --------------------------------------------------------

    def start_all(self):
        self.start_server()
        time.sleep(1)
        self.start_cloudflare()

    def stop_all(self):
        self.stop_cloudflare()
        self.stop_server()


# ============================================================
# GUI
# ============================================================

class StatusCard(QFrame):
    def __init__(self, title, initial="Остановлен"):
        super().__init__()
        self.setObjectName("statusCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(3)

        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")

        self.status = QLabel(initial)
        self.status.setObjectName("statusText")
        self.status.setWordWrap(True)

        layout.addWidget(title_label)
        layout.addWidget(self.status)

    def set_status(self, text, state):
        self.status.setText(text)
        self.status.setProperty("state", state)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)


class MainWindow(QMainWindow):
    def __init__(self, manager: ProcessManager, tray: QSystemTrayIcon):
        super().__init__()

        self.manager = manager
        self.tray = tray
        self.allow_real_close = False
        self.logs_window = None
        self.publish_thread = None

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(640, 500)
        self.resize(920, 840)
        self.setWindowIcon(load_app_icon())

        self.server_running = False
        self.cloudflare_running = False

        self._build_ui()
        self._connect_signals()
        self._load_initial_state()

    # --------------------------------------------------------
    # UI
    # --------------------------------------------------------

    def _build_ui(self):
        # Всё содержимое — в прокрутку: на маленьких экранах и при
        # масштабировании Windows ничего не сминается и не срезается.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        central = QWidget()

        root = QVBoxLayout(central)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(12)

        # Header
        header = QHBoxLayout()

        title_box = QVBoxLayout()
        title = QLabel("Kuvion Server Manager")
        title.setObjectName("mainTitle")

        subtitle = QLabel("Бэкенд + Cloudflare Tunnel + GitHub Pages")
        subtitle.setObjectName("subtitle")

        title_box.addWidget(title)
        title_box.addWidget(subtitle)

        header.addLayout(title_box)
        header.addStretch()

        root.addLayout(header)

        # Status
        cards = QHBoxLayout()
        cards.setSpacing(12)

        self.server_card = StatusCard("KUVION API")
        self.cloudflare_card = StatusCard("CLOUDFLARE", "Не запущен")
        self.db_card = StatusCard("БАЗА ДАННЫХ")

        cards.addWidget(self.server_card)
        cards.addWidget(self.cloudflare_card)
        cards.addWidget(self.db_card)

        root.addLayout(cards)

        # Public URL
        url_group = QGroupBox("Общий доступ")
        url_layout = QVBoxLayout(url_group)
        url_layout.setContentsMargins(14, 18, 14, 14)
        url_layout.setSpacing(8)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(
            "Публичная ссылка появится после запуска Cloudflare..."
        )
        self.url_edit.setReadOnly(True)

        url_row = QHBoxLayout()
        url_row.addWidget(self.url_edit, 1)

        self.copy_button = QPushButton("Копировать")
        self.copy_button.setObjectName("primaryButton")
        self.copy_button.clicked.connect(self.copy_public_url)

        url_row.addWidget(self.copy_button)

        url_layout.addLayout(url_row)

        self.url_status = QLabel("Общий доступ не запущен")
        self.url_status.setObjectName("muted")

        url_layout.addWidget(self.url_status)

        root.addWidget(url_group)

        # ------------------------------------------------------------
        # Публикация на GitHub Pages
        # ------------------------------------------------------------
        site_group = QGroupBox("Сайт (GitHub Pages)")
        site_layout = QVBoxLayout(site_group)
        site_layout.setContentsMargins(14, 18, 14, 14)
        site_layout.setSpacing(8)

        self.publish_checkbox = QCheckBox(
            "Публиковать адрес автоматически (api-url.json)"
        )
        self.publish_checkbox.setChecked(SETTINGS["publish_enabled"])
        self.publish_checkbox.toggled.connect(self.toggle_publish)

        site_layout.addWidget(self.publish_checkbox)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.github_token_edit = QLineEdit()
        self.github_token_edit.setPlaceholderText(
            "ghp_... — пусто = взять GITHUB_TOKEN из .env"
        )
        self.github_token_edit.setEchoMode(QLineEdit.Password)
        if SETTINGS["github_token"]:
            self.github_token_edit.setText(SETTINGS["github_token"])
        self.github_token_edit.textEdited.connect(
            lambda t: self._save_publish_setting("github_token", t)
        )

        self.frontend_repo_edit = QLineEdit()
        self.frontend_repo_edit.setPlaceholderText("Kuvion/kuvion.github.io")
        self.frontend_repo_edit.setText(SETTINGS["frontend_repo"])
        self.frontend_repo_edit.textEdited.connect(
            lambda t: self._save_publish_setting("frontend_repo", t)
        )

        self.frontend_branch_edit = QLineEdit()
        self.frontend_branch_edit.setText(SETTINGS["frontend_branch"])
        self.frontend_branch_edit.textEdited.connect(
            lambda t: self._save_publish_setting("frontend_branch", t)
        )

        form.addRow("GitHub-токен:", self.github_token_edit)
        form.addRow("Репозиторий:", self.frontend_repo_edit)
        form.addRow("Ветка:", self.frontend_branch_edit)

        site_layout.addLayout(form)

        publish_row = QHBoxLayout()
        self.publish_status = QLabel("Не публиковалось")
        self.publish_status.setObjectName("muted")
        self.publish_status.setWordWrap(True)

        self.publish_button = QPushButton("Опубликовать сейчас")
        self.publish_button.clicked.connect(lambda: self.publish_now())

        publish_row.addWidget(self.publish_status, 1)
        publish_row.addWidget(self.publish_button)

        site_layout.addLayout(publish_row)

        site_hint = QLabel(
            "Файл api-url.json в репозитории сайта сообщает фронту адрес "
            "бэкенда. GitHub Pages пересобирает сайт около минуты после "
            "публикации. Токен хранится только в manager_settings.json."
        )
        site_hint.setObjectName("muted")
        site_hint.setWordWrap(True)
        site_layout.addWidget(site_hint)

        root.addWidget(site_group)

        # ------------------------------------------------------------
        # Tunnel settings
        # ------------------------------------------------------------
        tunnel_group = QGroupBox("Туннель Cloudflare")
        tunnel_layout = QVBoxLayout(tunnel_group)
        tunnel_layout.setContentsMargins(14, 18, 14, 14)
        tunnel_layout.setSpacing(10)

        # Режим: подпись + выпадающий список в одну строку.
        mode_row = QHBoxLayout()
        mode_label = QLabel("Режим:")

        self.tunnel_mode_combo = QComboBox()
        self.tunnel_mode_combo.addItem(
            "Quick Tunnel — временная ссылка", "quick"
        )
        self.tunnel_mode_combo.addItem(
            "Именованный туннель — постоянная ссылка", "named"
        )
        # выставляем режим ДО подключения сигнала, чтобы не дёргать обработчик
        index = 1 if SETTINGS["tunnel_mode"] == "named" else 0
        self.tunnel_mode_combo.setCurrentIndex(index)

        mode_row.addWidget(mode_label)
        mode_row.addWidget(self.tunnel_mode_combo, 1)
        tunnel_layout.addLayout(mode_row)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.tunnel_hostname_edit = QLineEdit()
        self.tunnel_hostname_edit.setPlaceholderText(
            "https://media.ваш-домен.ру"
        )
        self.tunnel_hostname_edit.setText(SETTINGS["tunnel_hostname"])
        self.tunnel_hostname_edit.setToolTip(
            "Адрес, выданный командой\n"
            "cloudflared tunnel route dns <имя> media.твой-домен.ру"
        )

        self.tunnel_name_edit = QLineEdit()
        self.tunnel_name_edit.setPlaceholderText("например: mediaserver")
        self.tunnel_name_edit.setText(SETTINGS["tunnel_name"])

        self.tunnel_cred_edit = QLineEdit()
        self.tunnel_cred_edit.setPlaceholderText("можно оставить пустым")
        self.tunnel_cred_edit.setText(SETTINGS["tunnel_cred_file"])
        self.tunnel_cred_edit.setToolTip(
            "Путь к файлу <UUID>.json из папки .cloudflared.\n"
            "Если оставить пустым, cloudflared найдёт его сам."
        )

        self.tunnel_token_edit = QLineEdit()
        self.tunnel_token_edit.setPlaceholderText("можно оставить пустым")
        self.tunnel_token_edit.setText(SETTINGS["tunnel_token"])
        self.tunnel_token_edit.setToolTip(
            "Токен из веб-панели Cloudflare (Zero Trust).\n"
            "Альтернатива паре «имя + cred-файл»."
        )

        for w in (
            self.tunnel_hostname_edit,
            self.tunnel_name_edit,
            self.tunnel_cred_edit,
            self.tunnel_token_edit,
        ):
            w.setMinimumWidth(240)

        self.tunnel_hostname_edit.textEdited.connect(
            lambda t: self._save_tunnel_setting("tunnel_hostname", t)
        )
        self.tunnel_name_edit.textEdited.connect(
            lambda t: self._save_tunnel_setting("tunnel_name", t)
        )
        self.tunnel_cred_edit.textEdited.connect(
            lambda t: self._save_tunnel_setting("tunnel_cred_file", t)
        )
        self.tunnel_token_edit.textEdited.connect(
            lambda t: self._save_tunnel_setting("tunnel_token", t)
        )

        form.addRow("Постоянный адрес:", self.tunnel_hostname_edit)
        form.addRow("Имя / UUID туннеля:", self.tunnel_name_edit)
        form.addRow("Файл ключей (cred):", self.tunnel_cred_edit)
        form.addRow("Токен:", self.tunnel_token_edit)

        tunnel_layout.addLayout(form)

        # Подсказка отдельной строкой снизу — с переносом слов,
        # QVBoxLayout считает высоту таких подписей корректно.
        tunnel_hint = QLabel(
            "Постоянная ссылка требует домен, добавленный в Cloudflare "
            "(бесплатно, карта не нужна), и туннель, созданный один раз "
            "командами cloudflared: login -> create -> route dns."
        )
        tunnel_hint.setObjectName("muted")
        tunnel_hint.setWordWrap(True)
        tunnel_layout.addWidget(tunnel_hint)

        root.addWidget(tunnel_group)

        self._apply_tunnel_mode_state()
        self.tunnel_mode_combo.currentIndexChanged.connect(
            self.on_tunnel_mode_changed
        )

        # ------------------------------------------------------------
        # Buttons
        # ------------------------------------------------------------
        server_group = QGroupBox("Kuvion API")
        server_layout = QHBoxLayout(server_group)
        server_layout.setContentsMargins(14, 18, 14, 14)

        self.start_button = QPushButton("Запустить")
        self.restart_button = QPushButton("Перезапустить")
        self.stop_button = QPushButton("Остановить")

        self.start_button.clicked.connect(self.manager.start_server)
        self.restart_button.clicked.connect(self.manager.restart_server)
        self.stop_button.clicked.connect(self.manager.stop_server)

        server_layout.addWidget(self.start_button)
        server_layout.addWidget(self.restart_button)
        server_layout.addWidget(self.stop_button)

        root.addWidget(server_group)

        cloud_group = QGroupBox("Общий доступ Cloudflare")
        cloud_layout = QHBoxLayout(cloud_group)
        cloud_layout.setContentsMargins(14, 18, 14, 14)

        self.cloudflare_start_button = QPushButton("Запустить")
        self.cloudflare_restart_button = QPushButton("Перезапустить")
        self.cloudflare_stop_button = QPushButton("Остановить")

        self.cloudflare_start_button.clicked.connect(
            self.manager.start_cloudflare
        )
        self.cloudflare_restart_button.clicked.connect(
            self.manager.restart_cloudflare
        )
        self.cloudflare_stop_button.clicked.connect(
            self.manager.stop_cloudflare
        )

        cloud_layout.addWidget(self.cloudflare_start_button)
        cloud_layout.addWidget(self.cloudflare_restart_button)
        cloud_layout.addWidget(self.cloudflare_stop_button)

        root.addWidget(cloud_group)

        # Bottom row
        bottom = QHBoxLayout()

        self.open_docs_button = QPushButton("Локальный API (документация)")
        self.open_site_button = QPushButton("Открыть сайт")
        self.logs_button = QPushButton("Открыть логи")

        self.open_docs_button.clicked.connect(
            lambda: webbrowser.open(f"{SERVER_URL}/api/docs")
        )
        self.open_site_button.clicked.connect(
            lambda: webbrowser.open(SITE_URL)
        )
        self.logs_button.clicked.connect(self.open_logs)

        bottom.addWidget(self.open_docs_button)
        bottom.addWidget(self.open_site_button)
        bottom.addStretch()
        bottom.addWidget(self.logs_button)

        root.addLayout(bottom)

        # Settings
        settings_group = QGroupBox("Запуск")
        settings_layout = QHBoxLayout(settings_group)
        settings_layout.setContentsMargins(14, 14, 14, 14)

        self.autostart_checkbox = QCheckBox(
            "Запускать вместе с Windows"
        )
        self.autostart_checkbox.setChecked(SETTINGS["autostart_windows"])
        self.autostart_checkbox.toggled.connect(self.toggle_autostart)
        self.autostart_checkbox.setEnabled(is_windows())

        self.minimized_checkbox = QCheckBox(
            "После запуска Windows — сразу в трей"
        )
        self.minimized_checkbox.setChecked(SETTINGS["start_minimized"])
        self.minimized_checkbox.toggled.connect(self.toggle_start_minimized)

        self.recovery_checkbox = QCheckBox(
            "Автовосстановление процессов"
        )
        self.recovery_checkbox.setChecked(SETTINGS["auto_recover"])
        self.recovery_checkbox.toggled.connect(self.toggle_recovery)

        settings_layout.addWidget(self.autostart_checkbox)
        settings_layout.addWidget(self.minimized_checkbox)
        settings_layout.addWidget(self.recovery_checkbox)

        root.addWidget(settings_group)

        # Footer
        footer = QHBoxLayout()
        self.footer_status = QLabel("Готово")
        self.footer_status.setObjectName("muted")

        footer.addWidget(self.footer_status)
        footer.addStretch()

        tray_hint = QLabel("Закрытие окна -> трей")
        tray_hint.setObjectName("muted")
        footer.addWidget(tray_hint)

        root.addLayout(footer)

        scroll.setWidget(central)
        self.setCentralWidget(scroll)

        # периодическая проверка БД
        self.db_timer = QTimer(self)
        self.db_timer.timeout.connect(self.refresh_db_status)
        self.db_timer.start(DB_CHECK_INTERVAL_MS)
        self.refresh_db_status()

    # --------------------------------------------------------
    # SIGNALS
    # --------------------------------------------------------

    def _connect_signals(self):
        self.manager.signals.line.connect(self.on_log)
        self.manager.signals.public_url.connect(self.on_public_url)
        self.manager.signals.process_state.connect(self.on_process_state)
        self.manager.signals.publish_result.connect(self.on_publish_result)
        self.manager.signals.error.connect(self.on_error)

    def _load_initial_state(self):
        self._update_buttons()

    # --------------------------------------------------------
    # БД
    # --------------------------------------------------------

    def refresh_db_status(self):
        text, state = check_db()
        label = {
            "running": "Работает",
            "error": "Недоступна",
            "stopped": "Не настроена",
        }.get(state, "Неизвестно")
        self.db_card.set_status(f"{label}\n{text}", state)

    # --------------------------------------------------------
    # STATE
    # --------------------------------------------------------

    def on_process_state(self, source, running, code):
        if source == "server":
            self.server_running = running

            if running:
                self.server_card.set_status("Работает", "running")
            else:
                self.server_card.set_status("Остановлен", "stopped")

        elif source == "cloudflare":
            self.cloudflare_running = running

            if running:
                self.cloudflare_card.set_status(
                    "Общий доступ активен", "running"
                )
            else:
                self.cloudflare_card.set_status(
                    "Не запущен", "stopped"
                )

        self._update_buttons()
        self._update_tray_icon()

    def _update_tray_icon(self):
        if self.server_running and self.cloudflare_running:
            state = "running"
        elif self.server_running or self.cloudflare_running:
            state = "partial"
        else:
            state = "stopped"
        self.tray.setIcon(make_status_icon(state))

    def _update_buttons(self):
        self.start_button.setEnabled(not self.server_running)
        self.restart_button.setEnabled(self.server_running)
        self.stop_button.setEnabled(self.server_running)

        self.cloudflare_start_button.setEnabled(not self.cloudflare_running)
        self.cloudflare_restart_button.setEnabled(self.cloudflare_running)
        self.cloudflare_stop_button.setEnabled(self.cloudflare_running)

        has_url = bool(self.url_edit.text().strip())
        self.copy_button.setEnabled(has_url)

    # --------------------------------------------------------
    # URL + ПУБЛИКАЦИЯ
    # --------------------------------------------------------

    def on_public_url(self, url):
        self.url_edit.setText(url)

        if url:
            self.url_status.setText(
                "Ссылка готова — сайт обновится после публикации api-url.json"
            )
            self.url_status.setProperty("state", "good")
        else:
            self.url_status.setText("Общий доступ не запущен")
            self.url_status.setProperty("state", "")

        self.url_status.style().unpolish(self.url_status)
        self.url_status.style().polish(self.url_status)

        self._update_buttons()

        # автопубликация: только когда адрес изменился
        if (
            url
            and SETTINGS["publish_enabled"]
            and url != SETTINGS.get("last_published_url", "")
        ):
            self.publish_now(url)

    def _publish_worker(self, url: str):
        """Поток публикации api-url.json (scripts/publish_url.py)."""
        try:
            from scripts.publish_url import publish_api_url
        except ImportError:
            import importlib.util

            spec = importlib.util.spec_from_file_location(
                "publish_url", BASE_DIR / "scripts" / "publish_url.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            publish_api_url = mod.publish_api_url

        token = SETTINGS["github_token"] or ENV.get("GITHUB_TOKEN", "")
        try:
            ok, message = publish_api_url(
                url,
                repo=SETTINGS["frontend_repo"],
                token=token,
                branch=SETTINGS["frontend_branch"],
            )
        except Exception as ex:  # публикация не должна ронять лаунчер
            ok, message = False, f"Ошибка публикации: {ex}"
        self.manager.signals.publish_result.emit(ok, message, url)

    def publish_now(self, url: str | None = None):
        url = (url or self.url_edit.text()).strip()
        if not url:
            self.publish_status.setText("Нет адреса — сначала запусти туннель")
            return
        if self.publish_thread and self.publish_thread.is_alive():
            return

        self.publish_status.setText("Публикую api-url.json...")
        self.publish_status.setProperty("state", "")
        self.publish_status.style().unpolish(self.publish_status)
        self.publish_status.style().polish(self.publish_status)

        self.publish_thread = threading.Thread(
            target=self._publish_worker, args=(url,), daemon=True)
        self.publish_thread.start()

    def on_publish_result(self, ok, message, url):
        self.publish_status.setText(message)
        self.publish_status.setProperty("state", "good" if ok else "bad")
        self.publish_status.style().unpolish(self.publish_status)
        self.publish_status.style().polish(self.publish_status)

        if ok:
            SETTINGS["last_published_url"] = url
            save_settings(SETTINGS)
            self.manager.log("LAUNCHER", f"api-url.json опубликован: {url}")
        else:
            self.manager.log("ERROR", f"Публикация не удалась: {message}")

    def toggle_publish(self, enabled):
        SETTINGS["publish_enabled"] = enabled
        save_settings(SETTINGS)
        self.footer_status.setText(
            "Автопубликация " + ("включена" if enabled else "выключена")
        )

    def _save_publish_setting(self, key, value):
        SETTINGS[key] = value.strip()
        save_settings(SETTINGS)

    # --------------------------------------------------------
    # URL
    # --------------------------------------------------------

    def copy_public_url(self):
        url = self.url_edit.text().strip()

        if not url:
            return

        QApplication.clipboard().setText(url)

        self.footer_status.setText("Публичная ссылка скопирована")

        QTimer.singleShot(
            2500,
            lambda: self.footer_status.setText("Готово")
        )

    # --------------------------------------------------------
    # ЛОГИ
    # --------------------------------------------------------

    def on_log(self, source, text):
        self.footer_status.setText(text[:140])

        if self.logs_window:
            try:
                self.logs_window.add_line(source, text)
            except RuntimeError:
                self.logs_window = None

    def on_error(self, message):
        self.footer_status.setText("Ошибка")

        QMessageBox.critical(self, APP_NAME, message)

    def open_logs(self):
        if self.logs_window:
            try:
                if self.logs_window.isVisible():
                    self.logs_window.raise_()
                    self.logs_window.activateWindow()
                else:
                    self.logs_window.show()
                    self.logs_window.raise_()
                    self.logs_window.activateWindow()
                return
            except RuntimeError:
                self.logs_window = None

        self.logs_window = LogsWindow(self.manager)
        self.logs_window.show()
        self.logs_window.raise_()
        self.logs_window.activateWindow()

    # --------------------------------------------------------
    # SETTINGS
    # --------------------------------------------------------

    def toggle_autostart(self, enabled):
        SETTINGS["autostart_windows"] = enabled
        save_settings(SETTINGS)

        if enable_windows_autostart(enabled):
            self.footer_status.setText(
                "Автозапуск Windows " +
                ("включён" if enabled else "выключен")
            )
        else:
            # Теперь показываем настоящую причину, а не просто «не удалось».
            reason = AUTOSTART_ERROR or "неизвестная причина"
            self.footer_status.setText("Не удалось изменить автозапуск")
            self.manager.log("ERROR", f"Ошибка автозапуска: {reason}")

    def toggle_start_minimized(self, enabled):
        SETTINGS["start_minimized"] = enabled
        save_settings(SETTINGS)
        self.footer_status.setText(
            "После запуска Windows окно " +
            ("будет скрыто в трей" if enabled else "будет показано")
        )

    def toggle_recovery(self, enabled):
        global AUTO_RECOVER
        AUTO_RECOVER = enabled
        SETTINGS["auto_recover"] = enabled
        save_settings(SETTINGS)
        self.footer_status.setText(
            "Автовосстановление " +
            ("включено" if enabled else "выключено")
        )

    # --------------------------------------------------------
    # TUNNEL SETTINGS
    # --------------------------------------------------------

    def _apply_tunnel_mode_state(self):
        named = self.tunnel_mode_combo.currentData() == "named"
        for w in (
            self.tunnel_hostname_edit,
            self.tunnel_name_edit,
            self.tunnel_cred_edit,
            self.tunnel_token_edit,
        ):
            w.setEnabled(named)

    def on_tunnel_mode_changed(self, index):
        mode = self.tunnel_mode_combo.currentData()
        SETTINGS["tunnel_mode"] = mode
        save_settings(SETTINGS)
        self._apply_tunnel_mode_state()

        if mode == "named":
            self.footer_status.setText(
                "Режим: именованный туннель (постоянная ссылка)"
            )
        else:
            self.footer_status.setText(
                "Режим: Quick Tunnel (временная ссылка)"
            )

    def _save_tunnel_setting(self, key, value):
        SETTINGS[key] = value.strip()
        save_settings(SETTINGS)

    # --------------------------------------------------------
    # CLOSE -> TRAY
    # --------------------------------------------------------

    def closeEvent(self, event):
        if self.allow_real_close:
            event.accept()
            return

        self.hide()
        self.tray.showMessage(
            APP_NAME,
            "Kuvion Server продолжает работать в фоне.",
            QSystemTrayIcon.Information,
            1800,
        )
        event.ignore()

    def real_close(self):
        self.allow_real_close = True
        self.manager.stop_all()
        self.manager.stop_database()
        QApplication.quit()


class LogsWindow(QWidget):
    def __init__(self, manager):
        super().__init__()

        self.manager = manager

        self.setWindowTitle("Логи — Kuvion Server Manager")
        self.resize(1000, 650)
        self.setMinimumSize(650, 400)
        self.setWindowIcon(load_app_icon())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        toolbar = QHBoxLayout()

        self.copy_selected_button = QPushButton("Копировать выделенное")
        self.copy_all_button = QPushButton("Копировать всё")
        self.clear_button = QPushButton("Очистить")

        self.copy_selected_button.clicked.connect(self.copy_selected)
        self.copy_all_button.clicked.connect(self.copy_all)
        self.clear_button.clicked.connect(lambda: self.text.clear())

        toolbar.addWidget(self.copy_selected_button)
        toolbar.addWidget(self.copy_all_button)
        toolbar.addWidget(self.clear_button)
        toolbar.addStretch()

        layout.addLayout(toolbar)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFont("Consolas", 10))
        self.text.setLineWrapMode(QTextEdit.NoWrap)

        layout.addWidget(self.text)

        for line in self.manager.get_logs():
            self._insert_raw(line)

        # Новые строки сюда НЕ подключаем: их уже пересылает
        # MainWindow.on_log (signal → on_log → logs_window.add_line).
        # Раньше здесь было второе подключение к signals.line — при
        # открытом окне логов каждая строка попадала в него дважды
        # (копия лога пользователя была «задвоена»).

    def _insert_raw(self, line):
        self.text.append(line)

    def add_line(self, source, text):
        self.text.append(f"[{source}] {text}")

        scrollbar = self.text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def copy_selected(self):
        cursor = self.text.textCursor()

        if cursor.hasSelection():
            QApplication.clipboard().setText(
                cursor.selectedText().replace("\u2029", "\n")
            )
        else:
            self.copy_all()

    def copy_all(self):
        QApplication.clipboard().setText(self.text.toPlainText())

    def closeEvent(self, event):
        event.accept()


# ============================================================
# APP
# ============================================================

class KuvionServerApp:
    def __init__(self):
        self.qt_app = QApplication(sys.argv)
        self.qt_app.setApplicationName(APP_NAME)
        self.qt_app.setQuitOnLastWindowClosed(False)
        self.qt_app.setWindowIcon(load_app_icon())

        self._ensure_single_instance()

        self.signals = LogSignals()
        self.manager = ProcessManager(self.signals)

        # Включаем автозапуск с Windows (при первом запуске — автоматически).
        self._ensure_autostart()

        self.app_icon = load_app_icon()

        self.tray = QSystemTrayIcon(self.qt_app)
        self.tray.setIcon(self.app_icon)
        self.tray.setToolTip(APP_NAME)

        self.window = MainWindow(self.manager, self.tray)

        self._build_tray_menu()

        self.tray.activated.connect(self.on_tray_activated)

        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        else:
            crash_log("Windows сообщает, что системный трей недоступен.")

        # показ окна: при автозапуске — сразу в трей
        if CLI_AUTORUN and SETTINGS["start_minimized"]:
            pass
        else:
            self.window.show()

        # автостарт сервера и туннеля
        if AUTOSTART_SERVER or AUTOSTART_CLOUDFLARE:
            QTimer.singleShot(800, self.manager.start_all)

    # --------------------------------------------------------
    # ОДИН ЭКЗЕМПЛЯР
    # --------------------------------------------------------

    def _ensure_single_instance(self):
        """Не даём запустить второй экземпляр Manager."""
        if not HAVE_QTNETWORK:
            return

        sock = QLocalSocket()
        sock.connectToServer(INSTANCE_KEY)
        if sock.waitForConnected(300):
            sock.disconnectFromServer()
            if CLI_AUTORUN:
                # Windows уже запустила копию (пользователь опередил
                # автозагрузку) — тихо выходим.
                sys.exit(0)
            QMessageBox.information(
                None,
                APP_NAME,
                "Kuvion Server Manager уже запущен.\n\n"
                "Посмотри в системный трей (возможно, стрелка рядом "
                "с часами).",
            )
            sys.exit(0)

        QLocalServer.removeServer(INSTANCE_KEY)
        self.instance_server = QLocalServer()
        self.instance_server.listen(INSTANCE_KEY)

    # --------------------------------------------------------
    # АВТОЗАПУСК
    # --------------------------------------------------------

    def _ensure_autostart(self):
        """При первом запуске включает автозапуск с Windows."""
        if is_windows() and not is_windows_autostart_enabled():
            enable_windows_autostart(True)

    # --------------------------------------------------------
    # ТРЕЙ
    # --------------------------------------------------------

    def _build_tray_menu(self):
        menu = QMenu()

        show_action = QAction("Показать окно", self.qt_app)
        show_action.triggered.connect(self.show_window)
        menu.addAction(show_action)

        menu.addSeparator()

        start_action = QAction("Запустить всё", self.qt_app)
        start_action.triggered.connect(self.manager.start_all)
        menu.addAction(start_action)

        stop_action = QAction("Остановить всё", self.qt_app)
        stop_action.triggered.connect(self.manager.stop_all)
        menu.addAction(stop_action)

        menu.addSeparator()

        site_action = QAction("Открыть сайт", self.qt_app)
        site_action.triggered.connect(lambda: webbrowser.open(SITE_URL))
        menu.addAction(site_action)

        quit_action = QAction("Выход", self.qt_app)
        quit_action.triggered.connect(self.quit)
        menu.addAction(quit_action)

        self.tray.setContextMenu(menu)

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.show_window()

    def show_window(self):
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    # --------------------------------------------------------
    # ЗАВЕРШЕНИЕ
    # --------------------------------------------------------

    def quit(self):
        self.window.real_close()


def main():
    # .pyw запускается без консоли: stderr (и любые необработанные
    # исключения в потоках) иначе теряются — пишем их в файл.
    try:
        stderr_path = BASE_DIR / "launcher-stderr.log"
        stderr_path.write_text(
            f"kuvion launcher stderr, запуск {time.strftime('%Y-%m-%d %H:%M:%S')}\n",
            encoding="utf-8",
        )
        sys.stderr = stderr_path.open("a", encoding="utf-8", buffering=1)

        import traceback

        def _thread_excepthook(args):
            text = traceback.format_exception(
                args.exc_type, args.exc_value, args.exc_traceback
            )
            text = "".join(text)
            sys.stderr.write(text)
            sys.stderr.flush()
            crash_log(text)

        threading.excepthook = _thread_excepthook
    except Exception:
        pass

    app = KuvionServerApp()
    sys.exit(app.qt_app.exec())


if __name__ == "__main__":
    main()
