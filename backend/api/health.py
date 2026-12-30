"""Health endpoint — liveness + AI engine status."""

from fastapi import APIRouter

from .. import llm
from ..models import now_iso

router = APIRouter()


@router.get("/api/health")
def health():
    return {"ok": True, "ts": now_iso(),
            "llm": {"enabled": True, "reachable": llm.llm_available(),
                    "model": llm.OLLAMA_MODEL}}
