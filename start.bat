@echo off
chcp 65001 >nul
title AutoChecklist Engine
cd /d "%~dp0"
echo ============================================
echo   AutoChecklist Engine — local-first edition
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python was not found on this PC.
  echo Install Python 3.10+ from https://www.python.org/downloads/
  echo ^(tick "Add python.exe to PATH" during setup^)
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo [setup] First run — installing dependencies ^(one time only^)...
  python -m pip install -r requirements.txt
  if errorlevel 1 ( echo [ERROR] pip install failed & pause & exit /b 1 )
)

rem Keep the SQLite DB on a fast local path — NOT inside synced folders,
rem to avoid "database is locked" errors over network/WSL paths.
if not exist "%LOCALAPPDATA%\AutoChecklist" mkdir "%LOCALAPPDATA%\AutoChecklist"
set "CHECKLISTVAULT_DB=%LOCALAPPDATA%\AutoChecklist\checklist_vault.db"

echo [ok] Backend will open at  http://localhost:8000
echo [ok] Opening your browser automatically...
echo.
echo KEEP THIS WINDOW OPEN while using the app. Close it to stop.
echo.

rem Open the browser a few seconds after the server boots.
start "" /min cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:8000"

python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
pause
