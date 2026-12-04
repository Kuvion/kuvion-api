#!/usr/bin/env python3
"""Применяет правку v2.1 к launcher.pyw (идемпотентно).

Что делает: туннель Cloudflare стартует ТОЛЬКО когда бэкенд поднялся и
занял порт — раньше туннель запускался сразу и адрес публиковался до
готовности бэкенда (первая подготовка .venv может занять минуты):
сайт уходил в демо-фолбэк, а лог тонул в ERR "connection refused".

Запуск: python3 tools/launcher_fix_v21.py <корень репозитория>
"""
import sys
from pathlib import Path

FIX_MARKER = "_wait_server_then_tunnel"

INIT_OLD = """        self.log_history = deque(maxlen=MAX_LOG_LINES)
        self.log_lock = threading.Lock()
        self._bootstrapping = False
"""
INIT_NEW = """        self.log_history = deque(maxlen=MAX_LOG_LINES)
        self.log_lock = threading.Lock()
        self._bootstrapping = False
        # True, когда фоновый поток уже ждёт готовности бэкенда,
        # чтобы поднять туннель (защита от дублей)
        self._tunnel_pending = False
"""

START_OLD = """        if not self.server_running():
            self.log(
                "WARNING",
                "Kuvion API не запущен. Сначала запускаю его."
            )
            self.start_server()
            time.sleep(1)
"""
START_NEW = """        if not self.server_running():
            # Туннель поднимаем ТОЛЬКО когда бэкенд уже отвечает.
            # Раньше туннель стартовал сразу и адрес публиковался до
            # готовности бэкенда (а первая подготовка .venv может
            # занять минуты) — сайт уходил в демо-фолбэк, а лог тонул
            # в ERR "connection refused" от cloudflared.
            if self._tunnel_pending:
                self.log(
                    "LAUNCHER",
                    "Уже жду готовности Kuvion API — туннель стартует сам.",
                )
                return
            self._tunnel_pending = True
            self.log(
                "LAUNCHER",
                "Сначала поднимаю Kuvion API — туннель стартует, "
                "когда бэкенд будет готов.",
            )
            self.start_server()
            threading.Thread(
                target=self._wait_server_then_tunnel, daemon=True
            ).start()
            return
"""

METHOD_OLD = """    def _delayed_restart_cloudflare(self):
        time.sleep(RECOVER_DELAY)
        if (
            not self.cloudflare_manual_stop
            and not self.cloudflare_running()
        ):
            self.start_cloudflare()

    def stop_cloudflare(self):
"""
METHOD_NEW = """    def _delayed_restart_cloudflare(self):
        time.sleep(RECOVER_DELAY)
        if (
            not self.cloudflare_manual_stop
            and not self.cloudflare_running()
        ):
            self.start_cloudflare()

    def _wait_server_then_tunnel(self, timeout: float = 240.0):
        """Ждёт готовности бэкенда (процесс жив + порт слушает),
        затем поднимает туннель.

        Вызывается в фоне: подготовка .venv/БД при первом запуске
        может занять несколько минут, и GUI не должно блокироваться.
        """
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                if self.cloudflare_manual_stop:
                    return
                if (
                    self.server_running()
                    and port_busy(SERVER_HOST, SERVER_PORT)
                ):
                    time.sleep(1.0)   # секунда uvicorn-у на полный старт
                    if self.cloudflare_manual_stop:
                        return
                    self.log(
                        "LAUNCHER",
                        "Бэкенд готов — поднимаю Cloudflare Tunnel.",
                    )
                    self.start_cloudflare()
                    return
                time.sleep(1.0)
            self.log(
                "ERROR",
                "Бэкенд не поднялся за 4 минуты — туннель не запущен. "
                "Подробности в логах (кнопка «Открыть логи»).",
            )
            self.signals.error.emit(
                "Бэкенд не поднялся — туннель не запущен.\\n\\n"
                "Подробности — в логах (кнопка «Открыть логи»)."
            )
        finally:
            self._tunnel_pending = False

    def stop_cloudflare(self):
"""

PAIRS = [
    ("__init__: флаг _tunnel_pending", INIT_OLD, INIT_NEW),
    ("start_cloudflare: отложенный туннель", START_OLD, START_NEW),
    ("метод _wait_server_then_tunnel", METHOD_OLD, METHOD_NEW),
]


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    target = root / "launcher.pyw"
    text = target.read_text(encoding="utf-8")

    if FIX_MARKER in text and "_tunnel_pending" in text:
        print("OK launcher.pyw: правка v2.1 уже применена")
        return

    import ast
    for what, old, new in PAIRS:
        if old not in text:
            print(f"!! {what}: не найден якорь — отмена")
            sys.exit(1)
        if new in text:
            print(f"-- {what}: уже на месте")
            continue
        text = text.replace(old, new, 1)
        print(f"OK {what}")

    ast.parse(text)  # итог должен быть валидным Python
    target.write_text(text, encoding="utf-8")
    print("OK launcher.pyw: туннель теперь стартует после готовности бэкенда")


if __name__ == "__main__":
    main()
