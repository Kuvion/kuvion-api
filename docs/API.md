# API kuvion-api

База: `/api/v1`. Ошибки — единый формат `{"error": {"code", "message"}}`.
Авторизация: `Authorization: Bearer <accessToken>` (см. /auth/*).
Interactive-документация: `/api/docs` (Swagger).

## Системные

| Метод | Путь | Описание |
|---|---|---|
| GET | `/health` | статус + версия |
| GET | `/config` | фиче-флаги для фронта (что включено) |

## Spaces — контракт фронтенда (kuvion-data.js)

Каждый эндпоинт возвращает «пространство» — структуру, один-в-один
повторяющую соответствующее пространство демо-базы фронтенда
(`assets/kuvion-data.js`). Карточка тайтла:

```json
{
  "id": "12", "title": "Атака титанов", "alt": "Shingeki no Kyojin",
  "year": 2013, "type": "Аниме", "kind": "anime",
  "genres": ["Экшен", "Драма"], "rating": 9.0,
  "poster": "https://…", "wide": "https://…", "wideList": ["…"],
  "isNew": false, "ongoing": false, "pop": 90, "added": "2026-12-02",
  "desc": "…", "country": ["Япония"], "status": "watching"
}
```

| Метод | Путь | Параметры | Возвращает |
|---|---|---|---|
| GET | `/spaces/home` | — | `{status, titles{}, hero[], cont[], rows{trend, popular, top, new, series, topSeries, anime}}`; `cont` — «продолжить просмотр» (для авторизованных). Ряды — как HOME_SECTIONS старой версии («В тренде / Популярное сейчас / Лучшие по рейтингу / Новинки / Популярные сериалы / Лучшие сериалы / Аниме»). Механизм — перенос `_rebuild_home_cache` старой версии: ряды — кандидаты **TMDB** (тренды недели, популярные/топовые фильмы и сериалы, новинки месяца), из которых остаются только тайтлы с **ID Кинопоиска** (плееры работают по kp-id): БД-first мост (каталог по tmdb/imdb/kp — бесплатно) + kinopoisk_id из `/external_ids` TMDB + поиск КП по imdb в пределах бюджета (`home_kp_lookups`, «нет на КП» помним `home_kp_neg_ttl_days`). Найденное записывается в каталог (`HOME_TMDB_ENABLED=false` — ряды только из каталога, как раньше; аниме-ряд всегда из каталога). **Кэш**: сборка раз в сутки (`home_cache_ttl_min`) сохраняется в `cache_entries` и раздаётся из «пула»; протухшая — отдаётся сразу, пересобирается в фоне (stale-while-revalidate, окно `home_cache_stale_days`). Персональное (статусы, «Продолжить просмотр») накладывается поверх кэша на каждый запрос |
| GET | `/spaces/catalog` | `limit` (1–200, по умолч. 60) | `{status, titles{}}` |
| GET | `/spaces/title` | `id` — title_id или slug (`kp:77044`) | `{status, titles{}, tp, stills[], stillsFull[], chars[], castPeople[], chronology[], seasons[], similar[], popular[]}`. `stills` — лёгкие ПРЕВЬЮ кадров (previewUrl Кинопоиска: лента «Кадры» и превью-панели не тормозят на декодировании полных картинок), `stillsFull` — полные версии в том же порядке (лайтбокс страницы тайтла). **Кинопоиск-обогащение** (как kp-details старой версии, `KP_EXTRAS_ENABLED`): при первом открытии тайтла с kp-id лениво собираются и пишутся в БД — кадры (`stills`+`stillsFull`, /v2.2 films/{id}/images), актёры (persons/roles, у карточек `id` — открывается страница актёра) и хронология (приквелы/сиквелы; связанные тайтлы ЗАПИСЫВАЮТСЯ в каталог). Повторные заходы — из БД (маркеры в `extra["kp_extras"]`; кадры старого формата без превью перекачиваются один раз — маркер с `v:2`) |
| GET | `/spaces/manga` | — | `{now, status, statusFull, titles{}}` (карточки манги) |
| GET | `/spaces/person` | `id`, `mode=seiyuu\|people` | `{status, titles{}, persons{...}}`. Карточка актёра Кинопоиска (факты, рост, дата и место рождения, /v1/staff/{id}) дозаполняется лениво при первом заходе |
| GET | `/spaces/mylist` | — (авторизация) | `{status, titles{}}` — карточки со `status` |
| GET | `/spaces/colls` | — | `{key, posters{}, demo[], seed[]}` |
| GET | `/spaces/collections` | — | публичные подборки |
| GET | `/spaces/collnew` | — (авторизация) | свои подборки (редактор) |
| GET | `/spaces/schedule` | — | `{status, titles{}, grid[{wd, day, items[]}]}`; `wd` — 0=Пн..6=Вс (как индексирует фронт). Сетка — слияние локальных слотов (`schedule_slots`, редактируемых) и недели AniLiberty (кэш `anilibria_cache_ttl_min`): релизы склеиваются с каталогом по shikimori/anilibria ID, у найденных — наша карточка (клик открывает страницу тайтла), у остальных — синтетическая с id `anilibria:<id>`. items[i] = `{t: карточка, time: "22:30"|null, ep, fin, src: local|anilibria}` |
| GET | `/spaces/search` | `q` | `{status, titles{}, persons{}, query}` |
| GET | `/spaces/notifs` | — (авторизация) | уведомления |
| GET | `/spaces/profile` | — (авторизация) | профиль + статистика |
| GET | `/spaces/settings` | — (авторизация) | настройки |
| GET | `/spaces/plus` | — | тарифы + статус подписки |

`status` — словарь подписей статусов (`{"watching": "Смотрю", …}`),
как в демо-базе; в манге — «Читаю/Прочитано/…».

## Каталог

| Метод | Путь | Описание |
|---|---|---|
| GET | `/titles` | список с фильтрами: `kind` (film,serial,anime,cartoon — через запятую), `genre`, `exclude_genre`, `country`, `era` (2020/2010/2000/old), `rating_min`, `rating_low`, `status`, `year`, `q`, `sort` (pop,rating,new,year,alpha), `franchise`, `random_pick`, `page`, `limit` |
| GET | `/titles/random` | случайная карточка (`kind` опционально) |
| GET | `/titles/{id}` | полная карточка: + wideList, stills, ratings, externalIds, сезоны, статус/прогресс пользователя (кадры/актёры/хронология/похожее — тот же ленивый Кинопоиск-сбор) |
| GET | `/titles/{id}/chronology` | таймлайн: франшиза (аниме-каталог) ИЛИ приквелы/сиквелы Кинопоиска `[{t, kind, current}]` (`kind`: «Сезон 2» / «Сиквел» / «Приквел» / …) |
| GET | `/titles/{id}/similar` | похожие: Кинопоиск `/similars` (цепочка `extra["kp_similars"]`, тайтлы записываются в каталог) → фолбэк — ручной подбор из БД |
| GET | `/titles/{id}/preview` | лёгкая карточка `{id, title, wide, stills[8], trailer}` для всплывающего превью на карточках — только БД, внешние API не дёргаем |
| GET | `/titles/{id}/seasons` | `[{n, year, tag, count, titles[]}]` — названия серий |
| GET | `/titles/{id}/people` | `{chars[{name, role, va, vaId, img}], castPeople[{name, role, id, img}]}` — `id`/`vaId` — внутренние id персон (страницы актёров/сэйю) |
| GET | `/titles/by-external/{source}/{value}` | резолв по внешнему ID (kinopoisk, shikimori, imdb, …) |
| GET | `/titles/by-key/{key}` | резолв по любому ключу: числовой id, старый canonical_id (`kp:258621`, `title:западня:1950`), название |
| GET | `/search?q=` | единый поиск: названия, внешние ID (в т.ч. ссылки Кинопоиска/Shikimori), персоны, подборки. Опечатки: при пустой подстроке — pg_trgm `word_similarity` (запрос против наилучшего названия в блобе, порог 0.5): «сверхестественное» без ъ находит «Сверхъестественное». **Полноценный поиск**: если локально не нашлось — запрос уходит в Kinopoisk Unofficial (search-by-keyword; ссылка/gолый ID → карточка по ID), найденные тайтлы ЗАПИСЫВАЮТСЯ в БД (slug `kp:<id>` + внешний kinopoisk/imdb ID + жанры/страны/рейтинги) — как /api/search/global старой версии. Кэш в cache_entries (12 ч, «пусто» — 20 мин), полные карточки — фоновый добор `/v2.2/films/{id}`. Без ключей/при ошибке API поиск молча работает по локальной БД |
| GET | `/genres`, `/countries` | справочники с количеством |
| GET | `/schedule` | сетка недели (локальные слоты) |
| GET | `/schedule/anilibria` | неделя AniLiberty Пн–Вс: `{days[{key,label,date,isToday,items}], yesterday, today, tomorrow}` — формат старой версии; у items[i] — поля релиза + `matchedId` (наш titles.id, если склеен с каталогом) + `card`. Кэш — `anilibria_cache_ttl_min` (30 мин) |
| GET | `/home` | hero + ряды (аналог /spaces/home, но списками) |
| GET | `/persons/{id}` | персона + фильмография |

## Плееры

Правило встраивания: ВСЕ плееры — внешний iframe; Kinobox —
скрипт kinobox.js (ищет по ID Кинопоиска); и ТОЛЬКО Anilibria (kind=hls)
играет в собственном плеере сайта (kuvion.github.io /title/).

| Метод | Путь | Описание |
|---|---|---|
| GET | `/players/sources` | реестр источников (приоритет, native/fallback, caps) |
| GET | `/titles/{id}/players` | доступные источники тайтла: сезоны, озвучки (без входа). Kinobox — виртуальный: появляется у любой карточки с ID Кинопоиска |
| POST | `/players/resolve` | `{title_id, source, season?, episode?, voice?, quality?}` → `{kind: iframe|hls|kinobox, url, voice}`; для Anilibria m3u8 запрашивается на лету (quality: fhd|hd|sd); для kinobox — `{kinopoisk_id}` |
| GET | `/players/anilibria/{release_id}/{episode}?quality=fhd|hd|sd` | прямой HLS серии |
| GET/PUT | `/players/progress/{title_id}` | «вы остановились»: source, season, ep, voice, pct |

## Аккаунты

| Метод | Путь | Описание |
|---|---|---|
| POST | `/auth/register` | `{email, password, handle}` → accessToken + refreshToken |
| POST | `/auth/login` | `{email, password}` — email **или ник**; старые пароли (из cache.db) проверяются легаси-алгоритмами и перехэшируются |
| POST | `/auth/refresh` | ротация refresh-токена |
| POST | `/auth/logout` | отзыв refresh-токена |
| GET | `/auth/google/start`, `/auth/google/callback` | OAuth, redirect_uri стабильный `GOOGLE_REDIRECT_URI` (по умолчанию `https://kuvion.github.io/api/auth/google/callback`); нужен GOOGLE_CLIENT_ID/SECRET |
| GET | `/users/me` | профиль |
| PATCH | `/users/me` | правка профиля |
| GET/PUT | `/users/me/settings` | настройки фронта |
| GET | `/users/me/notifications` | уведомления |

## Мой список, история, комментарии, подборки, манга, plus

| Метод | Путь | Описание |
|---|---|---|
| GET | `/mylist?status=&fav=` | список с фильтрами |
| GET | `/mylist/summary` | счётчики по статусам |
| PUT/DELETE | `/mylist/{title_id}` | `{status, score?, episodes?, fav?, added?}` |
| GET | `/history?limit=` | история просмотров (последние ~30 тайтлов, свежие первыми; карточка + `watchedAt` + `progress`); запись — автоматически при PUT /players/progress |
| DELETE | `/history/{title_id}` | убрать тайтл из истории (крестик; прогресс «Продолжить просмотр» не трогает) |
| DELETE | `/history` | очистить историю целиком |
| GET/POST | `/comments/{kind}/{target_id}` | комментарии (kind: title/manga/collection/person/profile); один уровень вложенности, лайки, жалобы, спойлеры |
| GET/POST | `/collections` | подборки (публичные/личные) |
| PATCH/DELETE | `/collections/{id}` | правка |
| POST/DELETE | `/collections/{id}/items/{title_id}` | состав |
| GET | `/manga` | каталог манги (kind: manga/manhwa/manhua) |
| GET | `/manga/{id}` | карточка манги |
| PUT | `/manga/{id}/status` | статус чтения |
| GET | `/manga/my/list` | своя мангалист |
| GET | `/plus/plans`, `/plus/me` | тарифы Kuvion+ |

## api-url.json

Лаунчер публикует в репозиторий фронта файл:

```json
{"apiUrl": "https://xxx.trycloudflare.com", "updatedAt": "2026-12-02T12:00:00+00:00", "version": 1}
```

Фронт при старте читает его от корня своего origin и шлёт все запросы на
`apiUrl`. Публикация — GitHub Contents API, токен с правом записи в
`Kuvion/kuvion.github.io` в `.env` (`GITHUB_TOKEN`).
