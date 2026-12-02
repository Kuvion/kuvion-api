@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem === Kuvion API: запуск бэкенда локально (без GUI и туннеля) ===
rem Публичный доступ с публикацией ссылки - через launcher.pyw.

if not exist .env goto NOENV
if not exist .venv\Scripts\python.exe goto NOVENV

call .venv\Scripts\activate.bat
echo [kuvion] Проверяю зависимости...
python -m pip install -q -r requirements.txt
echo.
echo [kuvion] Бэкенд:   http://127.0.0.1:8000
echo [kuvion] Документ: http://127.0.0.1:8000/api/docs
echo [kuvion] Сайт ищет бэкенд по ссылке из api-url.json - для этого
echo [kuvion] запусти launcher.pyw и включи публикацию.
echo.
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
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
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
goto END

:NOPYTHON
echo [kuvion] Python не найден в PATH. Установи Python 3.11+ с python.org
echo [kuvion] и отметь галочку Add python.exe to PATH.
pause
goto END

:END
endlocal
