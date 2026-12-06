"""Kuvion API — конфигурация: .env + keys.json (один файл со всеми ключами).

Приоритет (что важнее): keys.json → переменные окружения / .env → дефолты.

keys.json лежит в корне репозитория (в git не попадает, см. .gitignore).
Принимаются ОБА формата (см. keys.example.json):

1) Старый api_keys.json со старой версии сайта — кладётся как есть, целиком:
    {
      "admin": {"password": "...", "secret": "..."},
      "kinopoisk_unofficial": {
        "site_keys": ["ключ1", "ключ2"],
        "builder_keys": ["ключ3"]
      },
      "poiskkino": {"site_keys": ["..."], "builder_keys": ["..."]},
      "tmdb": "...",
      "google": {"client_id": "...", "client_secret": "..."},
      "telegram": {"bot_token": "...", "chat_id": "..."}
    }

2) Плоский формат (все ключи верхнего уровня):
    {
      "kinopoisk": ["ключ1", "ключ2"],
      "kodik": "",
      "tmdb": "...",
      "github": "github_pat_...",
      "google_client_id": "",
      "google_client_secret": ""
    }
"""
import json
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent.parent  # корень kuvion-api
KEYS_FILE = ROOT / "keys.json"

# ключ в keys.json (плоский формат) → поле настроек (пустые значения игнорируются)
KEYS_MAP = {
    "kinopoisk": "kinopoisk_token",
    "kinopoisk_token": "kinopoisk_token",
    "kodik": "kodik_token",
    "kodik_token": "kodik_token",
    "tmdb": "tmdb_token",
    "tmdb_token": "tmdb_token",
    "tmdb_api_key": "tmdb_token",
    "github": "github_token",
    "github_token": "github_token",
    "google_client_id": "google_client_id",
    "google_client_secret": "google_client_secret",
    "admin_password": "admin_password",
    "admin_secret": "admin_secret",
    "poiskkino_token": "poiskkino_token",
    "telegram_bot_token": "telegram_bot_token",
    "telegram_chat_id": "telegram_chat_id",
}

# вложенный путь в старом api_keys.json → поле настроек
NESTED_KEYS_MAP = {
    ("admin", "password"): "admin_password",
    ("admin", "secret"): "admin_secret",
    ("kinopoisk_unofficial", "site_keys"): "kinopoisk_token",
    ("kinopoisk_unofficial", "builder_keys"): "kinopoisk_builder_token",
    ("poiskkino", "site_keys"): "poiskkino_token",
    ("poiskkino", "builder_keys"): "poiskkino_builder_token",
    ("telegram", "bot_token"): "telegram_bot_token",
    ("telegram", "chat_id"): "telegram_chat_id",
    ("google", "client_id"): "google_client_id",
    ("google", "client_secret"): "google_client_secret",
}


def _apply_nested_keys(data: dict, values: dict) -> None:
    """Разбирает вложенный формат старого api_keys.json."""
    for path, field in NESTED_KEYS_MAP.items():
        node: object = data
        for part in path:
            if not isinstance(node, dict):
                node = None
                break
            node = node.get(part)
        if node in (None, "", [], {}):
            continue
        if isinstance(node, list):  # site_keys: ["k1", "k2"] → "k1,k2"
            node = ",".join(str(v).strip() for v in node if str(v).strip())
            if not node:
                continue
        values[field] = str(node).strip()


def _apply_keys_json(values: dict) -> None:
    """Дописывает в values ключи из keys.json (если файл есть и читается).

    Поддерживает старый вложенный api_keys.json и новый плоский формат.
    """
    try:
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    _apply_nested_keys(data, values)
    for key, val in data.items():
        if isinstance(val, dict):
            continue  # вложенные секции — в _apply_nested_keys
        field = KEYS_MAP.get(str(key).strip().lower())
        if field is None or val in (None, "", []):
            continue
        if isinstance(val, list):  # kinopoisk: ["k1", "k2"] → "k1,k2"
            val = ",".join(str(v).strip() for v in val if str(v).strip())
            if not val:
                continue
        values[field] = str(val).strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- БД ---
    # Прод-режим: PostgreSQL (установленный или портативный, см. LOCAL_RUN.md;
    # docker-compose.yml удалён — Docker больше не нужен).
    # Для смоук-тестов используется SQLite: sqlite+aiosqlite:///./test.db (задаётся в тестах).
    database_url: str = "postgresql+asyncpg://kuvion:kuvion@localhost:5432/kuvion"

    # --- Безопасность ---
    secret_key: str = "dev-insecure-key-change-me"
    access_token_ttl_min: int = 120
    refresh_token_ttl_days: int = 30

    # --- Сервер ---
    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: str = "https://kuvion.github.io"
    root_path: str = ""  # если API за префиксом прокси

    # --- Google OAuth ---
    google_client_id: str = ""
    google_client_secret: str = ""
    public_api_url: str = ""  # внешний адрес API (туннель) — для OAuth redirect_uri

    # --- GitHub (публикация api-url.json) ---
    github_token: str = ""
    frontend_repo: str = "Kuvion/kuvion.github.io"
    frontend_branch: str = "main"

    # --- Cloudflare Tunnel ---
    cloudflared_path: str = ""

    # --- Провайдеры ---
    kodik_token: str = ""            # пусто → публичный токен добывается автоматически
    kodik_base: str = "https://kodik-api.com"
    kodik_proxy: str = ""            # например http://127.0.0.1:7890, если kodik-api недоступен напрямую
    kinopoisk_token: str = ""        # один или несколько ключей через запятую (пул с ротацией)
    tmdb_token: str = ""             # TMDB (v3 api_key) — главная страница и наполнение каталога
    tmdb_base: str = "https://api.themoviedb.org/3"
    tmdb_language: str = "ru-RU"      # язык карточек TMDB
    tmdb_proxy: str = ""             # например http://127.0.0.1:7890, если TMDB недоступен напрямую
    player_priority: str = "alloha,kodik,anilibria,veoveo,collaps,videoseed,turbo,gencit"
    shikimori_app_name: str = "Kuvion"
    shikimori_base: str = "https://shikimori.io/api"   # .io и .one — одно и то же API
    anilibria_base: str = "https://aniliberty.top/api/v1"  # v3 (api.anilibria.tv) отключена (410)

    # --- Kinobox: агрегатор встроенных плееров (не плеер!) ---
    # GET {kinobox_base}/api/players?kinopoisk=<id> отдаёт список плееров
    # (Alloha, Veoveo, Turbo, Collaps, ...) — каждый встраивается своим iframe.
    kinobox_enabled: bool = True
    kinobox_base: str = "https://fbphdplay.top"
    kinobox_cache_ttl: int = 1800    # кэш списка плееров, сек

    # --- из старого api_keys.json (парсятся сразу, используются по мере
    # подключения модулей: админка/сборщик каталога, poiskkino, уведомления) ---
    admin_password: str = ""          # вход в админку (модуль admin — на очереди)
    admin_secret: str = ""            # подпись сессии админки
    kinopoisk_builder_token: str = "" # отдельные ключи сборщика каталога
    poiskkino_token: str = ""         # провайдер poiskkino (подключим позже)
    poiskkino_builder_token: str = ""
    telegram_bot_token: str = ""      # уведомления (подключим позже)
    telegram_chat_id: str = ""

    # --- Модули (ядро + расширения) ---
    modules: str = "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus"

    def __init__(self, **values):
        # keys.json перекрывает переменные окружения/.env — один файл
        # со всеми ключами, как на старой версии сайта
        _apply_keys_json(values)
        super().__init__(**values)

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def module_list(self) -> list[str]:
        return [m.strip() for m in self.modules.split(",") if m.strip() and m.strip() != "none"]

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgres")

    @property
    def kinopoisk_keys(self) -> list[str]:
        return [k.strip() for k in self.kinopoisk_token.split(",") if k.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
