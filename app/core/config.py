"""Kuvion API — конфигурация из переменных окружения / .env."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    player_priority: str = "alloha,kodik,anilibria,veoveo,collaps,videoseed,turbo,gencit"
    shikimori_app_name: str = "Kuvion"
    shikimori_base: str = "https://shikimori.io/api"   # .io и .one — одно и то же API
    anilibria_base: str = "https://aniliberty.top/api/v1"  # v3 (api.anilibria.tv) отключена (410)

    # --- Модули (ядро + расширения) ---
    modules: str = "auth,users,catalog,players,spaces,mylist,comments,collections,manga,plus"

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
