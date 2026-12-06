# Локальный запуск (без Docker)

Этот файл — про конкретную машину: Windows, без Docker, PostgreSQL 16
развёрнут **портативно** внутри проекта. Общий быстрый старт — в `README.md`.

## Что где лежит

| Что | Путь |
|---|---|
| Код | `F:\New-сайт\kuvion-api-main` |
| Виртуальное окружение | `.venv\` |
| Конфиг (не коммитится) | `.env` |
| PostgreSQL 16.10 (бинарники) | `local\pgsql16\pgsql\bin` |
| Данные PostgreSQL | `local\pgdata` |
| Лог сервера БД | `local\pgdata\server.log` |
| Архив с бинарниками | `local\pgsql16.zip` |

Папка `local\` в `.gitignore` — в git не попадает, но и не потеряется:
всё внутри проекта.

Параметры базы: `127.0.0.1:5433`, база `kuvion`, пользователь `kuvion`,
пароль `kuvion`. Порт **5433**, а не 5432, чтобы не конфликтовать с обычной
установкой PostgreSQL.

`DATABASE_URL` в `.env`:

```
postgresql+asyncpg://kuvion:kuvion@127.0.0.1:5433/kuvion
```

Секреты (`SECRET_KEY`, токены Кинопоиска и т.п.) — только в `.env`.

## Запуск

Основной способ — двойной клик по **`launcher.pyw`**. Больше ничего
запускать не нужно, лаунчер сам:

1. создаёт `.env` из `.env.example` (если его ещё нет);
2. создаёт `.venv` и ставит зависимости (один раз, до 3 минут);
3. поднимает PostgreSQL из `local\pgsql16`, если база из `DATABASE_URL`
   не отвечает;
4. запускает бэкенд и Cloudflare-туннель, публикует адрес в `api-url.json`.

Консоль не нужна: лаунчер живёт в системном трее, а сервер и PostgreSQL
запускаются скрытыми процессами без окон. Закрытие окна лаунчера сворачивает
его в трей; через **трей → «Выход»** всё останавливается: uvicorn, туннель
и PostgreSQL (`pg_ctl stop -m fast`). Данные в `local\pgdata` сохраняются.

**Важно про порт.** В `.env` должно быть `PORT=8010`: порт 8000 занят старым
сайтом (`pythonw main.py`). Лаунчер, туннель и `api-url.json` берут порт из
`.env` — одна настройка для всего.

- Swagger: <http://127.0.0.1:8010/api/docs>
- Health: <http://127.0.0.1:8010/api/v1/health>
- OpenAPI: <http://127.0.0.1:8010/openapi.json>

Запасной способ (терминал, без GUI) — `start-kuvion.cmd`: поднимет
PostgreSQL, проверит `.venv` и запустит uvicorn на 8010.

## Публикация ссылки в api-url.json

`launcher.pyw` после запуска Quick Tunnel сам обновляет `api-url.json`
в репозитории сайта `Kuvion/kuvion.github.io` (ветка `main`) — фронт
подхватывает новый адрес API.

GitHub-токен **не хранится в `launcher.pyw`**: файл лежит в git, а репозиторий
публичный, поэтому токен там оказался бы в открытом доступе. Лаунчер берёт его
из двух мест (оба в `.gitignore`):

1. поле «GitHub-токен» в окне лаунчера → `manager_settings.json`;
2. `GITHUB_TOKEN` в `.env` — запасной вариант, если поле пустое.

Сейчас токен аккаунта `Kuvion` прописан в оба места; права проверены:
`push` и `admin` в `Kuvion/kuvion.github.io`. Токен — OAuth-токен GitHub
Desktop: если перелогиниться в Desktop, он может смениться, и тогда его нужно
обновить в `.env` / `manager_settings.json`.

Проверить публикацию вручную:

```bat
.venv\Scripts\python scripts\publish_url.py https://ваш-адрес.trycloudflare.com
```

## Остановка

- Из лаунчера: трей → **«Выход»** — останавливает uvicorn, туннель и
  PostgreSQL (`pg_ctl stop -m fast`). Данные в `local\pgdata` сохраняются.
- Без лаунчера: **`stop-kuvion.cmd`** — то же самое, если всё запускалось
  через `start-kuvion.cmd`.

## Импорт старой базы

Старые базы открываются только на чтение (`mode=ro`), оригиналы не меняются.

```bat
cd F:\New-сайт\kuvion-api-main
.venv\Scripts\python -m scripts.import_legacy --db "F:\сайт\anime-site\catalog.db" --cache-db "F:\сайт\anime-site\cache.db" --with-staff --reset
.venv\Scripts\python -m scripts.import_users --cache-db "F:\сайт\anime-site\cache.db"
```

`--reset` очищает каталог перед заливкой. Без него импорт идемпотентен:
записи, чей `slug` уже есть, пропускаются (счётчик `skipped`).

Результат последней заливки (полная, с нуля):

| Таблица | Строк |
|---|---|
| `titles` | 56 431 |
| `external_ids` | 104 589 |
| `title_players` | 3 388 (kodik 2 394, anilibria 994) |
| `persons` | 22 689 |
| `roles` | 26 586 |
| `title_genres` | 129 977 |
| `title_countries` | 65 908 |
| `genres` / `countries` | 101 / 171 |
| `pending_review` | 7 |
| дубли уникальных ID | 12 |

Пользователи: 5; `list_status` — 72, `watch_progress` — 113, избранное — 16.
Нераспознанных записей библиотеки — 15 (тайтлов нет в каталоге), отчёт —
`legacy_state_report.json`.

Время: ~2,5–3 минуты на локальном PostgreSQL, ~5 минут на первом прогоне
(индексы, прогрев кэша).

## Наполнение каталога из TMDB (главная как в старой версии)

Впишите v3-ключ TMDB в `keys.json` (поле `"tmdb"`; см. `keys.example.json`)
или в `.env` (`TMDB_TOKEN`). При старте с **пустым** каталогом бэкенд сам
заберёт у TMDB списки главной (тренды недели, популярные/топ фильмы и
сериалы, новинки, аниме), проставит внешние ID (imdb/kinopoisk — мост
через `/external_ids`) и зальёт карточки в базу — сайт сразу показывает
реальные данные, а у карточек с ID Кинопоиска работает плеер Kinobox.

Обновить каталог вручную (сеялка идемпотентна, существующие карточки
не перезаписываются):

```bat
.venv\Scripts\python -m scripts.seed_tmdb --limit 40
```

Проверить логику без сети: `python scripts/check_integration.py` (мок TMDB).

## Тесты

```bat
cd F:\New-сайт\kuvion-api-main
.venv\Scripts\python -m pytest tests -q
```

42 теста, все проходят.

## Ручные команды

```bat
:: запустить БД отдельно
local\pgsql16\pgsql\bin\pg_ctl -D local\pgdata -l local\pgdata\server.log start

:: psql
set PGPASSWORD=kuvion
local\pgsql16\pgsql\bin\psql -h 127.0.0.1 -p 5433 -U kuvion -d kuvion

:: остановить БД
local\pgsql16\pgsql\bin\pg_ctl -D local\pgdata -m fast stop
```

Диагностика поиска (внутри psql):

```sql
-- как локаль БД относится к кириллице (C-локаль вернёт ДЮНА с большой буквы,
-- это нормально и больше не ломает поиск: нормализация в Python)
SELECT lower('Дюна');

-- сколько тайтлов осталось без поискового блоба (после первого старта
-- с обновлённым кодом должно стать 0; сервер досчитывает их в фоне)
SELECT count(*) FROM titles WHERE search_blob IS NULL;

-- сверка количества перенесённых тайтлов
SELECT count(*) FROM titles;

-- «пустые» карточки для случайного тайтла (без постера и описания)
SELECT count(*) FROM titles WHERE poster_url IS NULL AND (description IS NULL OR description = '');

-- триграммный индекс поиска с опечатками (должно быть t, или расширение
-- недоступно — тогда поиск работает без опечаток, только по подстроке)
SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') AS trgm;
```

API из `.venv` вручную:

```bat
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

## Если что-то не работает

- **`ModuleNotFoundError: No module named 'pydantic_settings'` из лаунчера** —
  старая версия `launcher.pyw` запускала сервер тем же Python, что открыл
  окно (системный, без зависимостей проекта). Обнови `launcher.pyw` из main:
  теперь сервер всегда стартует из `.venv`, а если окружения нет — лаунчер
  создаёт его сам.
- **Диалог «Порт N занят»** — порт из `.env` (`PORT`) слушает кто-то другой
  (например, старый сайт на 8000). Поставь в `.env` `PORT=8010` и нажми
  «Перезапустить».
- **`Address already in use` на 8010** — порт занят; запустите
  `stop-kuvion.cmd` и попробуйте снова.
- **`password authentication failed`** — проверьте `DATABASE_URL` в `.env`
  (порт 5433, пользователь/пароль `kuvion`).
- **`PostgreSQL не стартовал`** — смотрите `local\pgdata\server.log`.
- **Пересоздать базу с нуля** — `stop-kuvion.cmd`, удалить `local\pgdata`,
  инициализировать кластер заново (см. ниже) и повторить импорт с `--reset`.
- **`'stgres' is not recognized…`, обрывки команд в `.cmd`** — файл сохранён
  с LF-концами строк. `.cmd`/`.bat`/`.ps1` обязаны быть в CRLF
  (в репозитории это задаёт `.gitattributes`).
- **`... was unexpected at this time`** — незаэкранированная скобка в `echo`
  внутри блока `if ( ... )`; замените скобки на дефис.

## Пересоздать кластер PostgreSQL

`initdb` не понимает кириллицу в пути к своим бинарникам, поэтому кластер
инициализируется в ASCII-пути, а затем переносится в проект:

```bat
:: 1. распаковать бинарники (local\pgsql16\pgsql)
:: 2. initdb во временной ASCII-папке
C:\pg_tmp\pgsql\bin\initdb -D C:\pg_tmp\pgdata -U kuvion -E UTF8 --locale=C --pwfile=pw.txt
:: 3. перенести C:\pg_tmp\pgdata -> local\pgdata
:: 4. дописать в local\pgdata\postgresql.conf:
::    port = 5433
::    listen_addresses = '127.0.0.1'
:: 5. запустить и создать базу
local\pgsql16\pgsql\bin\pg_ctl -D local\pgdata -l local\pgdata\server.log start
local\pgsql16\pgsql\bin\createdb -h 127.0.0.1 -p 5433 -U kuvion kuvion
```

## Что исправлено в этой ветке

`scripts/import_legacy.py`:

1. Дубли жанров в списке одного тайтла (`["драма", "Драма"]`) давали два
   `title_genres` с одним ключом — дедупликация по `genre_id`, кэш жанров
   ведётся по `slug` («Драма» и «драма» — один жанр). Кэш стран сравнивает
   имена регистронезависиво.
2. После ошибки одной строки делался полный `rollback()`: кэш жанров/стран
   оставался со ссылками на откаченные id, и следующие строки падали по FK.
   Теперь каждая строка — savepoint, при ошибке кэш сбрасывается, счётчики
   откатываются.
3. 12 дублей `anilibria_id` нарушали частичный уникальный индекс — повторный
   ID пропускается со счётчиком `dup_exclusive_ids`.
4. Импортёр не заполнял `player_sources`, из-за чего kodik/anilibria-ссылки
   падали по FK — перед импортом вызывается `seed_player_sources()`.
5. Печать `→` падала с `UnicodeEncodeError` при перенаправленном выводе —
   заменена на `->`.
6. Добавлены `--reset` и пропуск уже импортированных `slug` (идемпотентность).

`scripts/import_users.py`:

7. `ban_reason` нет в модели `User` — аргумент убран (бан переносится флагом
   `is_banned`).
8. Старая библиотека хранится секциями (`favorites`/`watching`/`planned`/
   `watched`/`dropped`/`onhold`/`ratings`), а не плоским `{key: {status}}` —
   добавлен разбор обоих форматов; избранное без статуса → `planned`,
   оценка без статуса → `watched` (в отчёте — `guessed_statuses`).
9. Прогресс хранит `time`/`duration`/`translation` — теперь считается
   `position_pct = time/duration`, озвучка пишется в `voice`.

`app/core/db.py` + `tests/test_smoke.py`:

10. На Windows файл `test-smoke.db` не удалялся, пока открыт движок
    (`WinError 32`) — добавлен `dispose()`, тест закрывает движок перед
    удалением.

`tests/test_importer.py`:

11. Подпроцесс импортёра пишет UTF-8, а тест читал вывод локальной кодировкой
    (cp1251) — падало с `UnicodeDecodeError`, `result.stdout` оставался
    `None`. Теперь дочернему процессу задаётся `PYTHONIOENCODING=utf-8`,
    а `subprocess.run` читает с `encoding="utf-8"`.

`start-kuvion.cmd` / `stop-kuvion.cmd`:

12. Скрипты поднимают и гасят локальный PostgreSQL, API слушает 8010.
    Файлы `.cmd` — в CRLF (иначе cmd.exe разбирает их неправильно).

`launcher.pyw` (после вливания ветки):

13. Сервер всегда запускается из `.venv` (не системным Python) — уходит
    `ModuleNotFoundError: pydantic_settings`; недостающее окружение лаунчер
    создаёт сам, портативный PostgreSQL поднимается/останавливается сам,
    порт берётся из `.env` (`PORT`).

## Что исправлено: поиск, ключи, лаунчер (ветка fix/search-launcher-keys)

Поиск (главное):

14. Русский поиск не находил даже точное название: SQL `lower()` не
    опускает кириллицу в БД с локалью C (портативный кластер `--locale=C`).
    Теперь нормализация всех названий (name_ru + name_orig + alt_names)
    выполняется в Python и хранится в колонке `search_blob`; поиск идёт
    по ней. Локаль БД больше не важна.
15. Альтернативные названия (`alt_names`) теперь участвуют в поиске
    (раньше не искались вообще).
16. Опечатки: если по подстроке ничего не нашлось, включается нечёткий
    поиск по триграммам (расширение `pg_trgm`, создаётся автоматически при
    старте; без него поиск продолжает работать по подстроке). Релевантность
    — порт скоринга старого каталога: точное/префикс/подстрока/схожесть.
17. Фильтры каталога по жанрам/странам сравнивают имена в Python —
    кириллица в нижнем регистре работает независимо от локали БД.
18. Блобы для существующей базы досчитываются автоматически при старте
    сервера (в фоне, ~80 тыс. записей — меньше минуты). Колонка добавляется
    в таблицы сама, запускать скрипты не нужно.

Ключи:

19. `keys.json` понимает старый `api_keys.json` как есть — просто
    переименуйте файл. `kinopoisk_unofficial.site_keys` → пул ключей
    сайта, `builder_keys` → пул сборщика, `admin.password/secret`,
    `poiskkino`, `telegram`, `google`, `tmdb` — разбираются сразу,
    используются по мере подключения модулей (админка — на очереди).

Лаунчер:

20. «Подготовка (.venv / база) ещё идёт» зависала навсегда: `pg_ctl start`
    запускался без таймаута, а падения фонового потока подготовки были
    невидимы (.pyw без консоли — traceback уходил в никуда). Теперь:
    таймауты на все subprocess-вызовы (pg_ctl — 90 сек, pip — 15 мин,
    .venv — 10 мин), каждый шаг подготовки пишется в лог, падения потока
    ловятся и пишутся в `manager_crash.log` + `launcher-stderr.log`
    (stderr лаунчера теперь дублируется в файл).

Docker:

21. `Dockerfile` и `docker-compose.yml` удалены (по решению владельца) —
    остаются установленный (README «Вариант A») и портативный
    («Вариант C») PostgreSQL.
