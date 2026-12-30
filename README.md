# ChecklistVault — AutoChecklist Engine

**Local-first learning-resource hub.** Paste any link — a YouTube video or
playlist, a GitHub repo, an article, a PDF, a local video, a folder — and the
engine fetches the *actual content*, analyzes it, tags it, scores it, builds a
hierarchical checklist, and slots it into an auto-organized roadmap.

FastAPI + SQLite + background job queue + single-file RTL web UI.
No build step. No accounts. No cloud lock-in. Works fully offline.

![stack](https://img.shields.io/badge/FastAPI-0.110+-009688?logo=fastapi&logoColor=white)
![python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)
![sqlite](https://img.shields.io/badge/SQLite-WAL%20mode-003B57?logo=sqlite&logoColor=white)
![tests](https://img.shields.io/badge/tests-49%20passing-brightgreen)

---

## ✨ What it does

| Capability | Detail |
|---|---|
| **Deep content analysis** | Real extraction per source: YouTube captions (yt-dlp), GitHub README+tree, article body/headings, Reddit posts, PDF text+OCR, Whisper transcription for local video, recursive folder scan |
| **AI enrichment** | LLM writes a precise `description`, an analytical `summary`, sub-step `checklist` mirroring the resource's real structure, `tags`, `category`, `effort`, `priority` — plus rich metadata: `level` (beginner→expert), `subject`, `frameworks[]`, `tools[]`, `provider` |
| **Auto-categorization** | Deterministic keyword taxonomy + optional LLM section planner that designs 3–8 learning stages and remaps every item — open-ended topics, not fixed buckets |
| **Trusted Creators** | Register a person/org once with YouTube + website + X + LinkedIn links; every matching resource gets a ⭐ badge and a priority boost, and lands in the **Favorites** tab |
| **Bulk capture** | Paste many links at once — each becomes a full ingest job with live `n/total` progress |
| **Bookmarks import** | Netscape `bookmarks.html` export → folders become sections, links become items flagged for deep reprocessing |
| **Async job pipeline** | Every heavy operation (OCR, Whisper, LLM, playlist expansion) runs in a SQLite-backed queue — UI never blocks, failures surface immediately |
| **Multi-device sync** | Syncthing folder bridge (File System Access API), private GitHub Gist push/pull, localStorage fallback — captures made on a phone get `pendingProcess` and are fully processed when the laptop comes online |
| **Semantic search** | TF-IDF always on + optional Ollama `nomic-embed-text` embeddings blended in |
| **Progress everywhere** | Every long operation (capture, ingest, reprocess, re-organize, sync) shows a persistent progress bar with a **⏹ stop** button — no silent toasts |
| **Refresh-proof operations** | In-flight work is registered in `state.activeOps` (localStorage + Syncthing + server) — a page refresh never loses it: server jobs resume polling, the browser AI loop resumes skipping finished items. **🧹 Free AI** unloads the engine and frees VRAM |
| **Offline-first UI** | Single `index.html`, zero build step, works from `file://` — auto-detects the API and degrades gracefully |

---

## 🧠 AI engine selection (automatic, per feature)

Two inference engines, **no training / fine-tuning anywhere — inference only**.
The app picks the optimal one automatically:

| Situation | Engine used |
|---|---|
| Ollama reachable (`llama3.1:8b`) | **Server-side LLM** — deepest path: enrich + section planner + creator matching, works even with the browser closed |
| WebLLM already loaded in tab | **Browser LLM** (Qwen3-4B, ~3.4 GB via WebGPU) — real AI without a download |
| Neither available | **Deterministic engine** — keyword taxonomy, scoring, sectioning still fully works |

WebLLM weights are only downloaded when the user enabled AI **and** no server
LLM exists — never burned just for a re-organize. VRAM is freed on page
refresh. The 🧠 button label always shows which engine is active.

---

## 🏗️ Architecture — modular monolith

```
clients (browser / phone / extension)
        │  HTTP/JSON
        ▼
┌──────────────────────────────────────────────┐
│  API GATEWAY — backend/main.py (~90 lines)    │
│  CORS · lifecycle · router composition · UI   │
└──┬──────┬──────┬──────┬──────┬───────────────┘
   │      │      │      │      │
 ingest jobs state catalog packs search sync export
   │      │      │      │      │      │      │
   └──────┴──────┴──────┴──────┴──────┴──────┘
        SERVICES — each a bounded context
  extractors · router (pipeline) · llm · workers (queue)
  folder_sync · packs · search · obsidian · db/models
```

- **`backend/api/`** — 9 thin routers, one per bounded context. Same
  contracts whether the "service" is in-process or swapped for a remote one.
- **`backend/workers.py`** — SQLite-backed job queue (`queued → running →
  done/error`); jobs survive restarts, pollable via `/api/jobs/{id}`.
- **`backend/router.py`** — the ingest pipeline: `InspectResult + payload →
  item` (dedupe, metadata merge, section suggestion, checklist build).
- **`backend/models.py`** — taxonomy, platform/type detection, deterministic
  scoring, rich-metadata extraction, creator matching, pydantic models.
- **`backend/llm.py`** — Ollama provider + structured prompts; every call has
  a deterministic fallback so the pipeline never hard-fails.

## 📁 Project layout

```
├── backend/
│   ├── main.py          # FastAPI gateway: CORS, lifecycle, router mount, static UI
│   ├── api/             # bounded-context routers
│   │   ├── health.py    # liveness + LLM/Ollama reachability
│   │   ├── state.py     # state document get/replace (+ creators merge)
│   │   ├── ingest.py    # url / file-upload / folder ingest → job_id
│   │   ├── jobs.py      # job queue polling + process-item/pending/reorganize
│   │   ├── catalog.py   # item patch/delete, resort, re-categorize
│   │   ├── packs.py     # domain-pack list/activate/import/export
│   │   ├── search.py    # TF-IDF + embeddings search
│   │   ├── sync.py      # gist push/pull, obsidian export
│   │   └── export.py    # markdown export
│   ├── extractors.py    # per-source extractors (YouTube/GitHub/web/PDF/OCR/video/folder)
│   ├── router.py        # ingest pipeline → item
│   ├── workers.py       # SQLite job queue + enrich/reprocess workers
│   ├── llm.py           # Ollama LLM provider + prompts + deterministic fallback
│   ├── models.py        # taxonomy, detection, scoring, metadata, pydantic models
│   ├── db.py            # SQLite state + jobs tables (WAL)
│   ├── folder_sync.py   # Syncthing folder replica merge
│   ├── search.py        # TF-IDF-lite + Ollama embeddings blend
│   ├── packs.py         # domain-pack presets
│   └── obsidian.py      # Obsidian vault export
├── frontend/
│   └── index.html       # single-file dark RTL UI (no build step)
├── extension/
│   └── manifest.json    # Manifest-V3 Chrome/Edge "send to ChecklistVault"
├── tests/
│   ├── test_server.py   # API unit tests (network mocked)
│   └── test_e2e.py      # end-to-end: CRUD, ingest lifecycle, sync merge,
│                        # rich metadata, creators/favorites, security checks
├── START-HERE/          # one-click launchers (Win/macOS/Linux/Android/LAN)
├── requirements.txt
├── requirements-optional.txt  # OCR / Whisper heavy deps (graceful degradation)
└── README.md
```

## 🚀 Quick start

### End users (no terminal)

| Platform | Do this |
|---|---|
| **Windows** | Double-click `START-HERE/1-Windows-START.bat` (or `start.bat`) — auto-installs deps on first run, starts the backend, opens the browser |
| **macOS** | Double-click `START-HERE/2-macOS-START.command` (right-click → Open first time) |
| **Linux/WSL** | `./START-HERE/3-Linux-START.sh` once |
| **Phone on same WiFi** | `START-HERE/5-Windows-LAN-START.bat` on the PC → open `http://<PC-IP>:8000` on the phone — **full app**, all heavy jobs run on the laptop |
| **Anywhere / offline** | Open `frontend/index.html` directly — standalone mode with localStorage + Syncthing folder sync; `⏳ Pending` items auto-process when the laptop comes online |

### Developers

```bash
git clone https://github.com/zzyadd/LearningPathAssist.git
cd LearningPathAssist
python -m venv .venv
# Windows:      .venv\Scripts\activate
# WSL/Linux/mac: source .venv/bin/activate
pip install -r requirements.txt
# optional heavy extractors (see requirements-optional.txt):
pip install -r requirements-optional.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000
# → http://localhost:8000
```

### Optional env vars

```bash
export GITHUB_TOKEN=ghp_xxx        # GitHub API: 60/hr → 5000/hr
export OLLAMA_URL=http://localhost:11434
export OLLAMA_MODEL=llama3.1:8b    # server-side LLM (optional)
export CHECKLISTVAULT_DB=/path/to/checklist_vault.db
export PDF_MAX_PAGES=15            # OCR/text sampling cap
export VIDEO_MAX_SECONDS=600       # Whisper clip limit
export MAX_UPLOAD_MB=500           # upload cap for /api/ingest-file
```

## 🔌 API

Ingest is **asynchronous**: `POST` returns `{job_id}` immediately; poll
`GET /api/jobs/{id}` until `status == "done"` — `result` carries the full
payload (`item`, `suggested_section`, `duplicate`, `inspector`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness + LLM reachability |
| GET/POST | `/api/state` | full state document (sections/items/watchlist/creators) |
| POST | `/api/ingest` | `{url, manual_text?, notes?, status?, effort?, priority_boost?}` → `{job_id}` |
| POST | `/api/ingest-file` | multipart file upload → `{job_id}` |
| POST | `/api/ingest-folder` | `{path, ...}` server-local folder scan |
| GET | `/api/jobs/{id}` | poll: `queued → running → done/error/cancelled` |
| POST | `/api/jobs/{id}/cancel` | cooperative cancel — worker stops between items, partial progress kept |
| POST | `/api/process-item/{id}` | re-run the full pipeline on one item |
| POST | `/api/process-pending` | queue all `pendingProcess` items (mobile captures) |
| POST | `/api/reorganize` | LLM/deterministic re-tag + re-section + remap all items |
| POST | `/api/resort` | re-score + priority-sort all items |
| PATCH/DELETE | `/api/items/{id}` | partial update / delete (whitelisted fields) |
| GET | `/api/search?q=` | TF-IDF + optional embeddings search |
| GET | `/api/packs` · POST `/api/packs/activate` · GET `/api/packs/{id}/export` · POST `/api/packs/import` | domain-pack presets |
| POST | `/api/gist/push` · `/api/gist/pull` | private GitHub Gist backup/restore |
| POST | `/api/obsidian/export` | export vault to an Obsidian folder |
| GET | `/api/export/markdown` | markdown export |

## 🧪 Tests

```bash
pytest tests/ -v    # 49 tests, fully offline (network mocked)
```

`test_e2e.py` covers the full lifecycle end-to-end: state CRUD roundtrip,
ingest → job → item, level/framework/tool detection, creator matching and
favorite boost, resort re-categorization, packs/search/export, job lifecycle,
folder-merge with creators — plus security checks (schema validation 422,
PATCH field whitelist, upload size cap 413, CORS whitelist, no secrets in
exports) and a frontend smoke test verifying feature wiring.

## 🧩 Browser extension

Manifest-V3 Chrome/Edge extension in `extension/` — no store, no cost:
`chrome://extensions` → Developer mode → **Load unpacked** → select
`extension/`. The popup pre-fills the current tab URL + selected text and
posts to `/api/ingest`, polling the job to completion.
Deep links also work without it: `http://localhost:8000/?capture=<url>&text=<post>`.

## 📝 Notes

- **YouTube**: real playlist/channel expansion + captions need `yt-dlp`
  (`pip install yt-dlp`, already in requirements); without it, oEmbed
  fallback gives title + author only.
- **Local paths** in ingest are resolved on the **server's** filesystem.
- **Uploads** land in `uploads/` (git-ignored) and are processed under
  page/time caps so OCR/Whisper jobs stay bounded.
- **Windows / WSL**: both work; prefer WSL/Linux for yt-dlp captions and
  Whisper (better binary support).
