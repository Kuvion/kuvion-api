@echo off
setlocal
chcp 65001 >nul
set PORT=8000

rem === Kuvion API: остановка бэкенда на порту %PORT% ===

echo [kuvion] Ищу процесс на порту %PORT% ...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /c:":%PORT% " ^| findstr /c:"LISTENING"') do taskkill /F /PID %%a >nul 2>nul
echo [kuvion] Готово.
pause
endlocal
