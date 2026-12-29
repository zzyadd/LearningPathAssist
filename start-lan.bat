@echo off
rem LAN mode — phone/tablet on same WiFi can open http://<PC-IP>:8000
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -Lan
if errorlevel 1 pause
