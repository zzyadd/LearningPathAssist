# AutoChecklist Engine — launcher (called by start.bat / start-lan.bat).
# PowerShell is used because cmd.exe refuses UNC working directories
# (\\wsl.localhost\...); PowerShell + Python handle them fine.
param([switch]$Lan)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  AutoChecklist Engine — local-first edition"
if ($Lan) { Write-Host "  MODE: LAN (phone/tablet can connect)" -ForegroundColor Yellow }
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""

# --- already running? just open the browser ---
try {
    Invoke-RestMethod -Uri "http://localhost:8000/api/health" -TimeoutSec 2 | Out-Null
    Write-Host "[ok] Server is ALREADY running — opening browser." -ForegroundColor Green
    Start-Process "http://localhost:8000"
    exit 0
} catch { }

# --- locate python ---
$py = $null
foreach ($name in @("python", "python3", "py")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $py = $cmd.Source; break }
}
if (-not $py) {
    Write-Host "[ERROR] Python was not found." -ForegroundColor Red
    Write-Host "Install Python 3.10+ from https://www.python.org/downloads/  (tick 'Add python.exe to PATH')"
    Read-Host "Press Enter to close"
    exit 1
}

# --- first-run dependency install ---
& $py -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[setup] First run — installing dependencies (one time only)..." -ForegroundColor Yellow
    & $py -m pip install -r "$PSScriptRoot\requirements.txt"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] pip install failed" -ForegroundColor Red
        Read-Host "Press Enter to close"; exit 1
    }
}

# --- local DB path (never inside a synced folder → avoids SQLite locks) ---
$dbDir = Join-Path $env:LOCALAPPDATA "AutoChecklist"
New-Item -ItemType Directory -Force -Path $dbDir | Out-Null
$env:CHECKLISTVAULT_DB = Join-Path $dbDir "checklist_vault.db"

$bind = if ($Lan) { "0.0.0.0" } else { "127.0.0.1" }

Write-Host ""
Write-Host "[ok] Backend will open at  http://localhost:8000" -ForegroundColor Green
if ($Lan) {
    $ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
           Where-Object { $_.PrefixOrigin -in @("Dhcp","Manual") -and $_.IPAddress -notlike "169.254.*" } |
           Select-Object -First 1).IPAddress
    Write-Host "" 
    Write-Host "  ============================================" -ForegroundColor Yellow
    Write-Host "   ON YOUR PHONE (same WiFi) OPEN:" -ForegroundColor Yellow
    Write-Host "   http://$ip`:8000" -ForegroundColor Yellow
    Write-Host "  ============================================" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "KEEP THIS WINDOW OPEN while using the app. Close it to stop." -ForegroundColor DarkGray
Write-Host ""

# open the browser a few seconds after the server boots
Start-Process powershell -WindowStyle Hidden -ArgumentList @(
    "-NoProfile", "-Command",
    "Start-Sleep -Seconds 4; Start-Process 'http://localhost:8000'")

& $py -m uvicorn backend.main:app --host $bind --port 8000

Read-Host "`nServer stopped. Press Enter to close"
