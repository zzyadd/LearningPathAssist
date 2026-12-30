"""AutoChecklist Engine — FastAPI application.

All ingest work runs on a background worker queue (SQLite-backed), so heavy
extractors (PDF OCR, Whisper, LLM) never block requests.

Run:  uvicorn backend.main:app --host 127.0.0.1 --port 8000
"""

import json
import os
import time

import httpx
from fastapi import FastAPI, UploadFile, File, Form
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (db, extractors, folder_sync, llm, obsidian, packs, router,
               search, workers)
from .db import get_state, save_state, default_settings
from .models import (EFFORTS, STATUSES, GistReq, IngestReq, StateReq,
                     compute_priority, level_for, now_iso, refresh_priority,
                     suggest_section, tag_evidence, uid)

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
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "500")) * 1024 * 1024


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
# Health / state
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True, "ts": now_iso(),
            "llm": {"enabled": True, "reachable": llm.llm_available(),
                    "model": llm.OLLAMA_MODEL}}


@app.get("/api/state")
def api_get_state():
    st = get_state()
    if st is None:
        st = {"version": "1.0", "settings": default_settings(),
              "sections": [], "items": [], "watchlist": []}
    return st


@app.post("/api/state")
def api_save_state(req: StateReq):
    st = req.state
    st.setdefault("version", "1.0")
    st.setdefault("settings", default_settings())
    st.setdefault("sections", [])
    st.setdefault("items", [])
    st.setdefault("watchlist", [])
    packs.init_from_state(st)   # keep keyword overlay in sync with settings
    save_state(st)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Ingest — everything goes through the background queue
# ---------------------------------------------------------------------------
@app.post("/api/ingest")
def api_ingest(req: IngestReq):
    """Queue a URL / raw text / local path for ingestion."""
    if not (req.url or "").strip() and not (req.manual_text or "").strip():
        return JSONResponse({"ok": False, "error": "url or manual_text required"},
                            status_code=400)
    jid = workers.enqueue("url", req.dict())
    return {"ok": True, "job_id": jid}


@app.post("/api/ingest-file")
async def api_ingest_file(
    file: UploadFile = File(...),
    url: str = Form(""),
    manual_text: str = Form(""),
    notes: str = Form(""),
    status: str = Form(""),
    effort: str = Form(""),
    priority_boost: int = Form(0),
):
    """Upload a local file (PDF/video/text) → queued extraction job."""
    safe = "".join(ch for ch in (file.filename or "upload.bin")
                   if ch.isalnum() or ch in "._- ()")[:120]
    dest = os.path.join(workers.UPLOAD_DIR, f"{uid('up')}_{safe}")
    size = 0
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                f.close()
                os.remove(dest)
                return JSONResponse(
                    {"ok": False,
                     "error": f"file exceeds {MAX_UPLOAD_BYTES//(1024*1024)}MB limit"},
                    status_code=413)
            f.write(chunk)
    payload = {
        "url": url or file.filename or "",
        "manual_text": manual_text, "notes": notes,
        "status": status or None, "effort": effort or None,
        "priority_boost": priority_boost,
        "kind": "file",
        "stored_path": dest,
        "original_name": file.filename or safe,
    }
    jid = workers.enqueue("file", payload)
    return {"ok": True, "job_id": jid}


@app.post("/api/ingest-folder")
def api_ingest_folder(payload: dict):
    """Queue a server-local folder scan: {path, manual_text?, ...}"""
    path = (payload.get("path") or payload.get("url") or "").strip()
    if not path:
        return JSONResponse({"ok": False, "error": "path required"},
                            status_code=400)
    payload["kind"] = "folder"
    jid = workers.enqueue("folder", payload)
    return {"ok": True, "job_id": jid}


@app.get("/api/jobs")
def api_jobs(limit: int = 20):
    """Recent jobs — lets the UI show queued/running/failed/retry states."""
    with db.db() as c:
        rows = c.execute(
            "SELECT id,status,kind,error,attempts,created_at,updated_at "
            "FROM jobs ORDER BY created_at DESC LIMIT ?", (min(limit, 100),)
        ).fetchall()
    return {"ok": True, "jobs": [dict(r) for r in rows]}


@app.post("/api/reorganize")
def api_reorganize():
    """Server-side AI re-organize: LLM-enrich + re-section + re-score every
    item on the laptop (Ollama). The UI uses this when the in-browser
    WebLLM engine isn't loaded — e.g. phones/tablets."""
    jid = workers.enqueue("enrich", {})
    return {"ok": True, "job_id": jid}


@app.post("/api/process-item/{item_id}")
def api_process_item(item_id: str):
    """Queue a reprocess job for one item (re-extract + re-tag + re-score).
    Used for pending mobile captures and the manual re-process button."""
    st = get_state()
    if not st or not any(i.get("id") == item_id
                         for i in st.get("items", [])):
        return JSONResponse({"ok": False, "error": "item not found"},
                            status_code=404)
    jid = workers.enqueue("reprocess", {"item_id": item_id})
    return {"ok": True, "job_id": jid}


@app.post("/api/process-pending")
def api_process_pending():
    """Queue reprocess jobs for every item flagged pendingProcess — e.g.
    links captured on a phone that synced over but couldn't be processed
    there. The laptop does the heavy lifting when it comes online."""
    st = get_state()
    if not st:
        return JSONResponse({"ok": False, "error": "no state"}, status_code=404)
    ids = [i["id"] for i in st.get("items", []) if i.get("pendingProcess")]
    jids = [workers.enqueue("reprocess", {"item_id": i}) for i in ids]
    return {"ok": True, "queued": len(jids), "job_ids": jids}


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    job = db.get_job(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "job not found"},
                            status_code=404)
    out = {"ok": True, "job_id": job["id"], "status": job["status"],
           "attempts": job.get("attempts", 0)}
    if job["status"] == "done":
        out["result"] = job["result"]
    elif job["status"] in ("error", "failed"):
        out["error"] = job["error"]
    return out


# ---------------------------------------------------------------------------
# Domain Packs (exportable scoring presets) + semantic search
# ---------------------------------------------------------------------------
@app.get("/api/packs")
def api_packs():
    st = get_state() or {}
    active = (st.get("settings") or {}).get("activePack", "general")
    return {"ok": True, "active": active, "packs": packs.list_packs(st)}


@app.post("/api/packs/activate")
def api_pack_activate(payload: dict):
    """Switch the active Domain Pack, then re-tag + re-score everything."""
    pack_id = (payload.get("pack") or "general").strip()
    st = get_state()
    if st is None:
        return JSONResponse({"ok": False, "error": "no state"}, status_code=404)
    packs.activate(st, pack_id)
    # re-run tagging/scoring so the new keywords take effect immediately
    for it in st.get("items", []):
        corpus = " ".join([it.get("title", ""), it.get("urlOrPath", ""),
                           it.get("notes", ""), it.get("rawPostText", ""),
                           " ".join(it.get("tags") or []),
                           it.get("category", "")])
        from .models import auto_tags, tag_evidence
        it["tags"] = auto_tags(corpus)[:8] or it.get("tags", [])
        it["tagEvidence"] = tag_evidence(corpus)
        refresh_priority(it)
        it["updatedAt"] = now_iso()
    save_state(st)
    return {"ok": True, "active": pack_id}


@app.get("/api/packs/{pack_id}/export")
def api_pack_export(pack_id: str):
    st = get_state() or {}
    p = packs.export_pack(pack_id, st)
    if not p:
        return JSONResponse({"ok": False, "error": "pack not found"},
                            status_code=404)
    return {"ok": True, "pack": p}


@app.post("/api/packs/import")
def api_pack_import(payload: dict):
    """Import a pack JSON {name, description, keywords:{tag:[...]}}."""
    st = get_state()
    if st is None:
        return JSONResponse({"ok": False, "error": "no state"}, status_code=404)
    pack = payload.get("pack") or payload
    pid = packs.import_pack(st, pack)
    if not pid:
        return JSONResponse(
            {"ok": False,
             "error": "invalid pack — keywords must map built-in tags to lists"},
            status_code=400)
    packs.activate(st, pid)
    save_state(st)
    return {"ok": True, "pack": pid, "name": pack["name"]}


@app.get("/api/search")
def api_search(q: str = "", limit: int = 20):
    """Semantic-ish search: Ollama embeddings (nomic-embed-text) blended with
    TF-IDF — 100% local & free, graceful fallback to TF-IDF only."""
    st = get_state() or {}
    res = search.search_items(st, q, limit=min(limit, 50))
    return {"ok": True, "query": q, "count": len(res),
            "results": [{"id": r["item"]["id"], "score": r["score"],
                         "method": r["method"],
                         "title": r["item"].get("title"),
                         "sectionId": r["item"].get("sectionId"),
                         "priorityScore": r["item"].get("priorityScore"),
                         "status": r["item"].get("status"),
                         "tags": r["item"].get("tags") or []}
                        for r in res]}


# ---------------------------------------------------------------------------
# Resort / CRUD helpers
# ---------------------------------------------------------------------------
@app.post("/api/resort")
def api_resort():
    """Re-score priorities, refresh tags/category and auto-section every item,
    then return items sorted by priority (the UI's default sort)."""
    state = get_state()
    if state is None:
        return {"ok": False, "error": "no state"}
    for it in state.get("items", []):
        refresh_priority(it)
        corpus = " ".join([it.get("title", ""), it.get("urlOrPath", ""),
                           it.get("notes", ""), it.get("rawPostText", ""),
                           " ".join(it.get("tags") or [])])
        it["tagEvidence"] = tag_evidence(corpus)
        sec_id, _name = suggest_section(state, it)
        if sec_id:
            it["sectionId"] = sec_id
        it["updatedAt"] = now_iso()
    state["items"].sort(key=lambda i: -(i.get("priorityScore") or 0))
    save_state(state)
    return {"ok": True, "items": len(state["items"]),
            "sorted": [i["id"] for i in state["items"]]}


@app.delete("/api/items/{item_id}")
def api_delete_item(item_id: str):
    state = get_state()
    if not state:
        return JSONResponse({"ok": False, "error": "no state"}, status_code=404)
    before = len(state.get("items", []))
    state["items"] = [i for i in state.get("items", []) if i.get("id") != item_id]
    if len(state["items"]) == before:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    save_state(state)
    return {"ok": True}


@app.patch("/api/items/{item_id}")
def api_patch_item(item_id: str, patch: dict):
    state = get_state()
    if not state:
        return JSONResponse({"ok": False, "error": "no state"}, status_code=404)
    for it in state.get("items", []):
        if it.get("id") == item_id:
            for k in ("title", "status", "effort", "notes", "tags", "category",
                      "manualPriorityBoost", "checklist", "sectionId"):
                if k in patch:
                    it[k] = patch[k]
            it["updatedAt"] = now_iso()
            refresh_priority(it)
            save_state(state)
            return {"ok": True, "item": it}
    return JSONResponse({"ok": False, "error": "not found"}, status_code=404)


# ---------------------------------------------------------------------------
# Export / Gist
# ---------------------------------------------------------------------------
@app.get("/api/export/markdown")
def export_markdown():
    st = get_state() or {}
    def prog(it):
        subs = it.get("checklist") or []
        if not subs:
            return (1, 1, 100) if it.get("status") == "Done" else (0, 1, 0)
        d = sum(1 for s in subs if s.get("done"))
        return d, len(subs), round(d / len(subs) * 100)
    md = "# AutoChecklist Export\n\n"
    for sec in sorted(st.get("sections", []), key=lambda s: s.get("order", 0)):
        md += f"\n## {sec.get('title','')}\n{sec.get('desc','')}\n\n"
        for it in [i for i in st.get("items", []) if i.get("sectionId") == sec.get("id")]:
            d, t, p = prog(it)
            conf = f" | Confidence: {it.get('confidence','low')}" if it.get("confidence") else ""
            md += f"### [{p}%] {it.get('title','')}\n"
            md += (f"- Platform: {it.get('platform')} | Type: {it.get('resourceType')} | "
                   f"Status: {it.get('status')} | Priority: {it.get('priorityScore')} "
                   f"({it.get('priorityLevel')}) | Effort: {it.get('effort')}{conf}\n")
            if it.get("urlOrPath"):
                md += f"- Link: {it['urlOrPath']}\n"
            if it.get("tags"):
                md += "- Tags: " + " ".join("#" + x for x in it["tags"]) + "\n"
            if it.get("notes"):
                md += "- Notes: " + it["notes"].replace("\n", " ") + "\n"
            for c in it.get("checklist") or []:
                md += f"- [{'x' if c.get('done') else ' '}] {c.get('title','')}\n"
            md += "\n"
    md += "\n## 🔭 Future Research Watchlist\n\n"
    for w in st.get("watchlist", []):
        md += f"### {w.get('topic','')} [{w.get('priority')}/{w.get('status')}]\n"
        if w.get("hypothesisOrQuestion"):
            md += f"- Question: {w['hypothesisOrQuestion']}\n"
        if w.get("targetSources"):
            md += f"- Sources: {w['targetSources']}\n"
        md += "\n"
    return JSONResponse({"markdown": md})


@app.post("/api/gist/push")
def gist_push(req: GistReq):
    if not req.token.strip():
        return JSONResponse({"ok": False, "error": "token required"}, status_code=400)
    st = get_state() or {}
    payload = {"files": {"checklist_vault_data.json":
                         {"content": json.dumps(st, ensure_ascii=False)}}}
    headers = {"Authorization": f"token {req.token}",
               "Content-Type": "application/json"}
    try:
        with httpx.Client(timeout=30) as c:
            if req.gist_id.strip():
                r = c.patch(f"https://api.github.com/gists/{req.gist_id.strip()}",
                            json=payload, headers=headers)
            else:
                payload.update({"public": False,
                                "description": "AutoChecklist backup"})
                r = c.post("https://api.github.com/gists", json=payload,
                           headers=headers)
        if r.status_code not in (200, 201):
            return JSONResponse({"ok": False, "error": r.text[:300]},
                                status_code=502)
        d = r.json()
        st.setdefault("settings", default_settings())
        st["settings"]["gistId"] = d.get("id", req.gist_id)
        st["settings"]["gistToken"] = req.token
        st["settings"]["lastSyncedAt"] = now_iso()
        save_state(st)
        return {"ok": True, "gist_id": d.get("id", req.gist_id)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)


@app.post("/api/gist/pull")
def gist_pull(req: GistReq):
    if not req.token.strip() or not req.gist_id.strip():
        return JSONResponse({"ok": False,
                             "error": "token and gist_id required"},
                            status_code=400)
    try:
        with httpx.Client(timeout=30) as c:
            r = c.get(f"https://api.github.com/gists/{req.gist_id.strip()}",
                      headers={"Authorization": f"token {req.token}"})
        if r.status_code != 200:
            return JSONResponse({"ok": False, "error": r.text[:300]},
                                status_code=502)
        files = r.json().get("files", {})
        f = files.get("checklist_vault_data.json") or \
            next(iter(files.values()), None)
        if not f or "content" not in f:
            return JSONResponse({"ok": False, "error": "no data file in gist"},
                                status_code=502)
        st = json.loads(f["content"])
        if "sections" not in st or "items" not in st:
            return JSONResponse({"ok": False, "error": "bad schema"},
                                status_code=502)
        st["version"] = "1.0"
        st["settings"] = {**default_settings(), **(st.get("settings") or {}),
                          "gistToken": "", "gistId": req.gist_id.strip(),
                          "lastSyncedAt": now_iso()}
        save_state(st)
        return {"ok": True, "state": st}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)


# ---------------------------------------------------------------------------
# Obsidian vault export — knowledge graph via wikilinks + Graph View
# ---------------------------------------------------------------------------
class ObsidianReq(BaseModel):
    path: str = ""


@app.post("/api/obsidian/export")
def api_obsidian_export(req: ObsidianReq):
    """Write the whole roadmap as Markdown notes into <vault>/AutoChecklist/.
    Point Obsidian's vault at `path` (or the AutoChecklist subfolder) and
    Graph View renders items↔sections↔tags automatically."""
    st = get_state()
    if not st:
        return JSONResponse({"ok": False, "error": "no state"},
                            status_code=404)
    res = obsidian.export_vault(st, req.path)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


# Serve the UI
try:
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="ui")
except Exception:
    pass
