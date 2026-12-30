"""State document — the single source of truth (sections/items/watchlist)."""

from fastapi import APIRouter

from ..db import get_state, save_state, default_settings
from .. import packs
from ..models import StateReq

router = APIRouter()


@router.get("/api/state")
def api_get_state():
    st = get_state()
    if st is None:
        st = {"version": "1.0", "settings": default_settings(),
              "sections": [], "items": [], "watchlist": [], "creators": []}
    return st


@router.post("/api/state")
def api_save_state(req: StateReq):
    st = req.state
    st.setdefault("version", "1.0")
    st.setdefault("settings", default_settings())
    st.setdefault("sections", [])
    st.setdefault("items", [])
    st.setdefault("watchlist", [])
    packs.init_from_state(st)   # keep keyword overlay in sync with settings
    save_state(st)
    return {"ok": True}
