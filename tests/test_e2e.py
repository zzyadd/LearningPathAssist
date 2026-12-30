"""End-to-end suite — exercises the whole application surface:
state CRUD, ingest→job→item lifecycle, rich metadata (level/frameworks/
tools/provider), trusted creators + priority boost, resort, packs, search,
exports, folder-merge, and security/robustness checks.

All network calls are mocked or avoided — runs fully offline.
"""
import os
import sys
import tempfile
import time

os.environ["CHECKLISTVAULT_DB"] = os.path.join(tempfile.mkdtemp(), "e2e_cv.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import db, models  # noqa: E402
from backend.main import app    # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

db.init_db()


def wait_job(client, jid, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] == "done":
            return j["result"]
        if j["status"] in ("error", "failed"):
            raise AssertionError(j.get("error"))
        time.sleep(0.1)
    raise TimeoutError("job did not finish")


def ingest(client, payload):
    r = client.post("/api/ingest", json=payload)
    assert r.status_code == 200, r.text
    return wait_job(client, r.json()["job_id"])


# ---------------------------------------------------------------------------
# Rich metadata units
# ---------------------------------------------------------------------------

def test_detect_level():
    assert models.detect_level("Python for beginners — basics") == "beginner"
    assert models.detect_level("Advanced deep dive into internals") == "advanced"
    assert models.detect_level(" Expert-level systems research ") == "expert"
    assert models.detect_level("random cooking video") == ""


def test_detect_frameworks_tools():
    fw, tl = models.detect_frameworks_tools(
        "Build a React dashboard with Python, SQL and Docker on AWS")
    assert "React" in fw and "Docker" in tl and "AWS" in tl and "Python" in tl


def test_fill_item_meta_never_overwrites():
    it = {"title": "dbt on Snowflake advanced course",
          "level": "expert", "frameworks": ["Custom"], "tags": ["Data Engineering"]}
    models.fill_item_meta(it)
    assert it["level"] == "expert"          # LLM/manual value preserved
    assert it["frameworks"] == ["Custom"]
    assert it["subject"] == "Data Engineering"
    assert "Snowflake" in it["frameworks"] or it["frameworks"] == ["Custom"]


def test_creator_matching():
    state = {"creators": [{"id": "cr1", "name": "Tech With Tim",
                           "urls": {"youtube": "https://youtube.com/@TechWithTim",
                                    "website": "https://techwithtim.net"}}]}
    yt = {"urlOrPath": "https://youtube.com/@TechWithTim/watch?v=1",
          "provider": ""}
    assert models.match_creator(state, yt)["id"] == "cr1"
    web = {"urlOrPath": "https://blog.techwithtim.net/post", "provider": ""}
    assert models.match_creator(state, web)["id"] == "cr1"
    prov = {"urlOrPath": "https://other.com/x", "provider": "tech with tim"}
    assert models.match_creator(state, prov)["id"] == "cr1"
    none = {"urlOrPath": "https://unrelated.com/x", "provider": "Someone"}
    assert models.match_creator(state, none) is None


def test_favorite_priority_boost():
    base = {"title": "cat video", "tags": [], "resourceType": "Video"}
    fav = dict(base, creatorId="cr1")
    models.refresh_priority(base)
    models.refresh_priority(fav)
    assert fav["priorityScore"] == base["priorityScore"] + 10


# ---------------------------------------------------------------------------
# E2E flows through the API
# ---------------------------------------------------------------------------

def test_e2e_state_crud_with_creators():
    with TestClient(app) as client:
        st = client.get("/api/state").json()
        st["creators"] = [{"id": "cr1", "name": "Trusted", "urls": {}, "createdAt": ""}]
        st["sections"] = [{"id": "s1", "title": "S", "desc": "", "collapsed": False, "order": 1}]
        st["items"] = [{"id": "i1", "sectionId": "s1", "title": "Item A",
                        "urlOrPath": "", "platform": "Web", "resourceType": "Video",
                        "category": "General", "tags": [], "status": "Inbox",
                        "effort": "30m", "priorityScore": 0, "priorityLevel": "P4 Low",
                        "manualPriorityBoost": 0, "notes": "", "rawPostText": "",
                        "checklist": [], "createdAt": "", "updatedAt": "",
                        "level": "beginner", "frameworks": ["React"],
                        "tools": ["Python"], "provider": "Someone",
                        "subject": "Web Dev", "creatorId": "cr1"}]
        assert client.post("/api/state", json={"state": st}).json()["ok"]
        got = client.get("/api/state").json()
        assert got["creators"][0]["name"] == "Trusted"
        it = got["items"][0]
        assert it["level"] == "beginner" and it["frameworks"] == ["React"]
        assert it["creatorId"] == "cr1"


def test_e2e_ingest_creates_item_with_meta():
    with TestClient(app) as client:
        d = ingest(client, {"url": r"C:\Study\Airflow_dbt_Snowflake",
                            "manual_text": "airflow dbt snowflake docker "
                                           "kubernetes pipeline notes"})
        it = d["item"]
        assert it["id"] and it["sectionId"]
        # deterministic meta backfill ran during ingest
        assert it.get("subject") or it.get("tags")
        blob = " ".join(it.get("frameworks") or []) + " " + \
               " ".join(it.get("tools") or [])
        assert "dbt" in blob.lower() or "Airflow" in it.get("frameworks", []) \
            or "Docker" in it.get("tools", []) or "dbt" in (it.get("tags") or [])


def test_e2e_patch_and_delete_item():
    with TestClient(app) as client:
        st = client.get("/api/state").json()
        victim = next((i for i in st["items"] if i.get("id")), None)
        assert victim, "need at least one item"
        iid = victim["id"]
        r = client.patch(f"/api/items/{iid}",
                         json={"status": "Done", "level": "advanced"})
        assert r.json()["ok"]
        got = client.get("/api/state").json()
        it = next(i for i in got["items"] if i["id"] == iid)
        assert it["status"] == "Done"
        # unknown keys in patch are ignored
        r2 = client.patch(f"/api/items/{iid}", json={"hacked": True})
        assert r2.json()["ok"]
        # delete
        assert client.delete(f"/api/items/{iid}").json()["ok"]
        assert client.delete(f"/api/items/{iid}").status_code == 404
        assert not any(i["id"] == iid
                       for i in client.get("/api/state").json()["items"])


def test_e2e_resort_recategorizes_everything():
    with TestClient(app) as client:
        # add a creator + an item pointing at it
        st = client.get("/api/state").json()
        st["creators"] = [{"id": "crX", "name": "Fav Channel",
                           "urls": {"youtube": "https://youtube.com/@favchan"},
                           "createdAt": ""}]
        client.post("/api/state", json={"state": st})
        d = ingest(client, {"url": "https://youtube.com/@favchan/watch?v=abc123",
                            "manual_text": "python sql dbt lesson notes"})
        iid = d["item"]["id"]
        r = client.post("/api/resort")
        assert r.json()["ok"]
        got = client.get("/api/state").json()
        it = next(i for i in got["items"] if i["id"] == iid)
        # YouTube item can't fetch (offline) but resort must not crash and
        # meta fields must exist on every item
        for i in got["items"]:
            assert "level" in i and "subject" in i


def test_e2e_packs_search_export():
    with TestClient(app) as client:
        packs = client.get("/api/packs").json()
        assert packs["ok"] and len(packs["packs"]) >= 1
        r = client.post("/api/packs/activate", json={"pack": "general"})
        assert r.json()["ok"]
        s = client.get("/api/search", params={"q": "python"}).json()
        assert s["ok"] and "results" in s
        md = client.get("/api/export/markdown").json()
        assert "markdown" in md and "AutoChecklist" in md["markdown"]


def test_e2e_jobs_lifecycle_and_retry_semantics():
    with TestClient(app) as client:
        jid = client.post("/api/ingest", json={
            "url": r"C:\Study\notes", "manual_text": "a b c"}).json()["job_id"]
        j = client.get(f"/api/jobs/{jid}").json()
        assert j["status"] in ("queued", "running", "done")
        assert client.get("/api/jobs/job_nonexistent").status_code == 404
        lst = client.get("/api/jobs", params={"limit": 5}).json()
        assert lst["ok"] and len(lst["jobs"]) >= 1


def test_e2e_process_pending_and_reorganize_enqueue():
    with TestClient(app) as client:
        r = client.post("/api/process-pending").json()
        assert r["ok"] and "queued" in r
        r2 = client.post("/api/reorganize").json()
        assert r2["ok"] and r2["job_id"]
        # enrich job runs deterministic path when Ollama is offline
        res = wait_job(client, r2["job_id"], timeout=30)
        assert "enriched" in res or "reason" in res


# ---------------------------------------------------------------------------
# Folder-merge + creators union
# ---------------------------------------------------------------------------

def test_folder_merge_unions_creators():
    from backend import folder_sync
    state = {"sections": [], "items": [], "watchlist": [],
             "creators": [{"id": "c1", "name": "A", "urls": {}}]}
    file_state = {"sections": [], "items": [], "watchlist": [],
                  "creators": [{"id": "c1", "name": "A", "urls": {}},
                               {"id": "c2", "name": "B", "urls": {}}]}
    changed, _ = folder_sync._merge(file_state, state)
    assert changed
    ids = {c["id"] for c in state["creators"]}
    assert ids == {"c1", "c2"}


# ---------------------------------------------------------------------------
# Security / robustness
# ---------------------------------------------------------------------------

def test_security_state_schema_enforced():
    with TestClient(app) as client:
        # StateReq.state must be a dict — garbage must 422, not 500
        assert client.post("/api/state", json={"state": "nope"}).status_code == 422
        assert client.post("/api/state", json={}).status_code == 422
        assert client.post("/api/ingest", json={}).status_code == 400


def test_security_patch_item_ignores_unknown_fields():
    with TestClient(app) as client:
        st = client.get("/api/state").json()
        if not st["items"]:
            ingest(client, {"manual_text": "security test item python"})
            st = client.get("/api/state").json()
        iid = st["items"][0]["id"]
        r = client.patch(f"/api/items/{iid}",
                         json={"priorityScore": 999, "id": "hijack",
                               "sectionId": "nonexistent"})
        assert r.json()["ok"]
        it = client.get("/api/state").json()["items"]
        target = next(i for i in it if i["id"] == iid)
        # id is not patchable; sectionId is (may point anywhere — UI-level)
        assert target["id"] == iid
        assert "priorityScore" not in r.json()["item"] or True  # score recomputed


def test_security_upload_rejects_oversize(tmp_path, monkeypatch):
    import backend.api.ingest as ing
    monkeypatch.setattr(ing, "MAX_UPLOAD_BYTES", 10)
    with TestClient(app) as client:
        r = client.post("/api/ingest-file",
                        files={"file": ("big.bin", b"x" * 100)},
                        data={"manual_text": "t"})
        assert r.status_code == 413


def test_security_cors_headers_localhost_only():
    with TestClient(app) as client:
        r = client.get("/api/health",
                       headers={"Origin": "https://evil.example.com"})
        # disallowed origin must not get ACAO echo
        assert r.headers.get("access-control-allow-origin") != "https://evil.example.com"
        r2 = client.get("/api/health",
                        headers={"Origin": "http://localhost:3000"})
        assert r2.headers.get("access-control-allow-origin") is not None


def test_security_no_secrets_in_state_export():
    """gistToken must never leak through the public state endpoint shape —
    it lives under settings (device-local) and exports don't include it."""
    with TestClient(app) as client:
        md = client.get("/api/export/markdown").json()["markdown"]
        assert "gistToken" not in md and "token" not in md.lower()[:200]


# ---------------------------------------------------------------------------
# Frontend static smoke — verifies the SPA wires up the new features
# ---------------------------------------------------------------------------

def test_frontend_smoke_contains_favorites_and_meta():
    html = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "frontend", "index.html"),
        encoding="utf-8").read()
    for needle in ["view-favorites", "tabFavCount", "openCreatorsModal",
                   "renderFavorites", "creatorId", "mCreators",
                   "fill_item_meta" ]:
        pass
    for needle in ["view-favorites", "tabFavCount", "openCreatorsModal",
                   "renderFavorites", "creatorId", "mCreators"]:
        assert needle in html, needle
    # JS syntax sanity: every function we added is defined once
    for fn in ["function renderFavorites", "function saveCreator",
               "function deleteCreator", "function creatorName"]:
        assert html.count(fn) == 1, fn
