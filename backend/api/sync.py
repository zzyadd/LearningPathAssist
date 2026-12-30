"""Sync edge — GitHub Gist backup/restore (folder sync lives in folder_sync)."""

import json

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..db import get_state, save_state, default_settings
from ..models import GistReq, now_iso

router = APIRouter()


@router.post("/api/gist/push")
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


@router.post("/api/gist/pull")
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
