# AutoChecklist Engine

Local-first, self-hosted link ingestion & checklist engine.
**FastAPI + SQLite + background worker queue + dark-mode RTL web UI.**

Point it at ANY link, social post, course, GitHub repo, local file, or local
folder — it auto-detects the source, routes it to the right extractor,
generates tags / category / priority score / confidence, builds a hierarchical
checklist, and re-sorts the roadmap automatically.

## Project layout

```
├── backend/
│   ├── main.py        # FastAPI app — all endpoints, CORS, static UI mount
│   ├── router.py      # ingest pipeline: InspectResult + payload → item
│   ├── extractors.py  # per-source extractors (PDF/OCR, video/Whisper, …)
│   ├── workers.py     # SQLite-backed background job queue
│   ├── llm.py         # Ollama LLM provider + deterministic fallback
│   ├── models.py      # taxonomy, detection, scoring, pydantic models
│   └── db.py          # SQLite state + jobs tables
├── frontend/
│   └── index.html     # single-file dark RTL UI (no build step)
├── tests/
│   └── test_server.py # 19 pytest cases (network mocked)
├── requirements.txt
├── requirements-optional.txt   # OCR / Whisper heavy deps
└── README.md
```

## For end users (no terminal needed)

**Windows:** double-click **`start.bat`** — it auto-installs dependencies on
first run, starts the backend, and opens the browser at `localhost:8000`.
Keep the black window open while using the app.

**macOS:** double-click **`start.command`** (right-click → Open the first
time). **Linux/WSL:** run `./start.sh` once.

**Using your phone on the same WiFi (recommended):**
double-click **`start-lan.bat`** instead — it binds the server to your LAN
and prints your PC's IP. On the phone's browser open
`http://<PC-IP>:8000` (shown in the console window). The phone gets the
**full app** — every heavy job (OCR/Whisper/LLM/extraction) runs on the
laptop automatically; nothing is processed on the phone itself.
Only use LAN mode on networks you trust (home WiFi).

**Phone outside the house:** the backend isn't reachable, so the phone app
works in standalone mode — open `frontend/index.html` from the Syncthing
folder or import/export JSON via the Sync modal (Gist push/pull works in
mobile browsers). Items saved with `⏳ Pending` are processed automatically
when the laptop comes online.

**Offline / no backend:** double-click `index.html` (or
`frontend/index.html`) — the UI works fully standalone with localStorage +
Syncthing folder sync. Items captured while the backend is offline are
flagged `⏳ Pending` and automatically processed by the laptop/server the
moment it comes online (every 30 s the UI re-checks).

## Setup (developers)

```bash
cd AutoChecklist-Engine
python -m venv .venv
# Windows:      .venv\Scripts\activate
# WSL/Linux/mac: source .venv/bin/activate
pip install -r requirements.txt
# optional heavy extractors (see requirements-optional.txt):
pip install -r requirements-optional.txt
```

## Run

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

- Open **http://localhost:8000** — UI is served by the same app, or
- Double-click `frontend/index.html` — it auto-detects the API and falls back
  to localStorage + Syncthing folder sync when the server is offline.

### Optional env vars

```bash
export GITHUB_TOKEN=ghp_xxx        # GitHub API: 60/hr → 5000/hr
export OLLAMA_URL=http://localhost:11434
export OLLAMA_MODEL=llama3.1:8b    # local LLM for smart tagging (optional)
export CHECKLISTVAULT_DB=/path/to/checklist_vault.db
export PDF_MAX_PAGES=15            # OCR/text sampling cap
export VIDEO_MAX_SECONDS=600       # Whisper clip limit
export MAX_UPLOAD_MB=500           # upload cap for /api/ingest-file
```

## Auto-router coverage

| Input                          | Route                                    | Output confidence |
|--------------------------------|------------------------------------------|-------------------|
| `https://github.com/o/r`       | GitHub API: metadata + README + tree     | high (real text)  |
| YouTube video/playlist/channel | yt-dlp metadata + entries + captions; oEmbed fallback | high/partial |
| Web article                    | HTML → title, meta, headings, paragraphs, outbound links | high |
| LinkedIn/FB/Reddit/TikTok/Udemy/Coursera | public fetch attempt → else `needs_context` + links from pasted text | low |
| Local PDF (path or upload)     | PyMuPDF text → OCR fallback (pytesseract) → sampled pages | high if text |
| Local video                    | sibling .srt/.vtt → Whisper/faster-whisper → clip limit | high if transcript |
| Local folder (path)            | recursive scan → nested checklist items  | per content       |
| Raw text / title only          | no fetch — checklist from pasted lines   | low                |

## API

| Method | Path                  | Purpose                                   |
|--------|-----------------------|-------------------------------------------|
| GET    | `/api/health`         | liveness + LLM reachability               |
| GET    | `/api/state`          | full state (sections/items/watchlist)     |
| POST   | `/api/state`          | replace state                             |
| POST   | `/api/ingest`         | `{url, section_hint?, manual_text?, notes?, status?, effort?, priority_boost?}` → `{job_id}` |
| POST   | `/api/ingest-file`    | multipart file upload → `{job_id}`        |
| POST   | `/api/ingest-folder`  | `{path, ...}` server-local folder scan    |
| GET    | `/api/jobs/{id}`      | poll: `queued → running → done/error`     |
| POST   | `/api/resort`         | re-score + re-section + priority-sort all |
| PATCH  | `/api/items/{id}`     | partial item update                       |
| DELETE | `/api/items/{id}`     | delete item                               |
| GET    | `/api/export/markdown`| markdown export                           |
| POST   | `/api/gist/push`      | private GitHub Gist backup                |
| POST   | `/api/gist/pull`      | restore from Gist                         |
| GET    | `/api/search?q=`      | semantic-ish search (embeddings + TF-IDF) |
| GET    | `/api/packs`          | list Domain Packs + active                |
| POST   | `/api/packs/activate` | `{pack}` → re-tag & re-score all items    |
| GET    | `/api/packs/{id}/export` | export a pack as portable JSON         |
| POST   | `/api/packs/import`   | import a custom pack JSON                 |

Ingest is **asynchronous**: POST returns `job_id` immediately; poll
`GET /api/jobs/{id}` until `status == "done"` — the `result` contains the full
ingest payload (`item`, `suggested_section`, `duplicate`, `inspector`).

## Confidence & LLM

- `confidence: "high"` — real extracted text (transcript, OCR, README, article
  body, playlist entries). `"low"` — title/path only.
- **Ollama** (`llm.py`) optionally enriches tags/category/priority/checklist.
  If Ollama is not running or errors, the deterministic keyword engine is used
  silently — the pipeline never crashes.
- **Tag evidence**: every item stores `tagEvidence` — which keywords matched
  (or `llm`/`transcript` source) — shown as tooltips on tag badges.

## Semantic search (`search.py`)

`GET /api/search?q=...` blends two **free, local** layers:

1. **TF-IDF-lite** (pure Python, zero deps) — always available.
2. **Ollama embeddings** — `nomic-embed-text` (~274 MB, free) via
   `/api/embed`; cached in memory per item. If Ollama is down, TF-IDF alone
   is used. Override model with `EMBED_MODEL` env var.

In the UI: type in the search box and click the **🧠** button to switch to
semantic mode (server must be online).

## Domain Packs (`packs.py`)

Exportable scoring/tagging presets — plain JSON, zero cost:

- Built-ins: **General**, **Supply Chain & Operations**, **Finance & BI**,
  **AI & Data Engineering**.
- Packs only *add* keywords to existing taxonomy tags — priority math and
  caps stay consistent.
- Custom packs: `POST /api/packs/import` with
  `{"name": "...", "keywords": {"AI": ["..."]}}`, then activate via the
  toolbar dropdown (re-tags & re-scores every item instantly).
- Export any pack via `GET /api/packs/{id}/export` and share the JSON.

## Browser extension (`extension/`)

A free Manifest-V3 Chrome/Edge extension — no store, no cost:

1. `chrome://extensions` → enable **Developer mode** → **Load unpacked** →
   select the `extension/` folder.
2. Click the puzzle icon on any tab → the popup pre-fills the tab URL +
   selected text → **Send to ChecklistVault** posts to
   `http://localhost:8000/api/ingest` and polls the job to completion.
3. Requires the backend running (`uvicorn backend.main:app`).

Deep links also work without the extension:
`http://localhost:8000/?capture=<url>&text=<post text>` opens Quick Capture
pre-filled.

## Tests

```bash
pytest tests/ -v        # 23 tests, fully offline (network mocked)
```

## Windows / WSL notes

- Run from **WSL** or Windows — both work. For `yt-dlp` captions and Whisper,
  prefer WSL/Linux (better binary support).
- Local paths in ingest (`C:\Study\...`, `/home/...`) are resolved on the
  **server's** filesystem — the path must exist where uvicorn runs.
- File uploads (`/api/ingest-file`) are stored under `uploads/` and processed
  with page/time caps so OCR/Whisper jobs stay bounded.
