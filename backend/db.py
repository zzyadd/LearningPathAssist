"""SQLite persistence: app state document + background job queue."""

import json
import os
import sqlite3

DB_PATH = os.environ.get(
    "CHECKLISTVAULT_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "checklist_vault.db"))


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # safer concurrent access
    return conn


def default_settings():
    return {"gistToken": "", "gistId": "", "autoTagEnabled": True,
            "lastSyncedAt": None, "aiEnabled": False, "aiModel": "",
            "llmEnabled": True, "syncFolderPath": ""}


def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS app_state
                     (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS jobs
                     (id TEXT PRIMARY KEY, status TEXT NOT NULL,
                      kind TEXT NOT NULL, payload TEXT NOT NULL,
                      result TEXT, error TEXT, attempts INTEGER DEFAULT 0,
                      created_at TEXT, updated_at TEXT)""")
        # migrate older DBs that lack the attempts column
        cols = [r["name"] for r in c.execute("PRAGMA table_info(jobs)").fetchall()]
        if "attempts" not in cols:
            c.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER DEFAULT 0")
    if get_state() is None:
        save_state({"version": "1.0", "settings": default_settings(),
                    "sections": [], "items": [], "watchlist": [],
                    "creators": []})


def get_state():
    with db() as c:
        row = c.execute(
            "SELECT value FROM app_state WHERE key='main'").fetchone()
    return json.loads(row["value"]) if row else None


def save_state(state):
    # updatedAt is the conflict-detection timestamp for multi-writer sync
    # (SQLite is the source of truth when the backend is online).
    from .models import now_iso
    state["updatedAt"] = now_iso()
    with db() as c:
        c.execute("INSERT OR REPLACE INTO app_state (key,value) VALUES ('main',?)",
                  (json.dumps(state, ensure_ascii=False),))


# ---------------- job queue (SQLite-backed) ----------------

def create_job(kind, payload):
    from .models import uid, now_iso
    jid = uid("job")
    with db() as c:
        c.execute("""INSERT INTO jobs (id,status,kind,payload,created_at,updated_at)
                     VALUES (?,?,?,?,?,?)""",
                  (jid, "queued", kind, json.dumps(payload, ensure_ascii=False),
                   now_iso(), now_iso()))
    return jid


def get_job(jid):
    with db() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"] or "{}")
    d["result"] = json.loads(d["result"]) if d["result"] else None
    return d


def set_job(jid, status, result=None, error=None):
    from .models import now_iso
    with db() as c:
        c.execute("""UPDATE jobs SET status=?, result=?, error=?, updated_at=?
                     WHERE id=?""",
                  (status,
                   json.dumps(result, ensure_ascii=False) if result is not None else None,
                   error, now_iso(), jid))


def fail_job(jid, error):
    """Record a job failure with ONE automatic retry, then mark 'failed'.
    Prevents a poison job from looping forever while giving transient
    network/OCR hiccups a second chance."""
    from .models import now_iso
    with db() as c:
        row = c.execute("SELECT attempts FROM jobs WHERE id=?", (jid,)).fetchone()
        attempts = (row["attempts"] if row else 0) + 1
        status = "queued" if attempts < 2 else "failed"
        c.execute("""UPDATE jobs SET status=?, error=?, attempts=?, updated_at=?
                     WHERE id=?""",
                  (status, error, attempts, now_iso(), jid))
