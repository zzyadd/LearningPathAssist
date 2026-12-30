"""Tests for AutoChecklist Engine backend.

Run:  pytest tests/ -v
All network calls are mocked — tests run fully offline.
"""
import os
import sys
import tempfile
import time

os.environ["CHECKLISTVAULT_DB"] = os.path.join(tempfile.mkdtemp(), "test_cv.db")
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
        if j["status"] == "error":
            raise AssertionError(j.get("error"))
        time.sleep(0.1)
    raise TimeoutError("job did not finish")


def ingest(client, payload):
    r = client.post("/api/ingest", json=payload)
    assert r.status_code == 200, r.text
    return wait_job(client, r.json()["job_id"])


# ---------- pure function units ----------

def test_detect_youtube_playlist():
    p, t, _ = models.detect_platform_type("https://youtube.com/playlist?list=PL123")
    assert (p, t) == ("YouTube", "Playlist")

def test_detect_github_repo():
    p, t, _ = models.detect_platform_type("https://github.com/a/b")
    assert (p, t) == ("GitHub", "Repo")

def test_detect_local_pdf():
    p, t, local = models.detect_platform_type(r"C:\Study\notes.pdf")
    assert (p, t, local) == ("Local PC", "PDF", True)

def test_detect_social():
    p, t, _ = models.detect_platform_type("https://www.linkedin.com/posts/x")
    assert (p, t) == ("LinkedIn", "Social Post")

def test_normalize_url_strips_tracking():
    n = models.normalize_url("https://youtube.com/watch?v=abc&utm_source=x&si=1")
    assert "utm_source" not in n and "si=" not in n and "v=abc" in n

def test_extract_urls():
    urls = models.extract_urls("see https://a.com/x, and https://b.com/y.")
    assert urls == ["https://a.com/x", "https://b.com/y"]

def test_auto_tags_bi_intersection():
    tags = models.auto_tags("dbt pipeline on snowflake for supply chain kpis")
    assert "Data Engineering" in tags and "Supply Chain" in tags

def test_priority_levels():
    low = {"title": "cute cat video", "tags": [], "resourceType": "Video"}
    models.refresh_priority(low)
    assert low["priorityScore"] < 35 and low["priorityLevel"] == "P4 Low"
    high = {"title": "Airflow dbt Snowflake supply chain analytics course",
            "tags": ["Data Engineering", "Supply Chain"], "resourceType": "Course"}
    models.refresh_priority(high)
    assert high["priorityScore"] >= 60

def test_checklist_github():
    from backend import router, extractors
    insp = extractors.InspectResult()
    subs = router.build_checklist("GitHub", "Repo", insp, "", [])
    assert len(subs) == 4 and "README" in subs[0]["title"]

def test_checklist_social_extracts_links():
    from backend import router, extractors
    insp = extractors.InspectResult()
    insp.outbound_links = ["https://example.com/a"]
    subs = router.build_checklist("LinkedIn", "Social Post", insp,
                                  "post https://example.com/b", [])
    links = [s for s in subs if s["subType"] == "Extracted Link"]
    assert len(links) == 2


# ---------- endpoint tests (worker queue active via TestClient lifespan) ----------

def test_health():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["ok"] is True

def test_state_roundtrip():
    with TestClient(app) as client:
        st = client.get("/api/state").json()
        assert {"version", "settings", "sections", "items", "watchlist"} <= set(st)
        st["sections"] = [{"id": "s1", "title": "T", "desc": "", "collapsed": False, "order": 1}]
        st["items"] = [{"id": "i1", "sectionId": "s1", "title": "X", "urlOrPath": "",
                        "platform": "Web", "resourceType": "Video", "category": "General",
                        "tags": [], "status": "Inbox", "effort": "30m", "priorityScore": 0,
                        "priorityLevel": "P4 Low", "manualPriorityBoost": 0, "notes": "",
                        "rawPostText": "", "checklist": [], "createdAt": "", "updatedAt": ""}]
        assert client.post("/api/state", json={"state": st}).json()["ok"] is True
        assert client.get("/api/state").json()["sections"][0]["title"] == "T"

def test_ingest_local_folder_text():
    with TestClient(app) as client:
        d = ingest(client, {"url": r"C:\Study\SupplyChain_BI",
                            "manual_text": "kpis.pdf\nnotes.md\ndemo.mp4"})
        it = d["item"]
        assert it["platform"] == "Local PC" and it["resourceType"] == "Folder"
        types = {s["subType"] for s in it["checklist"]}
        assert {"PDF", "MD", "Video"} <= types
        assert it["confidence"] in ("high", "low")

def test_ingest_social_needs_context():
    with TestClient(app) as client:
        d = ingest(client, {"url": "https://www.linkedin.com/posts/someone-123",
                            "manual_text": "great read https://a.com/1 https://b.com/2"})
        assert d["inspector"]["status"] == "needs_context"
        links = [s for s in d["item"]["checklist"] if s["subType"] == "Extracted Link"]
        assert len(links) == 2

def test_ingest_github_mocked(monkeypatch):
    from backend import extractors
    insp = extractors.InspectResult()
    insp.ok = True; insp.title = "fake/repo"
    insp.description = "dbt airflow spark pipeline"
    insp.extra_text = "data engineering"
    real = extractors.inspect_remote
    monkeypatch.setattr(extractors, "inspect_remote",
                        lambda url, p, t: insp if p == "GitHub" else real(url, p, t))
    with TestClient(app) as client:
        d = ingest(client, {"url": "https://github.com/fake/repo"})
        assert d["item"]["resourceType"] == "Repo"
        assert len(d["item"]["checklist"]) == 4
        assert "Data Engineering" in d["item"]["tags"]

def test_ingest_real_folder_scan():
    with tempfile.TemporaryDirectory() as td:
        open(os.path.join(td, "kpis.pdf"), "wb").write(b"%PDF-1.4 fake")
        open(os.path.join(td, "notes.md"), "w").write("# supply chain notes")
        with TestClient(app) as client:
            d = ingest(client, {"url": td})
            assert d["item"]["resourceType"] == "Folder"
            assert len(d["item"]["checklist"]) >= 2

def test_ingest_file_upload_txt():
    with TestClient(app) as client:
        r = client.post("/api/ingest-file",
                        files={"file": ("lecture.txt", b"machine learning pipeline notes", "text/plain")},
                        data={"notes": "test upload"})
        assert r.status_code == 200
        d = wait_job(client, r.json()["job_id"])
        assert d["item"]["title"] == "lecture.txt"

def test_resort_endpoint():
    with TestClient(app) as client:
        ingest(client, {"url": r"D:\notes\supply chain kpi dashboard.md"})
        r = client.post("/api/resort")
        assert r.json()["ok"] is True
        st = client.get("/api/state").json()
        assert all("sectionId" in i for i in st["items"])

def test_markdown_export():
    with TestClient(app) as client:
        r = client.get("/api/export/markdown")
        assert r.status_code == 200 and "Export" in r.json()["markdown"]


# ---------- domain packs + semantic search ----------

def test_packs_list_and_activate():
    with TestClient(app) as client:
        r = client.get("/api/packs")
        j = r.json()
        assert j["ok"] and len(j["packs"]) >= 4
        ids = [p["id"] for p in j["packs"]]
        assert "supply-chain" in ids and "finance-bi" in ids and "ai-data" in ids
        r2 = client.post("/api/packs/activate", json={"pack": "supply-chain"})
        assert r2.json()["ok"] is True
        st = client.get("/api/state").json()
        assert st["settings"]["activePack"] == "supply-chain"
        # back to default so other tests are unaffected
        client.post("/api/packs/activate", json={"pack": "general"})


def test_pack_keywords_affect_tagging():
    """Supply-chain pack keywords should tag a procurement text."""
    from backend import packs
    packs.activate({"settings": {}}, "supply-chain")
    try:
        from backend.models import auto_tags
        tags = auto_tags("vendor managed inventory vmi cross dock freight")
        assert "Supply Chain" in tags
    finally:
        packs.activate({"settings": {}}, "general")


def test_pack_import_export():
    with TestClient(app) as client:
        pack = {"name": "My Pack", "description": "test",
                "keywords": {"AI": ["mycustomkeyword123"]}}
        r = client.post("/api/packs/import", json={"pack": pack})
        assert r.json()["ok"] is True
        pid = r.json()["pack"]
        assert pid.startswith("custom:")
        # now the keyword should tag
        from backend import packs as pk
        st = client.get("/api/state").json()
        kw = pk._pack_keywords(pid, st)
        assert "mycustomkeyword123" in kw.get("AI", [])
        # invalid pack rejected
        bad = client.post("/api/packs/import",
                          json={"pack": {"name": "x", "keywords": {"Nope": ["a"]}}})
        assert bad.status_code == 400
        # restore general
        client.post("/api/packs/activate", json={"pack": "general"})


def test_search_endpoint():
    with TestClient(app) as client:
        ingest(client, {"url": "https://example.com/ml-pipeline-notes",
                        "manual_text": "data engineering spark airflow dbt"})
        r = client.get("/api/search", params={"q": "spark pipeline"})
        j = r.json()
        assert j["ok"] and j["count"] >= 1
        assert j["results"][0]["id"]


def test_process_item_reprocess():
    with TestClient(app) as client:
        d = ingest(client, {"url": "https://example.com/kafka-pipeline",
                            "manual_text": "data engineering kafka airflow"})
        iid = d["item"]["id"]
        r = client.post(f"/api/process-item/{iid}")
        assert r.json()["ok"] is True
        j = wait_job(client, r.json()["job_id"])
        assert j["item"]["pendingProcess"] is False
        # 404 for missing item
        assert client.post("/api/process-item/nope").status_code == 404


def test_process_pending_endpoint():
    with TestClient(app) as client:
        # flag an existing item as pending then batch-process
        st = client.get("/api/state").json()
        if st["items"]:
            st["items"][0]["pendingProcess"] = True
            client.post("/api/state", json={"state": st})
        r = client.post("/api/process-pending")
        j = r.json()
        assert j["ok"] is True
        assert j["queued"] >= 1
        for jid in j["job_ids"]:
            wait_job(client, jid)
        st2 = client.get("/api/state").json()
        assert not any(i.get("pendingProcess") for i in st2["items"])


def test_reorganize_endpoint():
    with TestClient(app) as client:
        ingest(client, {"url": "https://example.com/x",
                        "manual_text": "finance pnl analysis"})
        r = client.post("/api/reorganize")
        j = r.json()
        assert j["ok"] and j["job_id"]
        res = wait_job(client, j["job_id"])
        # Ollama offline in tests → deterministic refresh still completes
        assert res["enriched"] == 0
        assert res["total"] >= 1


def test_cancel_job_endpoint():
    """POST /api/jobs/{id}/cancel marks queued/running jobs 'cancelled' so the
    worker stops between items; finished jobs are reported, unknown → 404."""
    from backend import db as dbmod
    from backend.models import uid
    jid = uid("job")
    with dbmod.db() as c:
        c.execute("INSERT INTO jobs (id,status,kind,payload,created_at,updated_at)"
                  " VALUES (?,?,?,?,?,?)",
                  (jid, "running", "enrich", "{}", "2026-01-01", "2026-01-01"))
    with TestClient(app) as client:
        r = client.post(f"/api/jobs/{jid}/cancel")
        assert r.json()["ok"] is True and r.json()["status"] == "cancelled"
        j = client.get(f"/api/jobs/{jid}").json()
        assert j["status"] == "cancelled" and j.get("cancelled") is True
        # already-terminal job → ok but untouched
        r2 = client.post(f"/api/jobs/{jid}/cancel")
        assert r2.json()["ok"] is True
        # unknown job → 404
        assert client.post("/api/jobs/nope/cancel").status_code == 404


def test_obsidian_export():
    import tempfile
    with TestClient(app) as client:
        ingest(client, {"url": "https://example.com/obs-test",
                        "manual_text": "supply chain port analytics"})
        with tempfile.TemporaryDirectory() as td:
            r = client.post("/api/obsidian/export", json={"path": td})
            j = r.json()
            assert j["ok"] and j["files"] >= 2
            base = os.path.join(td, "AutoChecklist")
            assert os.path.isdir(os.path.join(base, "Items"))
            assert os.path.isdir(os.path.join(base, "Sections"))
            notes = os.listdir(os.path.join(base, "Items"))
            assert notes and notes[0].endswith(".md")
            content = open(os.path.join(base, "Items", notes[0]),
                           encoding="utf-8").read()
            assert "tags:" in content
            # section MOCs contain [[wikilinks]] to their items → graph edges
            secs = os.listdir(os.path.join(base, "Sections"))
            moc = open(os.path.join(base, "Sections", secs[0]),
                       encoding="utf-8").read()
            assert "[[" in moc


# ---------- folder_sync merge (Syncthing bridge) ----------

def test_folder_sync_merge():
    from backend import folder_sync
    state = {"sections": [{"id": "s1", "title": "A", "order": 1}],
             "items": [{"id": "i1", "title": "old", "updatedAt": "2024-01-01"}],
             "watchlist": [{"id": "w1", "topic": "t"}]}
    file_state = {
        "sections": [{"id": "s1", "title": "A", "order": 1},
                     {"id": "s2", "title": "B", "order": 2}],
        "items": [{"id": "i1", "title": "newer", "updatedAt": "2025-01-01"},
                  {"id": "i2", "title": "from phone",
                   "updatedAt": "2025-01-02", "pendingProcess": True}],
        "watchlist": [{"id": "w1", "topic": "t"},
                      {"id": "w2", "topic": "phone idea"}],
    }
    changed, pending = folder_sync._merge(file_state, state)
    assert changed is True
    assert pending == ["i2"]
    items = {i["id"]: i for i in state["items"]}
    assert items["i1"]["title"] == "newer"        # newer updatedAt wins
    assert items["i2"]["pendingProcess"] is True  # phone capture imported
    assert {s["id"] for s in state["sections"]} == {"s1", "s2"}
    assert {w["id"] for w in state["watchlist"]} == {"w1", "w2"}


def test_folder_sync_merge_local_wins_when_newer():
    from backend import folder_sync
    state = {"sections": [],
             "items": [{"id": "i1", "title": "laptop edit",
                        "updatedAt": "2025-06-01"}],
             "watchlist": []}
    file_state = {"sections": [],
                  "items": [{"id": "i1", "title": "stale phone copy",
                             "updatedAt": "2025-01-01"}],
                  "watchlist": []}
    changed, pending = folder_sync._merge(file_state, state)
    assert changed is False
    assert state["items"][0]["title"] == "laptop edit"
