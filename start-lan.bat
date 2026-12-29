@echo off
chcp 65001 >nul
title AutoChecklist Engine — LAN mode
cd /d "%~dp0"
echo ============================================
echo   AutoChecklist Engine — LAN / MOBILE mode
echo ============================================
echo.
echo This mode exposes the app to your local WiFi so your
echo PHONE or TABLET can open it in the browser and use the
echo laptop's power for all heavy processing.
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python was not found on this PC.
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo [setup] First run — installing dependencies...
  python -m pip install -r requirements.txt
)

if not exist "%LOCALAPPDATA%\AutoChecklist" mkdir "%LOCALAPPDATA%\AutoChecklist"
set "CHECKLISTVAULT_DB=%LOCALAPPDATA%\AutoChecklist\checklist_vault.db"

rem Find this PC's LAN IP so the phone knows what to open.
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do (
  for /f "tokens=1" %%b in ("%%a") do set "LANIP=%%b"
)
echo.
echo  ============================================
echo   ON YOUR PHONE (same WiFi) OPEN:
echo   http://%LANIP%:8000
echo  ============================================
echo.
echo Laptop:  http://localhost:8000
echo.
echo KEEP THIS WINDOW OPEN. Close it to stop.
echo NOTE: only use this on networks you trust (home WiFi).
echo.

start "" /min cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:8000"
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
pause
