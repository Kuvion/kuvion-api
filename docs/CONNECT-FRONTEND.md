# Подключение фронтенда (kuvion.github.io) к бэкенду

Это руководство описывает, как сайт на GitHub Pages получает данные из
kuvion-api, как всё запустить и что уже подключено (обновлено: 2026-12-03).

## Как это работает

```
Браузер ──► kuvion.github.io (статика, GitHub Pages)
   │
   ├── /api-url.json (лежит в репо фронта) ──► адрес API
   │     1. localStorage «kuvion_api_url» (ручное переопределение)
   │     2. api-url.json (публикует лаунчер: адрес туннеля Cloudflare)
   │     3. http://127.0.0.1:8000 (по умолчанию — локальный запуск)
   │
   └──► GET <api>/api/v1/spaces/<пространство>  (живые данные)
         └── недоступен/ошибка → демо-база kuvion-data.js (фолбэк)
```

- **CORS**: `CORS_ORIGINS` в `.env` (по умолчанию `https://kuvion.github.io`
  + localhost-порты для отладки). Для запросов «публичный HTTPS → локальный
  API» включён `allow_private_network=True` (Chrome Private/Local Network
  Access — без этого заголовка свежие Chrome блокируют запросы к 127.0.0.1
  со страниц github.io).
- **Туннель**: `scripts/launcher.py` (или GUI `launcher.pyw`) поднимает
  quick-tunnel Cloudflare, запускает uvicorn и публикует адрес в
  `api-url.json` репозитория фронта через GitHub API (`scripts/publish_url.py`).
  Сайт подхватывает новый адрес в течение ~минуты (после пересборки Pages
  + кэш `api-url.json`).
- **Фолбэк**: если бэкенд недоступен (или личная страница вернула 401 без
  входа), страница рисуется из демо-базы — сайт никогда не «белеет».
  Текущий режим виден в консоли: `KuvionData.mode` → `'live' | 'demo'`.

## Слой данных (assets/kuvion-data.js, v2)

- `KuvionData.api.<пространство>()` — Promise с живыми данными (демо-фолбэк
  внутри). Контракт каждого пространства = структура соответствующего блока
  демо-базы (см. docs/API.md).
- `KuvionData.part([...], fn)` / `KuvionData.start([...])` — boot-механика
  страниц: `start` параллельно грузит пространства, затем запускает части в
  порядке объявления, передавая в каждую её данные.
- `KuvionData.setApiUrl(url)` — из консоли: переопределить адрес API для
  текущего браузера (без правки api-url.json). `setApiUrl()` без аргумента —
  сброс.
- `KuvionData.loadAssets([...])` — последовательная догрузка скриптов
  (поиск/авторизация подключаются после инициализации страницы).

## Что подключено (живые данные)

| Страница | Пространство | Примечания |
|---|---|---|
| `/` | `home` | hero, ряды, «продолжить просмотр» (после входа) |
| `/catalog/` | `catalog` | фильтры `?type=` работают на клиенте |
| `/title/?id=<id>` | `title` + `colls` | без `?id` — самый популярный тайтл; hero заполняется из TP |
| `/manga/` | `manga` | |
| `/schedule/` | `schedule` | сетка недели из `KUV.grid` (демо-массив — фолбэк) |
| `/collections/` | `collections` + `colls` | |
| `/collections/new/` | `collnew` | до входа — демо-фолбэк (пул выбора тайтлов) |
| `/person/?id=<id>&mode=seiyuu\|people` | `person` | |
| `/mylist/` | `mylist` | 401 без входа → демо-фолбэк |

Остаются на демо-данных (следующие шаги): `/search/` (страница выдачи),
`/profile/`, `/notifications/`, `/settings/`, `/plus/`, полноэкранный
поиск (`kuvion-search.js` — локальный демо-индекс) и авторизация
(`kuvion-auth.js` — демо-вход; реальные эндпоинты `/api/v1/auth/*` готовы).

Карточки всех страниц теперь ведут на `/title/?id=<id>` (демо-заглушки
«только Атака титанов» убраны патчем).

## Запуск

### Вариант А — всё руками (без Docker)

```bash
# 1. PostgreSQL: либо сервис Windows (installer с postgresql.org), либо
#    docker compose up -d db
# 2. venv + зависимости
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
# 3. .env (см. .env.example): DATABASE_URL, SECRET_KEY, GITHUB_TOKEN
# 4. импорт старой базы (один раз)
python scripts/import_legacy.py --reset
python scripts/import_users.py
# 5. запуск с туннелем и публикацией адреса
python scripts/launcher.py
```

### Вариант Б — GUI-лаунчер

Двойной клик по `launcher.pyw` (нужен PySide6): поднимает сервер и туннель,
публикует адрес, живёт в трее, сам стартует с Windows.

### Проверка без туннеля (на своей машине)

Откройте сайт и один раз выполните в консоли браузера:

```js
KuvionData.setApiUrl('http://127.0.0.1:8000'); location.reload();
```

— сайт будет ходить в локальный API напрямую, минуя api-url.json.

## Пересборка фронтенда

Страницы kuvion.github.io генерируются скриптами сборки (черновики →
build_prod.py). После любой пересборки живые патчи слетают — запустите из
корня kuvion-api:

```bash
python tools/patch_frontend_live.py ../kuvion.github.io
```

Патчер (v3) переводит страницы на `KuvionData.part()/start()`, подключает
поиск/авторизику динамически, заменяет демо-навигацию на `/title/?id=` и
заполняет hero страницы тайтла. Список страниц — в начале скрипта.

## Дымовой тест бэкенда без старой базы

```bash
DATABASE_URL=sqlite+aiosqlite:///./test-live.db python scripts/seed_test_db.py
DATABASE_URL=sqlite+aiosqlite:///./test-live.db python -m uvicorn app.main:app
curl localhost:8000/api/v1/spaces/home
```
