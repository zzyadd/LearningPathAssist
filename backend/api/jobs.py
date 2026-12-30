"""Job queue edge — enqueue work, poll status, trigger bulk reprocessing."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from .. import db, workers
from ..db import get_state

router = APIRouter()


@router.get("/api/jobs")
def api_jobs(limit: int = 20):
    """Recent jobs — lets the UI show queued/running/failed/retry states."""
    with db.db() as c:
        rows = c.execute(
            "SELECT id,status,kind,error,attempts,created_at,updated_at "
            "FROM jobs ORDER BY created_at DESC LIMIT ?", (min(limit, 100),)
        ).fetchall()
    return {"ok": True, "jobs": [dict(r) for r in rows]}


@router.get("/api/jobs/{job_id}")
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
    elif job["status"] == "cancelled":
        out["cancelled"] = True
    return out


@router.post("/api/jobs/clear-failed")
def api_clear_failed():
    """Housekeeping for the job table: delete terminal failed/error rows AND
    prune 'done' jobs older than 7 days so the queue history can't grow
    forever. Running/queued/recent-done jobs are untouched."""
    import time
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(time.time() - 7 * 86400))
    with db.db() as c:
        cur = c.execute("DELETE FROM jobs WHERE status IN ('failed','error')")
        n_fail = cur.rowcount
        cur = c.execute("DELETE FROM jobs WHERE status='done' AND updated_at<?",
                        (cutoff,))
        n_old = cur.rowcount
    return {"ok": True, "cleared": n_fail, "pruned_done": n_old}


@router.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str):
    """Cooperatively cancel a queued/running job. The worker checks the flag
    between items (enrich loop) and before persisting ingest results, so a
    cancel stops future work without losing already-saved progress."""
    job = db.get_job(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "job not found"},
                            status_code=404)
    if job["status"] in ("queued", "running"):
        db.set_job(job_id, "cancelled")
        return {"ok": True, "status": "cancelled"}
    return {"ok": True, "status": job["status"], "note": "already finished"}


@router.post("/api/reorganize")
def api_reorganize():
    """Server-side AI re-organize: LLM-enrich + re-section + re-score every
    item on the laptop (Ollama). The UI uses this when the in-browser
    WebLLM engine isn't loaded — e.g. phones/tablets."""
    jid = workers.enqueue("enrich", {})
    return {"ok": True, "job_id": jid}


@router.post("/api/process-item/{item_id}")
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


@router.post("/api/process-pending")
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
