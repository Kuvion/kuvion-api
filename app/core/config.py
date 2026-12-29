"""Kuvion API — конфигурация: .env + файлы ключей.

Приоритет (что важнее): keys.json → api_keys.json → переменные окружения /
.env → дефолты.

Оба файла лежат в корне репозитория (в git не попадают, см. .gitignore):
  • keys.json     — новый формат, см. keys.example.json:
      {"kinopoisk": ["ключ1", "ключ2"], "kodik": "", "tmdb": "...", ...}
  • api_keys.json — СТАРЫЙ формат old-version-backend: файл со всеми
      ключами можно просто скопировать со старого сайта:
      {"kinopoisk_unofficial": {"site_keys": [...], "builder_keys": [...]},
       "poiskkino": {"site_keys": [...], "builder_keys": [...]},
       "tmdb": "...", "google": {"client_id": "...", "client_secret": "..."},
       "admin": {...}, "telegram": {...}, "limits": {...}}
      Пулы ключей как на старой версии: site_keys — сайт (поиск, карточки),
      builder_keys — отдельный пул сборщика каталога (не ест лимиты сайта;
      на новом бекенде используется как аварийный фолбэк, когда site-ключи
      исчерпаны). admin.password = пароль старой админки — становится ключом
      панели ADMIN_KEY (логин в панель: любой, пароль — этот). telegram/limits
      игнорируются.
"""
import json
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent.parent  # корень kuvion-api


def _keys_file() -> Path:
    """keys.json (новый формат) — путь можно переопределить KEYS_FILE."""
    return Path(os.getenv("KEYS_FILE") or ROOT / "keys.json")


def _legacy_keys_file() -> Path:
    """api_keys.json (старый формат) — как на old-version-backend."""
    return Path(os.getenv("API_KEYS_FILE") or ROOT / "api_keys.json")

# ключ в keys.json → поле настроек (пустые значения игнорируются).
# Значение-словарь {site:[…], builder:[…]} — пулы, как в api_keys.json
# (так панель управления дописывает ключи в оба пула, см. app/modules/panel.py).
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
    "admin_key": "admin_key",
    "google_client_id": "google_client_id",
    "google_client_secret": "google_client_secret",
}

# словарь-ключ keys.json → (поле site-пула, поле builder-пула)
KEYS_POOLS_MAP = {
    "kinopoisk": ("kinopoisk_token", "kinopoisk_builder_token"),
    "kinopoisk_unofficial": ("kinopoisk_token", "kinopoisk_builder_token"),
    "poiskkino": ("poiskkino_token", "poiskkino_builder_token"),
}


def _read_json_keys(path: Path) -> dict:
    """Прочитать JSON-файл ключей; пустой dict при отсутствии/ошибке."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _flat_keys(data: dict) -> dict:
    """keys.json (плоский или с пулами) → поля настроек.

    Поддерживаемые значения:
      • строка/список — как раньше (список → «k1,k2»);
      • словарь {site:[…], builder:[…]} — пулы: site идёт в основное поле,
        builder — в соответствующее builder-поле (дописывается к строке).
    """
    out: dict[str, str] = {}
    for key, val in data.items():
        k = str(key).strip().lower()
        pools = KEYS_POOLS_MAP.get(k)
        if isinstance(val, dict) and pools:
            site_field, builder_field = pools
            site_join = ",".join(str(v).strip() for v in (val.get("site") or []) if str(v).strip())
            bld_join = ",".join(str(v).strip() for v in (val.get("builder") or []) if str(v).strip())
            if site_join:
                out[site_field] = site_join
            if bld_join:
                out[builder_field] = bld_join
            continue
        field = KEYS_MAP.get(k)
        if field is None or val in (None, "", []):
            continue
        if isinstance(val, list):  # kinopoisk: ["k1", "k2"] → "k1,k2"
            val = ",".join(str(v).strip() for v in val if str(v).strip())
            if not val:
                continue
        out[field] = str(val).strip()
    return out


def _legacy_keys(data: dict) -> dict:
    """Старый формат api_keys.json (old-version-backend) → поля настроек.

    См. _readme в самом файле: site_keys использует сайт, builder_keys —
    отдельные ключи сборщика каталога, чтобы сборка не ела лимиты сайта.
    Поля admin/telegram/limits новому бекенду не нужны — игнорируются.
    """
    out: dict[str, str] = {}

    def join(values) -> str:
        return ",".join(str(v).strip() for v in (values or []) if str(v).strip())

    ku = data.get("kinopoisk_unofficial") or {}
    if not isinstance(ku, dict):
        ku = {}
    if join(ku.get("site_keys")):
        out["kinopoisk_token"] = join(ku.get("site_keys"))
    if join(ku.get("builder_keys")):
        out["kinopoisk_builder_token"] = join(ku.get("builder_keys"))

    po = data.get("poiskkino") or {}
    if not isinstance(po, dict):
        po = {}
    if join(po.get("site_keys")):
        out["poiskkino_token"] = join(po.get("site_keys"))
    if join(po.get("builder_keys")):
        out["poiskkino_builder_token"] = join(po.get("builder_keys"))

    if data.get("tmdb"):
        out["tmdb_token"] = str(data["tmdb"]).strip()

    # Пароль старой админки (admin.password) → ключ панели ADMIN_KEY:
    # владелец входит в новую панель тем же паролем, что и на старом сайте.
    admin = data.get("admin") or {}
    if isinstance(admin, dict) and str(admin.get("password") or "").strip():
        out["admin_key"] = str(admin["password"]).strip()

    google = data.get("google") or {}
    if isinstance(google, dict):
        if google.get("client_id"):
            out["google_client_id"] = str(google["client_id"]).strip()
        if google.get("client_secret"):
            out["google_client_secret"] = str(google["client_secret"]).strip()

    return out


def _apply_keys_json(values: dict) -> None:
    """Дописывает в values ключи из файлов: сначала api_keys.json (старый
    формат), затем keys.json (новый формат важнее), оба — поверх env/.env."""
    legacy = _legacy_keys(_read_json_keys(_legacy_keys_file()))
    flat = _flat_keys(_read_json_keys(_keys_file()))
    values.update(legacy)
    values.update(flat)


class Settings(BaseSettings):
    # .env ищем в КОРНЕ репозитория kuvion-api (а не в текущем каталоге
    # запуска): тогда ADMIN_KEY/DATABASE_URL подхватываются одинаково и из
    # start-kuvion.cmd, и из launcher.pyw, и при запуске из другой папки.
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore")

    # --- БД ---
    # Прод-режим: PostgreSQL (docker-compose.yml поднимает kuvion:kuvion@localhost:5432/kuvion).
    # Для смоук-тестов используется SQLite: sqlite+aiosqlite:///./test.db (задаётся в тестах).
    database_url: str = "postgresql+asyncpg://kuvion:kuvion@localhost:5432/kuvion"

    # --- Безопасность ---
    secret_key: str = "dev-insecure-key-change-me"
    access_token_ttl_min: int = 120
    refresh_token_ttl_days: int = 30
    # Ключ админ-панели (/admin): запросы к /api/v1/admin/* принимаются
    # с заголовком X-Admin-Key. Пусто — панель пускает только владельцев
    # сайта-аккаунта с ролью admin (Bearer-токен после входа).
    admin_key: str = ""

    # --- Сервер ---
    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: str = "https://kuvion.github.io"
    root_path: str = ""  # если API за префиксом прокси
    # Локальные адреса для админ-панели (репозиторий Kuvion/admin): панель
    # открывается с ПК как файл (Origin: null) или с localhost-сервера —
    # разрешаем их всегда, иначе «панель не подключается» из-за CORS.
    cors_local: bool = True

    # --- Google OAuth ---
    google_client_id: str = ""
    google_client_secret: str = ""
    # Стабильный redirect_uri (как на старой версии): туннель trycloudflare
    # меняет адрес при каждом запуске — такой URI в Google Console не
    # зарегистрировать. Поэтому колбэк всегда живёт на GitHub Pages
    # (404.html перехватывает /api/auth/google/callback и пересылает код
    # бэкенду, адрес бэкенда узнаёт из api-url.json как сам сайт).
    google_redirect_uri: str = "https://kuvion.github.io/api/auth/google/callback"
    public_api_url: str = ""  # внешний адрес API (туннель) — справочно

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
    kinopoisk_token: str = ""        # site-ключи через запятую (пул с ротацией): поиск и карточки
    kinopoisk_builder_token: str = ""  # builder-ключи (api_keys.json): аварийный фолбэк поиска
    poiskkino_token: str = ""        # poiskkino (api_keys.json) — зарезервировано
    poiskkino_builder_token: str = ""  # poiskkino builder — зарезервировано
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

    # --- Полноценный поиск (Kinopoisk Unofficial) ---
    # Внешний поиск + запись новых тайтлов в БД (как search/global старой
    # версии). Ключи: kinopoisk_unofficial.site_keys из api_keys.json /
    # keys.json / KINOPOISK_TOKEN. Без ключей поиск молча работает по БД.
    search_external: bool = True
    search_external_min_len: int = 2     # минимальная длина запроса для внешнего поиска
    search_external_timeout: float = 6.0  # сек: сколько ждём Кинопоиск в запросе поиска
    kp_search_cache_ttl_min: int = 720    # кэш сырой выдачи поиска, мин (12 ч)
    kp_search_empty_ttl_min: int = 20     # «пустой ответ» кэшируем короче
    kp_enrich_titles: bool = True         # фоновый добор полных карточек новых тайтлов

    # --- Карточка тайтла из Кинопоиска: кадры/актёры/хронология ---
    # Ленивый сбор при открытии страницы (как kp-details старой версии):
    # кадры (images), актёры (staff → persons/roles, открываются страницы
    # актёров), приквелы/сиквелы (sequels_and_prequels → хронология, сами
    # тайтлы пишутся в каталог). Всё сохраняется в БД: повторные заходы
    # бесплатны, пустые ответы помнятся kp_extras_retry_days.
    kp_extras_enabled: bool = True
    kp_extras_timeout: float = 8.0       # сек на каждый запрос сбора
    # Бюджет ожидания сбора на странице тайтла/актёра: холодный Кинопоиск
    # (таймауты зеркал) не должен держать открытие страницы. Не успели за
    # бюджет — страница отдаётся сразу с тем, что есть (hero, факты,
    # постер), а кадры/хронологию/похожее/актёров страница тайтла добирает
    # сама повторными запросами по флагу extrasPending (скелетоны секций
    # дорисовываются на лету — как в старой версии сайта). 0 — ждать до
    # конца, как раньше.
    kp_extras_page_budget: float = 0.8
    kp_extras_retry_days: int = 14       # через сколько переспрашивать «пусто»
    kp_extras_stills_max: int = 12       # кадров в ленте «Кадры»
    kp_extras_cast_max: int = 50         # актёров в persons/roles
    # Типы изображений Кинопоиска для «Кадров» — по порядку, пока не
    # найдётся непустой: у части тайтлов нет STILL-кадров, но есть обои;
    # у части ключей не отмечен метод «Изображения» — тогда все типы
    # мягко отвечают пусто (кадров не будет, пока галочка не включена
    # на kinopoiskapiunofficial.tech).
    kp_extras_stills_types: str = "STILL,WALLPAPER,SHOOTING"
    kp_extras_stills_retry_days: int = 3  # «пустые» кадры перепроверяем чаще
    kp_similars_max: int = 12             # «Похожее» с Кинопоиска (similars)

    # --- Кэш готовых сборок (таблица cache_entries) ---
    # Главная: собирается редко, раздаётся из сохранённого пула —
    # «раз в сутки», как просили; окно протухания (stale-while-revalidate):
    # старую отдаём сразу, пересборка идёт в фоне.
    home_cache_ttl_min: int = 1440       # свежесть главной, мин (1440 = сутки)
    home_cache_stale_days: int = 7       # до скольки дней отдаём старую
    # Главная из TMDB (механизм _rebuild_home_cache старой версии): ряды —
    # тренды/популярное/топы/новинки TMDB, из них остаются только тайтлы с
    # ID Кинопоиска. БД-first мост (по tmdb/imdb/kp из каталога) + бюджет
    # поиска КП по imdb + негативный кэш «нет на КП» бережёт квоту КП.
    home_tmdb_enabled: bool = True       # False — ряды только из каталога
    home_fetch_limit: int = 24           # кандидатов с запасом (после отбора ~12)
    home_row_limit: int = 12             # карточек в ряду
    home_kp_lookups: int = 24            # поисков КП по imdb за пересборку (бюджет)
    home_kp_neg_ttl_days: int = 7        # «нет на Кинопоиске» помним, дней
    # Hero «Сейчас в тренде»: большому слайду нужен широкий кадр (~16:9),
    # а не квадратная обложка и не растянутый постер (см. hero_wide):
    # обои/кадры Кинопоиска + замер соотношения по лёгким превью CDN.
    hero_wide_enabled: bool = True       # False — hero как раньше (t.wide)
    hero_wide_candidates: int = 12       # верх «В тренде», кому добираем кадры
    hero_wide_fetch_max: int = 8         # запросов обоев КП за пересборку
    hero_wide_probe_max: int = 16        # замеров превью CDN за пересборку
    hero_wide_ratio_min: float = 1.35    # «широкий»: кадры 1.4+ проходят, квадрат/постер — нет
    # Расписание AniLiberty (неделя Пн–Вс). Раньше кэш жил 30 минут и
    # первый запрос после протухания ждал обращения к AniLiberty —
    # страница расписания подолгу стояла пустой. Теперь неделю раз в
    # schedule_sync_hours обновляет фоновая задача (schedule_sync_loop),
    # а пользовательские запросы всегда получают сохранённые данные из
    # БД мгновенно. anilibria_cache_ttl_min/anilibria_cache_stale_min
    # больше не используются (оставлены для совместимости старых .env).
    schedule_sync_hours: int = 24      # как часто фон опрашивает AniLiberty
    schedule_stale_days: int = 7       # до скольки дней отдаём старую (SWR)
    # «Продолжить просмотр»: сколько тайтлов на пользователя храним.
    # При переполнении самые старые вытесняются (новые всегда важнее).
    watch_history_max: int = 30

    # --- Модули (ядро + расширения) ---
    # admin — панель управления (/admin) для внутренних данных
    modules: str = ("auth,users,catalog,players,spaces,mylist,history,"
                    "comments,collections,manga,plus,admin")

    def __init__(self, **values):
        # файлы ключей перекрывают переменные окружения/.env — один файл
        # со всеми ключами, как на старой версии сайта
        _apply_keys_json(values)
        super().__init__(**values)

    @property
    def cors_list(self) -> list[str]:
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        if self.cors_local and "null" not in origins:
            origins.append("null")  # страницы, открытые как файл (file://)
        return origins

    @property
    def module_list(self) -> list[str]:
        return [m.strip() for m in self.modules.split(",") if m.strip() and m.strip() != "none"]

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgres")

    @property
    def kinopoisk_keys(self) -> list[str]:
        """Site-ключи Кинопоиска (пул сайта, как site_keys старой версии)."""
        return [k.strip() for k in self.kinopoisk_token.split(",") if k.strip()]

    @property
    def kinopoisk_builder_keys(self) -> list[str]:
        """Builder-ключи Кинопоиска (отдельный пул сборщика каталога)."""
        return [k.strip() for k in self.kinopoisk_builder_token.split(",") if k.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
