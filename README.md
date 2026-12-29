# ChecklistVault — Local Link Ingestion & Checklist Engine

Local-first learning hub: a dark-mode single-file UI (`index.html`) backed by a
small FastAPI + SQLite ingestion engine (`server.py`). Everything runs on your
machine — no accounts, no external database.

## Setup (one time)

```bash
cd LearningPathAssist
python -m venv .venv          # optional but recommended
# Windows:  .venv\Scripts\activate
# Linux/mac: source .venv/bin/activate
pip install -r requirements.txt
```

> `yt-dlp` is optional. If installed, YouTube playlists/channels are fully
> decomposed into real video checklists. Without it, YouTube falls back to
> oEmbed (title + author only).

## Run

```bash
uvicorn server:app --host 127.0.0.1 --port 8000
```

Then either:

- Open **http://localhost:8000** — the UI is served by the same server, or
- Double-click `index.html` — it auto-detects the API at
  `http://localhost:8000` and uses it when online (falls back to pure
  localStorage + Syncthing folder sync when offline).

Optional env vars:

```bash
export GITHUB_TOKEN=ghp_xxx   # raises GitHub API rate limit 60/hr → 5000/hr
export CHECKLISTVAULT_DB=/path/to/checklist_vault.db
```

## API

| Method | Path               | Purpose                                  |
|--------|--------------------|------------------------------------------|
| GET    | `/api/health`      | liveness                                 |
| GET    | `/api/state`       | full app state (sections/items/watchlist)|
| POST   | `/api/state`       | replace state (UI sync / import)         |
| POST   | `/api/ingest`      | inspect a link & create a checklist item |
| GET    | `/api/export/markdown` | markdown export                       |
| POST   | `/api/gist/push`   | push state to a private GitHub Gist      |
| POST   | `/api/gist/pull`   | pull state from a GitHub Gist            |

### `POST /api/ingest`

```json
{ "url": "https://github.com/owner/repo",
  "section_hint": "optional",
  "manual_text": "paste social post text / lesson lines here",
  "notes": "optional notes",
  "status": "Inbox", "effort": "30m", "priority_boost": 0 }
```

Response includes the created `item` (with auto tags, category, priority
score, hierarchical checklist), `suggested_section`, `duplicate` (if the URL
was already saved), `status` (`ok` / `partial` / `needs_manual_paste`), and an
`inspector` summary of what was fetched.

## Inspector coverage

- **GitHub** — repo metadata + README summary via the public API
- **YouTube** — video vs playlist vs channel; real entry list via `yt-dlp`,
  oEmbed fallback
- **Articles/Web** — `<title>`, meta description, h1/h2 headings, outbound links
- **Social/Courses** (LinkedIn, Facebook, TikTok, Reddit, Udemy, Coursera) —
  Reddit via public JSON; the rest return `needs_manual_paste` and extract
  links from `manual_text` (login walls can't be bypassed server-side either)
- **Local paths** — no fetch; checklist built from pasted file lists

CORS is fully open for local HTML access.
