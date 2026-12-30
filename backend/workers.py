"""Background worker — polls the SQLite jobs table and processes ingest jobs.

Design notes:
- The jobs TABLE is the queue (no in-memory asyncio.Queue) → immune to
  event-loop rebinding, worker restarts, and process crashes.
- Workers run jobs via asyncio.to_thread so blocking extractors
  (PDF OCR / Whisper / LLM / HTTP) never stall the event loop.
- On startup, jobs orphaned in 'running' are reset to 'queued'.
"""

import asyncio
import os
import re

from . import extractors, llm, router
from .db import create_job, db, fail_job, get_job, set_job
from .models import (detect_platform_type, fill_item_meta, match_creator,
                     now_iso, refresh_priority,
                     suggest_section, tag_evidence, uid)

UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

POLL_INTERVAL = 0.4   # seconds between queue polls when idle
_worker_task = None


def enqueue(kind, payload):
    return create_job(kind, payload)


def _next_queued_job():
    """Atomically claim the oldest queued job (single-worker safe)."""
    with db() as c:
        row = c.execute(
            "SELECT id FROM jobs WHERE status='queued' "
            "ORDER BY created_at LIMIT 1").fetchone()
        if row:
            c.execute("UPDATE jobs SET status='running', updated_at=? WHERE id=?",
                      (now_iso(), row["id"]))
            return row["id"]
    return None


async def _worker():
    while True:
        jid = await asyncio.to_thread(_next_queued_job)
        if jid is None:
            await asyncio.sleep(POLL_INTERVAL)
            continue
        try:
            await asyncio.to_thread(_process_claimed, jid)
        except Exception as e:
            fail_job(jid, str(e))


def _is_cancelled(jid):
    job = get_job(jid)
    return bool(job and job["status"] == "cancelled")


def _process_claimed(jid):
    job = get_job(jid)
    if not job or job["status"] in ("done", "cancelled"):
        return
    try:
        payload = job["payload"]
        kind = job["kind"]

        if kind == "url":
            raw = payload.get("url", "")
            _platform, rtype, is_local = detect_platform_type(raw)

            # Local path that exists on the server → file/folder extractors
            if is_local and os.path.exists(os.path.expanduser(raw)):
                p = os.path.expanduser(raw)
                if rtype == "Folder" or os.path.isdir(p):
                    insp = extractors.scan_folder(p)
                else:
                    insp = extractors.inspect_local_file(p)
                result = router.ingest_payload(payload, insp, detected_from=p)
            elif re.match(r"^https?://", raw or "", re.I):
                platform, rtype, _ = detect_platform_type(raw)
                insp = extractors.inspect_remote(raw, platform, rtype)
                result = router.ingest_payload(payload, insp)
            else:
                # raw text / title only
                result = router.ingest_payload(
                    payload, extractors.InspectResult(), detected_from=raw)

        elif kind == "file":
            path = payload.get("stored_path")
            name = payload.get("original_name") or os.path.basename(path or "")
            ext = os.path.splitext(name)[1].lower()
            if not path or not os.path.isfile(path):
                raise RuntimeError("uploaded file missing")
            if ext in (".pdf", ".md", ".txt", ".mp4", ".mkv", ".avi",
                       ".mov", ".webm", ".srt", ".vtt"):
                insp = extractors.inspect_local_file(path)
            else:
                insp = extractors.InspectResult(
                    status="needs_context",
                    error=f"unsupported type {ext}")
            # detection keys off the ORIGINAL filename, not the server path
            result = router.ingest_payload(payload, insp, detected_from=name)
            result["item"]["title"] = payload.get("title_hint") or name

        elif kind == "folder":
            path = payload.get("path") or payload.get("url") or ""
            p = os.path.expanduser(path)
            if not os.path.isdir(p):
                raise RuntimeError("folder not found on server")
            insp = extractors.scan_folder(p)
            result = router.ingest_payload(payload, insp, detected_from=p)

        elif kind == "reprocess":
            # Re-run extraction/enrichment on an item that was captured on a
            # weak device (e.g. mobile) and queued as pendingProcess.
            from .db import get_state, save_state
            iid = payload.get("item_id")
            state = get_state()
            item = next((i for i in (state or {}).get("items", [])
                         if i.get("id") == iid), None)
            if not item:
                raise RuntimeError("item not found")
            url = item.get("urlOrPath", "")
            if re.match(r"^https?://", url or "", re.I):
                platform, rtype, _ = detect_platform_type(url)
                insp = extractors.inspect_remote(url, platform, rtype)
            else:
                # no fetchable URL — enrich from stored raw text/notes only
                insp = extractors.InspectResult(
                    status="ok", confidence=item.get("confidence", "low"),
                    extra_text="\n".join(x for x in
                        [item.get("rawPostText", ""), item.get("notes", "")]
                        if x))
            router.reprocess_item(item, insp)
            # Full AI analysis on freshly extracted content — this is where
            # pending mobile captures get their real description/summary.
            if llm.llm_enabled(state):
                try:
                    res = llm.llm_enrich(
                        item, extra_context=(insp.extra_text or
                                             insp.description or ""))
                    if res:
                        llm.apply_llm_result(item, res)
                except Exception:
                    pass
            save_state(state)
            if _is_cancelled(jid):
                set_job(jid, "cancelled",
                        result={"item": item, "cancelled": True})
                return
            set_job(jid, "done", result={"item": item})
            return

        elif kind == "enrich":
            # Server-side AI re-organize: LLM-enrich every item (Ollama),
            # re-section and re-score. Runs on the laptop — the phone just
            # asks for it. Deterministic fallback if Ollama is offline.
            from .db import get_state, save_state
            state = get_state()
            items = (state or {}).get("items", [])
            if not llm.llm_available():
                # Ollama offline → still refresh deterministic scoring/tags
                for it in items:
                    corpus = " ".join([it.get("title",""), it.get("urlOrPath",""),
                                       it.get("notes",""), it.get("rawPostText",""),
                                       " ".join(it.get("tags") or []),
                                       it.get("category","")])
                    it["tagEvidence"] = tag_evidence(corpus)
                    fill_item_meta(it)
                    cr = match_creator(state, it)
                    it["creatorId"] = cr["id"] if cr else ""
                    refresh_priority(it)
                    sid, _ = suggest_section(state, it)
                    if sid: it["sectionId"] = sid
                    it["updatedAt"] = now_iso()
                save_state(state)
                set_job(jid, "done",
                        result={"enriched": 0, "total": len(items),
                                "reason": "ollama offline — deterministic refresh only"})
                return
            done = 0
            cancelled = False
            for it in items:
                if _is_cancelled(jid):
                    cancelled = True
                    break
                # Incremental: nodes already AI-processed keep their
                # properties — only NEW/unprocessed items pay the LLM cost.
                if it.get("aiEnriched"):
                    continue
                if not llm.llm_enabled(state):
                    break
                try:
                    res = llm.llm_enrich(
                        it, extra_context=" ".join(x for x in [
                            it.get("rawPostText",""), it.get("notes","")] if x)[:4000])
                    if res:
                        llm.apply_llm_result(it, res)
                        corpus = " ".join([it.get("title",""), it.get("urlOrPath",""),
                                           it.get("notes",""), it.get("rawPostText",""),
                                           " ".join(it.get("tags") or []),
                                           it.get("category","")])
                        it["tagEvidence"] = tag_evidence(corpus)
                        fill_item_meta(it)
                        cr = match_creator(state, it)
                        it["creatorId"] = cr["id"] if cr else ""
                        sid, _ = suggest_section(state, it)
                        if sid: it["sectionId"] = sid
                        refresh_priority(it)
                        it["updatedAt"] = now_iso()
                        done += 1
                except Exception:
                    continue
                save_state(state)   # incremental — survives long jobs
            if cancelled or _is_cancelled(jid):
                set_job(jid, "cancelled",
                        result={"enriched": done, "total": len(items),
                                "cancelled": True})
                return
            # ---- LLM section planner: only when NEW items were enriched.
            # When everything is already processed, re-organize degrades to a
            # cheap deterministic resort on the stored properties — no LLM. ----
            groups = llm.llm_plan_sections(items) if done else None
            if groups:
                secs = state.setdefault("sections", [])
                planned = []   # (sec, [group tags]) in planner order
                for g in groups:
                    gtags = [t.lower() for t in g["tags"]]
                    sec = next((s for s in secs
                                if s.get("title", "").lower() == g["name"].lower()),
                               None)
                    if not sec:
                        max_order = max([s.get("order", 0) for s in secs] or [0])
                        sec = {"id": uid("sec"), "title": g["name"], "desc": "",
                               "collapsed": False, "order": max_order + 1}
                        secs.append(sec)
                    planned.append((sec, gtags, g["name"]))
                # Remap EVERY item to its best-matching planned section —
                # full restructuring, not just tag-membership. Score =
                # shared tags, tie-broken by title/name token overlap.
                import re as _re
                for it in items:
                    itags = set(t.lower() for t in (it.get("tags") or []))
                    itext = set(_re.findall(r"[a-zA-Z\u0600-\u06FF]{3,}",
                                            (it.get("title","") + " " +
                                             " ".join(it.get("tags") or [])).lower()))
                    best_sec, best_sc = None, -1
                    for sec, gtags, gname in planned:
                        sc = len(itags & set(gtags)) * 10
                        gtext = set(_re.findall(r"[a-zA-Z\u0600-\u06FF]{3,}",
                                                (gname + " " + " ".join(gtags)).lower()))
                        sc += len(itext & gtext)
                        if sc > best_sc:
                            best_sc, best_sec = sc, sec
                    if best_sec is not None and best_sc > 0 and \
                            it.get("sectionId") != best_sec["id"]:
                        it["sectionId"] = best_sec["id"]
                        it["updatedAt"] = now_iso()
                save_state(state)
            elif not done:
                # Nothing new to enrich — resort on existing tags/properties.
                for it in items:
                    sid, _ = suggest_section(state, it)
                    if sid:
                        it["sectionId"] = sid
                    refresh_priority(it)
                    it["updatedAt"] = now_iso()
            save_state(state)
            set_job(jid, "done",
                    result={"enriched": done, "skipped": len(items) - done,
                            "total": len(items),
                            "sections": len(groups or [])})
            return

        else:
            raise RuntimeError(f"unknown job kind {kind}")

        if _is_cancelled(jid):
            set_job(jid, "cancelled")
            return
        router.persist_ingest(result)
        set_job(jid, "done", result=result)
    except Exception as e:
        fail_job(jid, str(e))


def start_worker():
    global _worker_task
    # recover jobs orphaned in 'running' by a previous shutdown/crash
    try:
        with db() as c:
            c.execute("UPDATE jobs SET status='queued', updated_at=? "
                      "WHERE status='running'", (now_iso(),))
    except Exception:
        pass
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_worker())


async def stop_worker():
    global _worker_task
    if _worker_task:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
