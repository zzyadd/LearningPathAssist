"""Syncthing folder bridge — lets the laptop backend pick up captures made
on phones/tablets even when no browser tab is open.

The shared folder holds ``checklist_vault_data.json`` — the same file the
browser's File System Access folder-link writes. We poll it, merge into the
SQLite state (per-item ``updatedAt`` last-writer-wins), enqueue ``reprocess``
jobs for ``pendingProcess`` items, and write the merged state back so phones
see the processed results on their next pull.

Enabled by ``settings.syncFolderPath`` (set from the Sync modal).
"""

import asyncio
import json
import os

from .db import get_state, save_state
from .models import now_iso
from .workers import enqueue, get_job

FS_FILE = "checklist_vault_data.json"
POLL_SECONDS = 8
RETRY_COOLDOWN = 60          # seconds before re-enqueueing a failed item

_task = None
_last_file_ts = None         # updatedAt of the last file content we merged
_pending_jobs = {}           # item_id -> {"jid":..., "last_try": epoch}


def _merge(file_state, state):
    """Merge file_state INTO state (server state wins ties). Returns
    (changed, pending_ids). Per-item updatedAt decides item conflicts;
    sections/watchlist union by id."""
    changed = False
    pending_ids = []

    secs = {s.get("id"): s for s in state.get("sections", []) if s.get("id")}
    n_secs = len(secs)
    for s in file_state.get("sections", []):
        if s.get("id") and s["id"] not in secs:
            secs[s["id"]] = s
    if len(secs) != n_secs:
        state["sections"] = sorted(secs.values(),
                                   key=lambda s: s.get("order", 0))
        changed = True

    items = {i.get("id"): i for i in state.get("items", []) if i.get("id")}
    for fi in file_state.get("items", []):
        iid = fi.get("id")
        if not iid:
            continue
        li = items.get(iid)
        if li is None or (fi.get("updatedAt") or "") > (li.get("updatedAt") or ""):
            items[iid] = fi
            changed = True
    if changed:
        state["items"] = list(items.values())

    for it in state.get("items", []):
        if it.get("pendingProcess"):
            pending_ids.append(it["id"])

    wl = {w.get("id"): w for w in state.get("watchlist", []) if w.get("id")}
    n_wl = len(wl)
    for w in file_state.get("watchlist", []):
        if w.get("id") and w["id"] not in wl:
            wl[w["id"]] = w
    if len(wl) != n_wl:
        state["watchlist"] = list(wl.values())
        changed = True

    cr = {c.get("id"): c for c in state.get("creators", []) if c.get("id")}
    n_cr = len(cr)
    for c in file_state.get("creators", []):
        if c.get("id") and c["id"] not in cr:
            cr[c["id"]] = c
    if len(cr) != n_cr:
        state["creators"] = list(cr.values())
        changed = True

    return changed, pending_ids


def _read_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data
    except Exception:
        pass
    return None


def _write_file(path, state):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)   # atomic — Syncthing never sees half a file
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _sync_pending(pending_ids):
    """Enqueue reprocess jobs for pending items; dedup via job status."""
    import time
    now = time.time()
    live = set()
    for iid in pending_ids:
        rec = _pending_jobs.get(iid)
        if rec:
            job = get_job(rec["jid"])
            if job and job["status"] in ("queued", "running"):
                live.add(iid)
                continue
            if now - rec["last_try"] < RETRY_COOLDOWN:
                live.add(iid)
                continue
        try:
            jid = enqueue("reprocess", {"item_id": iid})
            _pending_jobs[iid] = {"jid": jid, "last_try": now}
            live.add(iid)
        except Exception:
            pass
    # prune tracking for items no longer pending
    for iid in list(_pending_jobs):
        if iid not in pending_ids:
            _pending_jobs.pop(iid, None)
    return live


async def _loop():
    global _last_file_ts
    while True:
        try:
            await asyncio.to_thread(_cycle)
        except Exception:
            pass
        await asyncio.sleep(POLL_SECONDS)


def _cycle():
    global _last_file_ts
    state = get_state()
    if not state:
        return
    folder = ((state.get("settings") or {}).get("syncFolderPath") or "").strip()
    if not folder:
        _last_file_ts = None
        return
    path = os.path.join(os.path.expanduser(folder), FS_FILE)

    exists = os.path.exists(path)
    data = _read_file(path) if exists else None
    if exists and data is None:
        return          # file mid-write by Syncthing/browser — retry next cycle
    file_ts = (data or {}).get("updatedAt") or ""

    # ---- phone → laptop: file changed externally → merge in ----
    if data is not None and file_ts != _last_file_ts:
        changed, pending_ids = _merge(data, state)
        _last_file_ts = file_ts
        if changed:
            save_state(state)          # stamps updatedAt, persists to SQLite
            state = get_state()        # reload merged state
        _sync_pending(pending_ids)
    else:
        pending_ids = [i["id"] for i in state.get("items", [])
                       if i.get("pendingProcess")]
        _sync_pending(pending_ids)

    # ---- laptop → phone: server state strictly newer → write back ----
    # (file_ts > state_ts means a device wrote newer data — merge already
    # imported whatever was newer, so never clobber it)
    state = get_state() or state
    state_ts = state.get("updatedAt") or ""
    if state_ts and state_ts > file_ts:
        _write_file(path, state)
        _last_file_ts = state_ts


def start():
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_loop())


async def stop():
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
