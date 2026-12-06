# Kuvion API — бэкенд каталога фильмов, сериалов, аниме и манги

Python-бэкенд для фронтенда [kuvion.github.io](https://github.com/Kuvion/kuvion.github.io):
PostgreSQL-каталог, склейка ID между источниками (Кинопоиск / Shikimori /
Kodik / Anilibria), плееры, аккаунты, «Мой список», комментарии и подборки.

## Стек

- **Python 3.11+**, FastAPI, SQLAlchemy 2 (async), httpx
- **PostgreSQL 16** — основная БД (SQLite — только для тестов)
- JWT (access + refresh), bcrypt (+ проверка старых паролей при входе)
- pytest: 42 теста — логика, провайдеры, импортёр, поиск, полный smoke API
- поиск как в старой версии: альтернативные названия, опечатки (pg_trgm),
  не зависит от локали БД (нормализация в Python)

## Быстрый старт (Windows / Linux)

### 1. PostgreSQL

Нужен любой PostgreSQL 16 на `localhost` (Docker не нужен — файлы Docker
удалены). Два взаимозаменяемых варианта — строка подключения одна и та же.

**Вариант A — установленный PostgreSQL (основной).** Установите PostgreSQL 16 обычным
установщиком с postgresql.org (страница Download → Windows x86-64, пароль
суперпользователя придумайте при установке, порт 5432 по умолчанию). Затем
создайте пользователя и базу:

```bat
"C:\Program Files\PostgreSQL\16\bin\psql" -U postgres -c "CREATE USER kuvion WITH PASSWORD 'kuvion';"
"C:\Program Files\PostgreSQL\16\bin\psql" -U postgres -c "CREATE DATABASE kuvion OWNER kuvion;"
```

**Вариант C — портативный PostgreSQL, без установки.** Бинарники PostgreSQL 16
распаковываются в `local\pgsql16` (папка в `.gitignore`), данные — в
`local\pgdata`, порт **5433**. Ни установщика, ни прав администратора не нужно;
`launcher.pyw` и `start-kuvion.cmd` поднимают такой кластер сами.
Подробности — в `LOCAL_RUN.md`.

### 2. Поиск (уже работает из коробки)

При старте сервер сам:
1. добавляет колонку `search_blob` (нормализованные name_ru + name_orig +
   alt_names, в нижнем регистре) в существующие таблицы, если её ещё нет;
2. досчитывает блобы для записей, перенесённых из старой базы (в фоне);
3. включает расширение `pg_trgm` и строит GIN-индекс — это даёт поиск
   с опечатками; если расширение недоступно, поиск работает и без него.

Локаль БД не важна: портативный кластер с `--locale=C` не умеет `lower()`
для кириллицы, поэтому поиск не полагается на SQL-функции регистра.

### 3. Зависимости и конфиг

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Минимум для старта: `DATABASE_URL` и `SECRET_KEY`. Ключи Kinopoisk — по
желанию (пул через запятую), **токен Kodik не нужен** — добывается
автоматически, Shikimori работает без ключей.

### 4. Запуск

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

Все тесты идут на SQLite без внешних сервисов (42 теста: смоук всего API,
сервисы склейки/нормализации, поиск, парсеры ответов провайдеров, импортёр).

## Структура

```
app/
  main.py            точка входа (CORS, роутеры, жизненный цикл)
  core/              конфиг .env, БД, ошибки, JWT/пароли, пагинация, модули
  models/            SQLAlchemy: catalog, players, social, users, manga
  services/          normalize (типы/названия), identity (ключи), merge (склейка)
  providers/         Shikimori (REST+GraphQL), Kinopoisk (пул ключей),
                     Kodik (авто-токен, прокси), AniLiberty v1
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
| Kinopoisk Unofficial | фильмы/сериалы/люди | `X-API-KEY`, пул | ротация при 402/429 |
| Kodik | плеер-iframe + метаданные | авто (можно свой) | при гео-блоке — `KODIK_PROXY` |
| AniLiberty | HLS-потоки Anilibria | не нужен | v3 мертва, используем v1 |
