@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem === Kuvion API: запуск бэкенда локально, без Docker ===
rem PostgreSQL 16 — портативный, лежит в local\pgsql16, данные в local\pgdata.
rem Публичный доступ с публикацией ссылки — через launcher.pyw.

set "PORT=8010"
set "PG_BIN=%~dp0local\pgsql16\pgsql\bin"
set "PGDATA=%~dp0local\pgdata"
set "PGPORT=5433"

if not exist .env goto NOENV
if not exist .venv\Scripts\python.exe goto NOVENV
if not exist "%PG_BIN%\pg_ctl.exe" goto NOPG

rem --- PostgreSQL: поднимаем кластер, если ещё не запущен ---
"%PG_BIN%\pg_isready.exe" -h 127.0.0.1 -p %PGPORT% >nul 2>&1
if errorlevel 1 (
  echo [kuvion] Запускаю PostgreSQL на 127.0.0.1:%PGPORT% ...
  "%PG_BIN%\pg_ctl.exe" -D "%PGDATA%" -l "%PGDATA%\server.log" -w start
  if errorlevel 1 (
    echo [kuvion] ОШИБКА: PostgreSQL не стартовал. Смотрите %PGDATA%\server.log
    pause
    goto END
  )
) else (
  echo [kuvion] PostgreSQL уже запущен на 127.0.0.1:%PGPORT%
)

call .venv\Scripts\activate.bat
echo [kuvion] Проверяю зависимости...
python -m pip install -q -r requirements.txt
echo.
echo [kuvion] Бэкенд:   http://127.0.0.1:%PORT%
echo [kuvion] Документ: http://127.0.0.1:%PORT%/api/docs
echo [kuvion] Сайт ищет бэкенд по ссылке из api-url.json - для этого
echo [kuvion] запусти launcher.pyw и включи публикацию.
echo.
python -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
goto END

:NOENV
echo [kuvion] Файл .env не найден. Копирую из .env.example...
copy /y .env.example .env >nul
echo [kuvion] ВАЖНО: заполни .env - DATABASE_URL и SECRET_KEY обязательны.
echo [kuvion] После правки запусти start-kuvion.cmd снова.
pause
goto END

:NOVENV
echo [kuvion] Виртуальное окружение .venv не найдено. Создаю...
where python >nul 2>nul
if errorlevel 1 goto NOPYTHON
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -q --upgrade pip
echo [kuvion] Окружение создано, ставлю зависимости - до 3 минут...
python -m pip install -q -r requirements.txt
echo [kuvion] Готово, запускаю бэкенд...
python -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
goto END

:NOPG
echo [kuvion] Не найден портативный PostgreSQL: local\pgsql16\pgsql\bin\pg_ctl.exe
echo [kuvion] Скачайте postgresql-16.*-windows-x64-binaries.zip с enterprisedb.com
echo [kuvion] и распакуйте так, чтобы получилось local\pgsql16\pgsql\bin
pause
goto END

:NOPYTHON
echo [kuvion] Python не найден в PATH. Установи Python 3.11+ с python.org
echo [kuvion] и отметь галочку Add python.exe to PATH.
pause
goto END

:END
endlocal
