@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PORT=8010"
set "PG_BIN=%~dp0local\pgsql16\pgsql\bin"
set "PGDATA=%~dp0local\pgdata"

rem === Kuvion API: остановка бэкенда и портативного PostgreSQL ===

echo [kuvion] Останавливаю API на порту %PORT% ...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /c:":%PORT% " ^| findstr /c:"LISTENING"') do taskkill /F /PID %%a >nul 2>nul

if exist "%PG_BIN%\pg_ctl.exe" (
  echo [kuvion] Останавливаю PostgreSQL ...
  "%PG_BIN%\pg_ctl.exe" -D "%PGDATA%" -m fast stop >nul 2>&1
)
echo [kuvion] Готово. Данные в local\pgdata сохранены.
pause
endlocal
