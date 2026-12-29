"""Tests for ChecklistVault FastAPI backend.

Run:  pytest tests/ -v
All network calls are mocked — tests run fully offline.
"""
import os
import sys
import tempfile

# Point the DB at a temp file BEFORE importing server (DB_PATH is read at import).
os.environ["CHECKLISTVAULT_DB"] = os.path.join(tempfile.mkdtemp(), "test_cv.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

server.init_db()  # TestClient doesn't run lifespan events without `with`
client = TestClient(server.app)


# ---------- pure function units ----------

def test_detect_youtube_playlist():
    p, t, _ = server.detect_platform_type("https://youtube.com/playlist?list=PL123")
    assert (p, t) == ("YouTube", "Playlist")

def test_detect_github_repo():
    p, t, _ = server.detect_platform_type("https://github.com/a/b")
    assert (p, t) == ("GitHub", "Repo")

def test_detect_local_pdf():
    p, t, local = server.detect_platform_type(r"C:\Study\notes.pdf")
    assert (p, t, local) == ("Local PC", "PDF", True)

def test_detect_social():
    p, t, _ = server.detect_platform_type("https://www.linkedin.com/posts/x")
    assert (p, t) == ("LinkedIn", "Social Post")

def test_normalize_url_strips_tracking():
    n = server.normalize_url("https://youtube.com/watch?v=abc&utm_source=x&si=1")
    assert "utm_source" not in n and "si=" not in n and "v=abc" in n

def test_extract_urls():
    urls = server.extract_urls("see https://a.com/x, and https://b.com/y.")
    assert urls == ["https://a.com/x", "https://b.com/y"]

def test_auto_tags_bi_intersection():
    tags = server.auto_tags("dbt pipeline on snowflake for supply chain kpis")
    assert "Data Engineering" in tags and "Supply Chain" in tags

def test_priority_levels():
    low = {"title": "cute cat video", "tags": [], "resourceType": "Video"}
    server.refresh_priority(low)
    assert low["priorityScore"] < 35 and low["priorityLevel"] == "P4 Low"
    high = {"title": "Airflow dbt Snowflake supply chain analytics course",
            "tags": ["Data Engineering", "Supply Chain"], "resourceType": "Course"}
    server.refresh_priority(high)
    assert high["priorityScore"] >= 60

def test_build_checklist_github():
    insp = server.InspectResult()
    subs = server.build_checklist("GitHub", "Repo", insp, "", False, False)
    assert len(subs) == 4 and "README" in subs[0]["title"]

def test_build_checklist_social_extracts_links():
    insp = server.InspectResult()
    insp.outbound_links = ["https://example.com/a"]
    subs = server.build_checklist("LinkedIn", "Social Post", insp,
                                  "post https://example.com/b", False, False)
    links = [s for s in subs if s["subType"] == "Extracted Link"]
    assert len(links) == 2


# ---------- endpoint tests ----------

def test_health():
    assert client.get("/api/health").json()["ok"] is True

def test_state_roundtrip():
    st = client.get("/api/state").json()
    assert {"version", "settings", "sections", "items", "watchlist"} <= set(st)
    st["sections"] = [{"id": "s1", "title": "T", "desc": "", "collapsed": False, "order": 1}]
    st["items"] = [{"id": "i1", "sectionId": "s1", "title": "X", "urlOrPath": "",
                    "platform": "Web", "resourceType": "Video", "category": "General",
                    "tags": [], "status": "Inbox", "effort": "30m", "priorityScore": 0,
                    "priorityLevel": "P4 Low", "manualPriorityBoost": 0, "notes": "",
                    "rawPostText": "", "checklist": [], "createdAt": "", "updatedAt": ""}]
    r = client.post("/api/state", json={"state": st})
    assert r.json()["ok"] is True
    got = client.get("/api/state").json()
    assert got["sections"][0]["title"] == "T"

def test_ingest_local_folder_no_network():
    r = client.post("/api/ingest", json={
        "url": r"C:\Study\SupplyChain_BI",
        "manual_text": "kpis.pdf\nnotes.md\ndemo.mp4"})
    d = r.json()
    assert d["ok"] and d["item"]["platform"] == "Local PC"
    assert d["item"]["resourceType"] == "Folder"
    assert len(d["item"]["checklist"]) == 3
    types = {s["subType"] for s in d["item"]["checklist"]}
    assert {"PDF", "MD", "Video"} <= types

def test_ingest_social_needs_manual_paste():
    r = client.post("/api/ingest", json={
        "url": "https://www.linkedin.com/posts/someone-123",
        "manual_text": "great read https://a.com/1 https://b.com/2"})
    d = r.json()
    assert d["status"] == "needs_manual_paste"
    links = [s for s in d["item"]["checklist"] if s["subType"] == "Extracted Link"]
    assert len(links) == 2

def test_ingest_github_mocked(monkeypatch):
    insp = server.InspectResult()
    insp.ok = True; insp.title = "fake/repo"; insp.description = "dbt airflow spark pipeline"
    insp.extra_text = "data engineering"
    monkeypatch.setattr(server, "inspect_github", lambda url: insp)
    r = client.post("/api/ingest", json={"url": "https://github.com/fake/repo"})
    d = r.json()
    assert d["item"]["resourceType"] == "Repo"
    assert len(d["item"]["checklist"]) == 4
    assert "Data Engineering" in d["item"]["tags"]

def test_ingest_duplicate_detection():
    url = "https://example.com/unique-article"
    client.post("/api/ingest", json={"url": url})
    r = client.post("/api/ingest", json={"url": url + "?utm_source=x"})
    d = r.json()
    assert d["duplicate"] is not None

def test_reorganize_endpoint():
    client.post("/api/ingest", json={
        "url": r"D:\notes\supply chain kpi dashboard.md"})
    r = client.post("/api/reorganize")
    d = r.json()
    assert d["ok"] and d["items"] >= 1
    st = client.get("/api/state").json()
    assert all("sectionId" in i for i in st["items"])

def test_markdown_export():
    r = client.get("/api/export/markdown")
    assert r.status_code == 200 and "ChecklistVault Export" in r.json()["markdown"]
