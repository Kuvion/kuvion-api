# Kuvion API — бэкенд каталога фильмов, сериалов, аниме и манги

Python-бэкенд для фронтенда [kuvion.github.io](https://github.com/Kuvion/kuvion.github.io):
PostgreSQL-каталог, склейка ID между источниками (Кинопоиск / Shikimori /
Kodik / Anilibria), плееры, аккаунты, «Мой список», комментарии и подборки.

## Стек

- **Python 3.11+**, FastAPI, SQLAlchemy 2 (async), httpx
- **PostgreSQL 16** — основная БД (SQLite — только для тестов)
- JWT (access + refresh), bcrypt (+ проверка старых паролей при входе)
- pytest: логика, провайдеры, импортёр, полный smoke API — все тесты
  идут на SQLite без внешних сервисов

## Механизмы каталога (перенос старой версии)

- **Полноценный поиск** — Kinopoisk Unofficial (search-by-keyword, опечатки
  через триграммы) + **запись новых тайтлов в БД** (slug `kp:<id>`, плееры
  сразу работают); кэш выдачи 12 ч, фоновый добор полных карточек.
- **Карточка тайтла из Кинопоиска** — кадры, актёры (с страницами актёров:
  факты, рост, дата рождения) и хронология приквелов/сиквелов; собирается
  лениво при первом открытии и хранится в БД (`KP_EXTRAS_ENABLED`).
- **Главная через TMDB** — ряды-кандидаты TMDB, отбор «есть ли тайтл на
  Кинопоиске» (БД-first мост + бюджет поиска КП + негативный кэш), найденное
  пишется в каталог (`HOME_TMDB_ENABLED`); аниме-ряд — из каталога.

## Быстрый старт (Windows / Linux)

### 1. PostgreSQL

Docker не обязателен: нужен любой PostgreSQL 16 на `localhost:5432`.
Два взаимозаменяемых варианта — строка подключения одна и та же.

**Вариант A — без Docker (основной).** Установите PostgreSQL 16 обычным
установщиком с postgresql.org (страница Download → Windows x86-64, пароль
суперпользователя придумайте при установке, порт 5432 по умолчанию). Затем
создайте пользователя и базу:

```bat
"C:\Program Files\PostgreSQL\16\bin\psql" -U postgres -c "CREATE USER kuvion WITH PASSWORD 'kuvion';"
"C:\Program Files\PostgreSQL\16\bin\psql" -U postgres -c "CREATE DATABASE kuvion OWNER kuvion;"
```

**Вариант B — Docker (по желанию).** `docker compose up -d` поднимет тот же
PostgreSQL 16 на `localhost:5432` (база `kuvion`, пользователь `kuvion` /
пароль `kuvion`). Наличие docker-compose.yml в репозитории не требует
устанавливать Docker — это просто опция.

**Вариант C — портативный PostgreSQL, без установки.** Бинарники PostgreSQL 16
распаковываются в `local\pgsql16` (папка в `.gitignore`), данные — в
`local\pgdata`, порт **5433**. Ни установщика, ни прав администратора не нужно;
`launcher.pyw` и `start-kuvion.cmd` поднимают такой кластер сами.
Подробности — в `LOCAL_RUN.md`.

**Переезд с Docker на обычный PostgreSQL** (если данные уже в docker-томе,
а Docker вы хотите удалить) — выгрузите их ДО удаления Docker, иначе данные
из тома будет уже не достать:

```bat
docker exec kuvion-postgres pg_dump -U kuvion -d kuvion -Fc -f dump.pgdump
docker cp kuvion-postgres:/dump.pgdump dump.pgdump
:: создать пользователя и базу (Вариант A выше), затем:
"C:\Program Files\PostgreSQL\16\bin\pg_restore" -U postgres -d kuvion --clean --if-exists --no-owner dump.pgdump
```

Альтернатива — не переносить дамп, а заново прогнать импорт старой базы
(раздел ниже) в чистый PostgreSQL.

### 2. Зависимости и конфиг

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Минимум для старта: `DATABASE_URL` и `SECRET_KEY`. Ключи Kinopoisk — по
желанию (пул через запятую), **токен Kodik не нужен** — добывается
автоматически, Shikimori работает без ключей.

### 3. Запуск

```bat
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Таблицы создаются автоматически при старте. Документация Swagger:
`http://127.0.0.1:8000/api/docs`.

Без консоли и в один клик — графический `launcher.pyw` (Windows): сам
создаёт `.env` и `.venv`, поднимает базу (включая портативный PostgreSQL),
запускает сервер и туннель, публикует адрес; живёт в системном трее.

Постоянно, с публичным URL (Cloudflare quick-tunnel) и авто-публикацией
адреса в `api-url.json` репозитория фронта:

```bat
.venv\Scripts\python scripts\launcher.py
```

Нужен `cloudflared` в PATH и `GITHUB_TOKEN` в `.env` (право записи в
репозиторий фронта). Лаунчер перезапускает туннель при падении и обновляет
`api-url.json`.

## Админ-панель (/admin)

Одностраничная панель управления внутренними данными — открывается по
адресу API: `http://127.0.0.1:8000/admin` или `https://<туннель>.trycloudflare.com/admin`.

**Подключение.** В поле «API-адрес»:

- панель открыта по адресу самого API (например `…trycloudflare.com/admin`)
  — оставьте поле **пустым**;
- файл `app/admin/index.html` открыт локально с ПК — укажите
  `http://127.0.0.1:8000` (локальный запуск) или адрес туннеля из
  `api-url.json` (`https://…trycloudflare.com`).

**Ключ** — значение `ADMIN_KEY` из `.env` (или `admin_key` из `keys.json`).
Со старым `api_keys.json` ключ берётся из секции `admin → password` —
пароль старой админки работает без изменений. Без ключа панель пускает
аккаунт сайта с ролью admin (роль выдаётся в панели: Пользователи → Роль).

**Возможности:** сводка (счётчики, состояние кэша, ключи провайдеров);
тайтлы — поиск/правка всех полей карточки (кадры, жанры, страны, рейтинги),
создание вручную, удаление, ручная досборка Кинопоиска; персоны;
пользователи (роль/бан/plus); комментарии и подборки (модерация);
пересборка и сброс кэша главной. API — `/api/v1/admin/*` (Swagger: /api/docs).

## Панель владельца (репозиторий Kuvion/admin)

Полноценная панель с 18 разделами (обзор с графиками, пользователи, каталог,
манга, персоны, подборки, комментарии, жалобы, рассылки, Kuvion+, расписание,
сборщик, ключи API, доступ, настройки, журнал, бэкапы) — отдельный репозиторий
[Kuvion/admin](https://github.com/Kuvion/admin). Боевой слой её API живёт
в этом бэкенде: модуль `app/modules/panel.py`, маршруты **`/api/admin/*`**
(без `/v1`), см. `tests/test_panel.py`.

**Как подключить панель к бэкенду:**

1. Запусти бэкенд (`start-kuvion.cmd` / `launcher.pyw`).
2. Открой панель на ПК: `admin/index.html` двойным кликом (file://) или
   с любого локального сервера.
3. На экране входа нажми **«Режим подключения»** (внизу слева):
   - **Режим**: «Боевой — реальный API»;
   - **Адрес API**: `http://127.0.0.1:8000` (или адрес туннеля из
     `api-url.json`, если бэкенд не на этом ПК);
   - Сохранить.
4. Войди. **Логин** — любой (например `admin`), **пароль** — значение
   `ADMIN_KEY` из `.env` / `admin_key` из `keys.json` / `admin → password`
   из старого `api_keys.json` (пароль старой админки). Так ты входишь
   владельцем; можно завести отдельных админов/модераторов в разделе
   «Админы» (это аккаунты сайта с ролью admin/moderator — вход в панель
   тем же логином и паролем).
5. Ключ можно и просто вставить в поле «Токен администратора» того же
   окна подключения — тогда вход не нужен.

CORS: панель, открытая как файл (Origin `null`) и с `localhost`/`127.0.0.1`
на любом порту, разрешена всегда (`CORS_LOCAL=0` в `.env` отключает).

**Что реально, а что заглушка.** Пользователи, каталог, манга, персоны,
подборки, комментарии, жалобы (жалобы на комментарии), рассылки (реальные
уведомления на сайте), Kuvion+ (выдача/продление/снятие, промо-коды —
активацию промо-кодов на сайте ещё не реализовали), расписание (общая
таблица `schedule_slots`, отдаётся и на сайте `/api/v1/schedule`), сборщик
каталога (Топ-250/премьеры/релизы/ссылки-ID с паузой и стопом), ключи API
(дописываются в keys.json и применяются на лету), доступ (инвайт-коды
хранятся; режим «closed» закрывает регистрацию), настройки, журнал,
бэкапы (JSON-снимки в папку `backups/`, автоплан daily/weekly) — всё живое.
Заглушки: транзакции Kuvion+ (платёжных систем нет), восстановление из
бэкапа автоматически (файл JSON — переносится вручную), PoiskKino как
источник сборщика (фильтр v15/коллекции не поддерживаются).

## Аккаунты сайта

Регистрация — **ник + пароль**; email не обязателен (письма никто не
отправляет, без платных сервисов — адрес просто запасной способ входа).
Вход — по нику **или** email. API: `POST /api/v1/auth/register`,
`POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`.

Режим регистрации управляется панелью владельца («Доступ»): open (по
умолчанию) / closed (новых аккаунтов нет). Флаг «регистрация» в «Настройках»
делает то же самое.

### Вход через Google (бесплатно, без платных сервисов)

redirect_uri **стабильный и не зависит от туннеля** (адрес туннеля меняется
при каждом запуске — такой URI в Google не зарегистрируешь): Google
возвращает пользователя на `https://kuvion.github.io/api/auth/google/callback`,
там 404.html сайта перехватывает путь и пересылает код бэкенду (адрес — из
api-url.json, как у самого сайта). Бэкенд обменяет код и вернёт на сайт.

1. [console.cloud.google.com](https://console.cloud.google.com) → проект,
   где уже есть клиент «MediaServer» (клиент со старого сайта подходит
   как есть), либо новый проект.
2. **APIs & Services → Credentials → OAuth client ID** (тип Web
   application) → в «Authorized redirect URIs» добавь
   `https://kuvion.github.io/api/auth/google/callback`
   (для клиента со старого сайта просто допиши этот URI рядом со
   старым `https://cha3er.github.io/...`).
3. Если consent screen в режиме Testing — добавь свой Google-аккаунт в
   **OAuth consent screen → Test users**, иначе Google впустит только
   тестовых пользователей.
4. Client ID и Client Secret уже лежат в `api_keys.json` (секция `google`)
   — или `keys.json` (`google_client_id`/`google_client_secret`), или
   `.env` (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`). После правки
   ключей перезапусти бэкенд.
5. Кнопка «Войти через Google» на сайте заработает сама: фронт спрашивает
   `/api/v1/config` (флаг `googleAuth`) и прячет кнопку, если ID не задан.

Необычный домен фронта? Переопредели URI в `.env`:
`GOOGLE_REDIRECT_URI=https://<твой-домен>/api/auth/google/callback`.

## Импорт старой базы

Полный чеклист с контрольными цифрами —
[docs/MIGRATION_CHECKLIST.md](docs/MIGRATION_CHECKLIST.md). Коротко:

```bat
set DATABASE_URL=postgresql+asyncpg://kuvion:kuvion@localhost:5432/kuvion
.venv\Scripts\python -m scripts.import_legacy --db "F:\сайт\anime-site\catalog.db" ^
    --cache-db "F:\сайт\anime-site\cache.db" --with-staff
.venv\Scripts\python -m scripts.import_users --cache-db "F:\сайт\anime-site\cache.db"
```

Старые ключи (`kp:258621`) сохраняются как `titles.slug` — ссылки, избранное
и история не ломаются. Kodik-ссылки становятся плеерами, Anilibria — HLS.

## Тесты

```bat
.venv\Scripts\pip install pytest pytest-asyncio
.venv\Scripts\python -m pytest tests -q
```

## Структура

```
app/
  main.py            точка входа (CORS, роутеры, жизненный цикл)
  core/              конфиг .env, БД, ошибки, JWT/пароли, пагинация, модули
  models/            SQLAlchemy: catalog, players, social, users, manga
  services/          normalize (типы/названия), identity (ключи), merge (склейка),
                     kinopoisk_search (поиск + запись тайтлов),
                     kinopoisk_extras (кадры/актёры/хронология),
                     home_feed (TMDB-ряды главной с отбором по Кинопоиску),
                     tmdb_seed (сеялка каталога), schedule (AniLiberty)
  providers/         Shikimori (REST+GraphQL), Kinopoisk (пул ключей),
                     Kodik (авто-токен, прокси), Kinobox (зеркала+прокси),
                     AniLiberty v1, TMDB (ряды главной + external_ids)
  modules/           роутеры: auth, users, catalog, players, spaces, mylist,
                     comments, collections, manga, plus
scripts/             launcher (uvicorn + туннель + api-url.json),
                     import_legacy, import_users
tools/               анализ старой БД и проба источников (уже выполнено)
docs/                ARCHITECTURE, API, MIGRATION_CHECKLIST, agent-extraction
tests/               pytest
```

## Контракт фронтенда

Фронт читает данные «пространствами» (`KuvionData.api.home()` и т.д.).
Модуль `spaces` отдаёт те же структуры с реальными данными:
`GET /api/v1/spaces/home|catalog|title|manga|person|…`. Когда бэкенд готов,
фронт заменяет тела методов `api.*` на `fetch` — без правки страниц.
Подробности и все эндпоинты: [docs/API.md](docs/API.md),
устройство и решения: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Внешние API

| Источник | Назначение | Ключ | Примечание |
|---|---|---|---|
| Shikimori | аниме-каталог, франшизы (приоритетный) | не нужен (User-Agent) | ~5 р/с, GraphQL пачками по 10 |
| Kinopoisk Unofficial | поиск, карточки, кадры, актёры, хронология | `X-API-KEY`, пул | ротация при 402/429; квота бережётся кэшем и ленивым сбором |
| TMDB | ряды главной, external_ids (мост на Кинопоиск) | v3 api_key | внешние id не квотятся по дням |
| Kodik | плеер-iframe + метаданные | авто (можно свой) | при гео-блоке — `KODIK_PROXY` |
| Kinobox | агрегатор внешних плееров (Alloha/VeoVeo/Turbo/…) | не нужен | зеркала опрашиваются параллельно, основное — `fbcdnplayer.com` (доступен из РФ без VPN); при полном гео-блоке — `KINOBOX_PROXY` |
| AniLiberty | HLS-потоки Anilibria | не нужен | v3 мертва, используем v1 |
