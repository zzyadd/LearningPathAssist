"""Export edge — Markdown snapshot + Obsidian vault."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..db import get_state
from .. import obsidian

router = APIRouter()


@router.get("/api/export/markdown")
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


class ObsidianReq(BaseModel):
    path: str = ""


@router.post("/api/obsidian/export")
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
