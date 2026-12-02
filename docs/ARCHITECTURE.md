# Архитектура kuvion-api

## Общие решения (зафиксировано)

| Вопрос | Решение |
|---|---|
| Язык/фреймворк | Python 3.11+, FastAPI, SQLAlchemy 2 (async), httpx |
| БД | PostgreSQL 16 — основная; SQLite — только для смоук-тестов |
| Структура БД | Одна база, таблицы сгруппированы по префиксам (titles/users/…) — наследие разделения старых catalog.db / cache.db без лишних подключений |
| Идентификаторы | Внутренний числовой `titles.id` — основной ID API; `titles.slug` — стабильный строковый ключ (старый canonical_id) для внешних ссылок |
| Аниме | Одна карточка = один сезон/часть (Shikimori), франшиза = таймлайн (`franchises`, `timeline_position`) |
| Приоритет источников аниме | Shikimori; фильмы/сериалы — Кинопоиск |
| Плееры | Kodik и внешние — iframe; Anilibria — прямой HLS в собственный плеер фронта; Alloha — потом (kind=api) |
| Развёртывание | Домашний ПК: uvicorn + Cloudflare quick-tunnel; адрес публикуется в `api-url.json` репозитория фронта |
| Модули | «Ядро + расширения»: `MODULES` в .env включает/выключает роутеры целиком |

## Слои

```
app/
├── core/       конфиг (.env), БД (engine/сессии), ошибки, JWT/пароли, пагинация,
│               реестр модулей
├── models/     SQLAlchemy-модели: catalog (тайтлы, ID, франшизы, персоны),
│               players, social, users, manga
├── services/   чистая логика без HTTP: normalize (типы/названия — перенос
│               старого catalog_store), identity (ключи/резолв), merge
│               (правила слияния записей)
├── providers/  клиенты внешних API (Shikimori, Kinopoisk, Kodik, AniLiberty):
│               рейт-лимиты, ретраи 429/5xx, ротация ключей
└── modules/    HTTP-модули (роутеры): auth, users, catalog, players, spaces,
                mylist, comments, collections, manga, plus
```

Зависимости направлены строго вниз: `modules → services/models → core`.
Провайдеры импортируются лениво — приложение полноценно работает на
локальных данных без сети.

## Модель идентификаторов

`titles.slug` повторяет старый `canonical_id`, приоритет построения:

```
kp:{kinopoisk_id} → imdb:{imdb_id} → tmdb:{tmdb_id} → kodik:{kodik_id}
→ anilibria:{anilibria_id} → title:{normalize_title(название)}:{год|null}
```

Резолв ключа (`GET /api/v1/titles/by-key/{key}`, сервис `identity.resolve_title`):
1. число → внутренний `id`;
2. точное совпадение `slug` (старые ссылки `/t/kp:258621` работают);
3. внешний ID через `external_ids` (kinopoisk/imdb/tmdb/shikimori/…);
4. `title:название:год` → поиск по нормализованному названию.

`external_ids`: **уникальность только для эксклюзивных источников**
(shikimori, mal, anilibria — частичный уникальный индекс). Один и тот же
kp/imdb/tmdb может висеть на нескольких сезонах — это не конфликт.

## Склейка и слияние (services/merge.py)

Перенос правил старого `_merge_records`:

- внешние ID: пустое заполняется, конфликт НЕ затирается (→ `match_candidate`
  в следующей итерации схемы);
- названия/год: только заполнение пустых;
- описание: остаётся более длинное;
- жанры/страны/альтернативные названия: объединение без дублей;
- рейтинги: перезаписываются свежими;
- типы: аниме и мультфильм совместимы; фильм и сериал — нет; год — допуск ±1.

## Провайдеры

| Провайдер | База | Особенности |
|---|---|---|
| Shikimori | `https://shikimori.io/api` | только User-Agent; ~5 rps; GraphQL `/api/graphql` пачками по 10; франшиза `/animes/{id}/franchise` |
| Kinopoisk Unofficial | `kinopoiskapiunofficial.tech` | пул ключей через запятую; ротация при 402/429 до конца суток |
| Kodik | `https://kodik-api.com` | токен не нужен: публичный токен добывается как в anime_parsers_ru (проверено 2026-12-02); поддержка `KODIK_PROXY` |
| AniLiberty | `https://aniliberty.top/api/v1` | старый api.anilibria.tv/v3 мёртв (410); поиск `/anime/catalog/releases`, HLS из `/anime/releases/{id}` |
| TMDB/Alloha | — | заглушки под следующие итерации |

## Плееры

Реестр `player_sources` повторяет `SRC_ALL` фронта (приоритет alloha → kodik →
anilibria → внешние iframe). Ссылки лежат в `title_players`
(title × source × season × episode × translation). `/players/resolve` отдаёт
iframe-ссылку или `.m3u8` (Anilibria запрашивается у провайдера на лету,
если в базе хранится alias/id релиза).

## Spaces — контракт фронтенда

Фронт (kuvion.github.io) спроектирован вокруг «пространств» демо-базы
(`KuvionData.api.<страница>()`). Модуль `spaces` отдаёт те же структуры с
реальными данными: `GET /api/v1/spaces/{home|catalog|title|manga|person|…}`.
Когда бэкенд поднят, фронт меняет тела методов `api.*` на `fetch` этих
эндпоинтов — страницы не переписываются. Точные схемы — в docs/API.md.

## Развёртывание (домашний ПК)

```
launcher (scripts/launcher.py)
 ├─ cloudflared tunnel --url http://127.0.0.1:8000  → https://xxx.trycloudflare.com
 ├─ uvicorn app.main:app (с PUBLIC_API_URL=<адрес туннеля>)
 └─ публикация api-url.json в репозиторий фронта (GitHub Contents API)
```

Туннель падает → перезапуск + повторная публикация адреса. Фронт при старте
читает `api-url.json` и знает, куда слать запросы.

## Что дальше (по приоритету)

1. Гидратор каталога: дозаполнение карточек из Shikimori/Кинопоиска
   (сервисы merge уже готовы), сбор франшиз Shikimori → `timeline_position`.
2. Аллоха (kind=api) и собственный сбор потока для Kodik с фолбэком.
3. Источник манги → заполнение `manga_titles` + reader-API глав.
4. Alembic вместо create_all после стабилизации схемы.
