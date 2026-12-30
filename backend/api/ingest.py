"""Ingest edge — every capture becomes a background job (never blocks)."""

import os

from fastapi import APIRouter, UploadFile, File, Form
from fastapi.responses import JSONResponse

from .. import workers
from ..models import uid, IngestReq

router = APIRouter()

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "500")) * 1024 * 1024


@router.post("/api/ingest")
def api_ingest(req: IngestReq):
    """Queue a URL / raw text / local path for ingestion."""
    if not (req.url or "").strip() and not (req.manual_text or "").strip():
        return JSONResponse({"ok": False, "error": "url or manual_text required"},
                            status_code=400)
    jid = workers.enqueue("url", req.model_dump())
    return {"ok": True, "job_id": jid}


@router.post("/api/ingest-file")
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


@router.post("/api/ingest-folder")
def api_ingest_folder(payload: dict):
    """Queue a server-local folder scan: {path, manual_text?, ...}"""
    path = (payload.get("path") or payload.get("url") or "").strip()
    if not path:
        return JSONResponse({"ok": False, "error": "path required"},
                            status_code=400)
    payload["kind"] = "folder"
    jid = workers.enqueue("folder", payload)
    return {"ok": True, "job_id": jid}
