"""keys.json: старый api_keys.json (вложенный формат) и новый плоский формат."""
import json

import pytest

from app.core.config import KEYS_FILE, Settings, _apply_keys_json

# структура 1:1 как старый api_keys.json со старой версии сайта
# (значения заменены на тестовые)
OLD_STYLE_KEYS = {
    "_readme": ["Единственное место с ключами. Добавь 'api_keys.json' в .gitignore!"],
    "admin": {
        "password": "admin-pass-123",
        "secret": "long-random-secret",
    },
    "kinopoisk_unofficial": {
        "site_keys": ["kp-key-1", "kp-key-2"],
        "builder_keys": ["kp-key-3", "kp-key-4", "kp-key-5"],
    },
    "poiskkino": {
        "site_keys": ["pk-key-1"],
        "builder_keys": ["pk-key-2"],
    },
    "tmdb": "tmdb-key-1",
    "limits": {"api1_daily": 500, "api2_daily": 200},
    "telegram": {"bot_token": "tg-token", "chat_id": "1092"},
    "google": {
        "client_id": "google-client-id.apps.googleusercontent.com",
        "client_secret": "GOCSPX-secret",
    },
}


def test_old_api_keys_json(tmp_path, monkeypatch):
    """Старый файл кладётся в корень как есть — все ключи подхватываются."""
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps(OLD_STYLE_KEYS, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("app.core.config.KEYS_FILE", keys)

    s = Settings(_env_file=None)
    assert s.kinopoisk_token == "kp-key-1,kp-key-2"
    assert s.kinopoisk_keys == ["kp-key-1", "kp-key-2"]
    assert s.kinopoisk_builder_token == "kp-key-3,kp-key-4,kp-key-5"
    assert s.poiskkino_token == "pk-key-1"
    assert s.poiskkino_builder_token == "pk-key-2"
    assert s.tmdb_token == "tmdb-key-1"
    assert s.admin_password == "admin-pass-123"
    assert s.admin_secret == "long-random-secret"
    assert s.telegram_bot_token == "tg-token"
    assert s.telegram_chat_id == "1092"
    assert s.google_client_id == "google-client-id.apps.googleusercontent.com"
    assert s.google_client_secret == "GOCSPX-secret"


def test_flat_keys_json(tmp_path, monkeypatch):
    """Плоский формат — как раньше."""
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({
        "kinopoisk": ["kp-key-1", "kp-key-2"],
        "tmdb": "tmdb-key-1",
        "github": "github_pat_x",
        "google_client_id": "id",
        "google_client_secret": "secret",
    }), encoding="utf-8")
    monkeypatch.setattr("app.core.config.KEYS_FILE", keys)

    s = Settings(_env_file=None)
    assert s.kinopoisk_token == "kp-key-1,kp-key-2"
    assert s.tmdb_token == "tmdb-key-1"
    assert s.github_token == "github_pat_x"
    assert s.google_client_id == "id"
    assert s.google_client_secret == "secret"


def test_no_keys_file(tmp_path, monkeypatch):
    """Файла нет — настройки не трогаются."""
    monkeypatch.setattr("app.core.config.KEYS_FILE", tmp_path / "nope.json")
    s = Settings(_env_file=None)
    assert s.kinopoisk_token == ""
    assert s.admin_password == ""


def test_broken_keys_file(tmp_path, monkeypatch):
    """Битый JSON — молча игнорируется (сервер стартует на дефолтах)."""
    keys = tmp_path / "keys.json"
    keys.write_text("{ не json", encoding="utf-8")
    monkeypatch.setattr("app.core.config.KEYS_FILE", keys)
    s = Settings(_env_file=None)
    assert s.kinopoisk_token == ""
