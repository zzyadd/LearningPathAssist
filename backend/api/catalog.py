"""Catalog edge — item CRUD, bulk resort/re-score."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..db import get_state, save_state
from ..models import (fill_item_meta, match_creator, now_iso,
                      refresh_priority, suggest_section, tag_evidence)

router = APIRouter()


@router.post("/api/resort")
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
        fill_item_meta(it)
        cr = match_creator(state, it)
        it["creatorId"] = cr["id"] if cr else ""
        sec_id, _name = suggest_section(state, it)
        if sec_id:
            it["sectionId"] = sec_id
        it["updatedAt"] = now_iso()
    state["items"].sort(key=lambda i: -(i.get("priorityScore") or 0))
    save_state(state)
    return {"ok": True, "items": len(state["items"]),
            "sorted": [i["id"] for i in state["items"]]}


@router.delete("/api/items/{item_id}")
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


@router.patch("/api/items/{item_id}")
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
