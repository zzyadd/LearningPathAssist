#!/usr/bin/env bash
# AutoChecklist Engine — one-click starter (Linux / WSL / macOS Terminal).
# Double-click start.command on macOS instead of running this manually.
set -e
cd "$(dirname "$0")"

PY=python3
command -v python3 >/dev/null 2>&1 || PY=python

echo "============================================"
echo "  AutoChecklist Engine — local-first edition"
echo "============================================"

if ! $PY -c "import fastapi, uvicorn" 2>/dev/null; then
  echo "[setup] First run — installing dependencies (one time only)..."
  $PY -m pip install -r requirements.txt
fi

# Local DB path — never inside a synced/network folder (avoids SQLite locks).
export CHECKLISTVAULT_DB="${CHECKLISTVAULT_DB:-$HOME/.local/share/autochecklist/checklist_vault.db}"
mkdir -p "$(dirname "$CHECKLISTVAULT_DB")"

echo ""
echo "[ok] Backend: http://localhost:8000"
echo "[ok] Opening browser automatically..."
echo "KEEP THIS TERMINAL OPEN while using the app. Ctrl+C to stop."
echo ""

( sleep 4
  if command -v xdg-open >/dev/null 2>&1; then xdg-open http://localhost:8000
  elif command -v open >/dev/null 2>&1; then open http://localhost:8000
  fi ) &

exec $PY -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
