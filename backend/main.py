"""AutoChecklist Engine — FastAPI API gateway.

Architecture (modular monolith, microservice-style boundaries):

    clients (browser / mobile / extension)
        │  HTTP/JSON
        ▼
    ┌─────────────────────────────────────────────────────────┐
    │  API GATEWAY  (this file)                                │
    │  CORS · lifecycle · router mounting · static UI          │
    └───────┬──────────┬──────────┬──────────┬────────────────┘
            │          │          │          │
      ┌─────▼───┐ ┌────▼────┐ ┌───▼────┐ ┌───▼──────────┐
      │ ingest │ │  jobs   │ │ state  │ │ catalog /    │
      │ router │ │ router  │ │ router │ │ packs/search │
      │        │ │         │ │        │ │ sync/export  │
      └───┬────┘ └────┬────┘ └───┬────┘ └───┬──────────┘
          │           │          │          │
    ┌─────▼───────────▼──────────▼──────────▼──────────────┐
    │  SERVICES (backend/*.py — single responsibility each) │
    │  extractors · router(pipeline) · llm · workers(queue) │
    │  folder_sync · packs · search · obsidian · db/models  │
    └──────────────────────────────────────────────────────┘

Bounded contexts communicate through:
  - synchronous function calls (extract → enrich → persist pipeline)
  - the SQLite-backed job queue in ``workers`` (async work)
  - the shared state document in ``db`` (single source of truth)

Run:  uvicorn backend.main:app --host 127.0.0.1 --port 8000
"""

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import db, folder_sync, packs, workers
from .api import (catalog, export, health, ingest, jobs, packs as packs_api,
                  search as search_api, state as state_api, sync, system)

app = FastAPI(title="AutoChecklist Engine", version="2.0")
app.add_middleware(
    CORSMiddleware,
    # Localhost-only CORS: the PAT in localStorage/settings is only exposed to
    # pages served from this machine. Non-browser clients send no Origin
    # header and are unaffected.
    # Localhost + private-LAN CORS: the UI may be opened from a phone on the
    # same WiFi (http://192.168.x.x:8000). Non-browser clients send no Origin
    # header and are unaffected. start-lan.bat opts into 0.0.0.0 binding.
    allow_origin_regex=(
        r"https?://(localhost|127\.0\.0\.1|\[::1\]"
        r"|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(:\d+)?"),
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "frontend")


@app.on_event("startup")
async def _startup():
    db.init_db()
    packs.init_from_state(db.get_state() or {})
    workers.start_worker()
    folder_sync.start()   # Syncthing folder bridge (mobile → laptop)


@app.on_event("shutdown")
async def _shutdown():
    await folder_sync.stop()
    await workers.stop_worker()


# ---------------------------------------------------------------------------
# API gateway — mount each bounded-context router
# ---------------------------------------------------------------------------
for _r in (health.router, state_api.router, ingest.router, jobs.router,
           catalog.router, packs_api.router, search_api.router,
           sync.router, export.router, system.router):
    app.include_router(_r)


# Serve the UI
try:
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="ui")
except Exception:
    pass
