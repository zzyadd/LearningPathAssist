"""Search edge — semantic-ish retrieval over items."""

from fastapi import APIRouter

from ..db import get_state
from .. import search

router = APIRouter()


@router.get("/api/search")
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
