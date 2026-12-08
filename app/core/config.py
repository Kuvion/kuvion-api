"""Kuvion API — конфигурация: .env + keys.json (один файл со всеми ключами).

Приоритет (что важнее): keys.json → переменные окружения / .env → дефолты.

keys.json лежит в корне репозитория (в git не попадает, см. .gitignore).
Формат — см. keys.example.json:
    {
      "kinopoisk": ["ключ1", "ключ2"],
      "kodik": "",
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

# ключ в keys.json → поле настроек (пустые значения игнорируются)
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
}


def _apply_keys_json(values: dict) -> None:
    """Дописывает в values ключи из keys.json (если файл есть и читается)."""
    try:
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for key, val in data.items():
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
    # Прод-режим: PostgreSQL (docker-compose.yml поднимает kuvion:kuvion@localhost:5432/kuvion).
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
    # fbcdnplayer.com — рабочее зеркало агрегатора (его использует
    # kinokino.red), доступное из РФ без VPN. Прежний основной домен
    # fbphdplay.top у части провайдеров РФ заблокирован (именно из-за
    # него плееры пропадали без VPN), api.kinobox.tv и kinobox.tube
    # периодически молчат. Домены агрегатора регулярно ротируются —
    # при «плееров нет» поправьте список в .env (KINOBOX_BASE/MIRRORS).
    kinobox_base: str = "https://fbcdnplayer.com"
    kinobox_cache_ttl: int = 1800    # кэш списка плееров, сек
    # Дополнительные зеркала API Kinobox через запятую — опрашиваются
    # параллельно, побеждает первый непустой ответ (последнее удачное
    # запоминается и пробуется первым). Нужно, когда основной домен
    # недоступен с сети сервера без VPN/WARP: плееры всё равно
    # приходят с другого зеркала.
    kinobox_mirrors: str = ("https://fbphdplay.top,https://kinobox.in,"
                            "https://api.kinobox.tv,https://kinobox.tube")
    # Если ВСЕ зеркала недоступны с сети сервера (жёсткий гео-блок) —
    # рабочий HTTP-прокси, как у Kodik/TMDB:
    kinobox_proxy: str = ""          # например http://127.0.0.1:7890

    # --- Кэш готовых сборок (таблица cache_entries) ---
    # Главная: собирается редко, раздаётся из сохранённого пула —
    # «раз в сутки», как просили; окно протухания (stale-while-revalidate):
    # старую отдаём сразу, пересборка идёт в фоне.
    home_cache_ttl_min: int = 1440       # свежесть главной, мин (1440 = сутки)
    home_cache_stale_days: int = 7       # до скольки дней отдаём старую
    # Расписание AniLiberty (неделя Пн–Вс): серия выходит раз в день,
    # получаса достаточно; при недоступности API отдаём старое до 6 часов.
    anilibria_cache_ttl_min: int = 30
    anilibria_cache_stale_min: int = 360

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
