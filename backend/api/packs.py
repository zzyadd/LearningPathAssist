"""Domain Packs edge — exportable keyword/scoring presets."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..db import get_state, save_state
from .. import packs
from ..models import auto_tags, now_iso, refresh_priority, tag_evidence

router = APIRouter()


@router.get("/api/packs")
def api_packs():
    st = get_state() or {}
    active = (st.get("settings") or {}).get("activePack", "general")
    return {"ok": True, "active": active, "packs": packs.list_packs(st)}


@router.post("/api/packs/activate")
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
        it["tags"] = auto_tags(corpus)[:8] or it.get("tags", [])
        it["tagEvidence"] = tag_evidence(corpus)
        refresh_priority(it)
        it["updatedAt"] = now_iso()
    save_state(st)
    return {"ok": True, "active": pack_id}


@router.get("/api/packs/{pack_id}/export")
def api_pack_export(pack_id: str):
    st = get_state() or {}
    p = packs.export_pack(pack_id, st)
    if not p:
        return JSONResponse({"ok": False, "error": "pack not found"},
                            status_code=404)
    return {"ok": True, "pack": p}


@router.post("/api/packs/import")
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
