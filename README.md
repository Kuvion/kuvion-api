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
Без ключа панель пускает аккаунт сайта с ролью admin (роль выдаётся в
панели: Пользователи → Роль).

**Возможности:** сводка (счётчики, состояние кэша, ключи провайдеров);
тайтлы — поиск/правка всех полей карточки (кадры, жанры, страны, рейтинги),
создание вручную, удаление, ручная досборка Кинопоиска; персоны;
пользователи (роль/бан/plus); комментарии и подборки (модерация);
пересборка и сброс кэша главной. API — `/api/v1/admin/*` (Swagger: /api/docs).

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
