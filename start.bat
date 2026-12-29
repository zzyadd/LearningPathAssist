@echo off
rem Double-click entry point — delegates to start.ps1 because cmd.exe
rem cannot use UNC paths (\\wsl.localhost\...) as working directories,
rem while PowerShell + Python handle them correctly.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
if errorlevel 1 pause
