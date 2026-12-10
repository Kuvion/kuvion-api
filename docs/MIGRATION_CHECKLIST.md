# Чеклист миграции: старый сайт → kuvion-api

Выполняется на домашнем ПК, где лежат старые базы
(`F:\сайт\anime-site\catalog.db` ≈ 156 МБ и `cache.db` ≈ 42 МБ).
Оригиналы не изменяются: импортёры открывают их в режиме только чтение.

Контрольные цифры — из отчётов по старой базе (2026-12-01):
**56 431 тайтл, 54 070 с kp-id (95.8%), 994 anilibria, 2 394 kodik_link,
1 298 title-ключей, 5 пользователей, 25 546 людей, 26 586 составов.**

---

## 1. Окружение

```bat
git clone https://github.com/Kuvion/kuvion-api.git
cd kuvion-api
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

В `.env` задать:
- `DATABASE_URL` — PostgreSQL на localhost:5432 (kuvion/kuvion/kuvion).
  Без Docker: обычный установленный PostgreSQL (README, «Вариант A»).
  С Docker: `docker compose up -d`. Адрес один и тот же;
- `KINOPOISK_TOKEN` — один или несколько ключей через запятую (не обязательно
  для импорта, нужно для полноценного поиска — external search и гидратор);
- ключи можно не в .env: поддерживается старый `api_keys.json` со старого
  сайта (kinopoisk_unofficial.site_keys/builder_keys, poiskkino, tmdb,
  google — см. keys.example.json) и новый `keys.json`;
- остальное — по желанию (Kodik работает без токена).

Проверка: `.venv\Scripts\python -m pytest tests -q` — все тесты зелёные
(SMOKE/сервисы/провайдеры/импортёр).

## 2. Импорт каталога

```bat
set DATABASE_URL=postgresql+asyncpg://kuvion:kuvion@localhost:5432/kuvion
.venv\Scripts\python -m scripts.import_legacy --db "F:\сайт\anime-site\catalog.db" ^
    --cache-db "F:\сайт\anime-site\cache.db" --with-staff
```

Что делает и что должно получиться (контроль после запуска):

| Метрика | Ожидание |
|---|---|
| titles | **56 431** (все строки старой title_catalog) |
| ext_ids | ≈ **103 500** (54 070 kp + 46 602 imdb + 2 875 tmdb + 60 kodik + 994 anilibria) |
| kodik_links | **2 394** |
| anilibria | **994** |
| pending_review | ≈ 103 (пустой/нераспознанный тип — старые `type` не разобраны) |
| persons | **25 546** (только с --with-staff) |
| roles | **26 586** |

Ошибки вида `! kp:…: …` в stderr — битые строки старой базы; их список
сохранить и пересмотреть (ожидается единицы, не тысячи).

Отдельные известные особенности старой базы, обработанные автоматически:
- дубль `kinopoisk_id=1008482` у двух записей — обе попадут в каталог
  (kp не уникален по дизайну: сезоны);
- `title:`-ключи с годом `null` — переносятся как есть;
- `kodik_id` почти пуст (60) — плеер строится на `kodik_link`.

## 3. Импорт пользователей

```bat
.venv\Scripts\python -m scripts.import_users --cache-db "F:\сайт\anime-site\cache.db"
```

- 5 аккаунтов: ник переносится в `handle` (транслит при необходимости),
  email/Google-ID — как есть;
- пароли переносятся как `legacy_hash`: вход проверит sha256(salt+pw),
  sha256(pw+salt), sha256(pw) и pbkdf2; при успехе хэш заменяется на bcrypt.
  Если ни один алгоритм не подошёл — пользователю потребуется сброс пароля;
- `library_json`/`progress_json` → `list_status`/`watch_progress`; старые
  ключи (kp:…) резолвятся по `titles.slug`;
- нераспознанные записи и история просмотров выгружаются в
  `legacy_state_report.json` — прислать этот файл в чат для разбора.

## 4. Проверка после импорта

```bat
.venv\Scripts\python -m scripts.launcher
```

Или без туннеля:

```bat
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Проверки в браузере/консоли:

```bash
curl http://127.0.0.1:8000/api/v1/health
curl "http://127.0.0.1:8000/api/v1/titles?limit=5"
curl "http://127.0.0.1:8000/api/v1/titles/by-key/kp:258621"        # Блич
curl "http://127.0.0.1:8000/api/v1/titles/by-external/kinopoisk/412344"  # Менталист
curl "http://127.0.0.1:8000/api/v1/spaces/home"
curl "http://127.0.0.1:8000/api/v1/spaces/title?id=kp:258621"
curl "http://127.0.0.1:8000/api/v1/search?q=титан"
```

Ожидания: health ok; в каталоге ~56К тайтлов; by-key находит Блича с
Kodik-плеером; spaces отдают структуры контракта фронта.

## 5. Известные проблемы и что с ними делать

1. **Kodik недоступен с ПК напрямую** (TCP timeout на kodik-api.com —
   зафиксировано пробником). Решение: `KODIK_PROXY=http://host:port` в `.env`
   (рабочий прокси). Импортёру это не мешает: ссылки уже в старой базе.
2. **Anilibria v3 мертва** — уже учтено: провайдер ходит на
   `aniliberty.top/api/v1`.
3. **Типы «Фильм» у сериалов** (старая база: Менталист и др.) — честно
   переносятся; исправление — гидратором по данным Кинопоиска (следующий шаг).
4. **2 361 тайтл без kp-id** (880 tmdb, 857 anilibria, 464 title, 158 imdb,
   2 kodik) — переносятся как есть; сшивка с Shikimori — задача гидратора.

## 6. Что дальше (после успешного импорта)

- гидратор: дозаполнение карточек Shikimori (аниме: франшизы, таймлайны,
  сэйю) и Кинопоиском (рейтинги, описания, люди);
- подключение фронтенда: заменить тела `KuvionData.api.*` на fetch
  `/api/v1/spaces/...`;
- лаунчер в автозапуск + `GITHUB_TOKEN` для публикации `api-url.json`.
