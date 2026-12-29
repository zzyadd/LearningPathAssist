"""
ChecklistVault — Local Link Ingestion & Checklist Engine
FastAPI + SQLite backend paired with the dark-mode single-file UI (index.html).

Run:
    pip install -r requirements.txt
    uvicorn server:app --host 127.0.0.1 --port 8000
    # optional: set GITHUB_TOKEN env var for higher GitHub API rate limits
"""

import base64
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.parse
from typing import Optional

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DB_PATH = os.environ.get("CHECKLISTVAULT_DB", "checklist_vault.db")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
HTTP_TIMEOUT = 15.0
UA = {"User-Agent": "ChecklistVault/1.0 (+local learning hub)"}

app = FastAPI(title="ChecklistVault API", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # local-first tool: fine for localhost/file:// use
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# SQLite state store — whole document under one key (same JSON schema as UI)
# ---------------------------------------------------------------------------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    # seed an empty document so GET /api/state always returns valid schema
    if get_state() is None:
        save_state({"version": "1.0", "settings": default_settings(),
                    "sections": [], "items": [], "watchlist": []})

def default_settings():
    return {"gistToken": "", "gistId": "", "autoTagEnabled": True,
            "lastSyncedAt": None, "aiEnabled": False, "aiModel": ""}

def get_state():
    with db() as c:
        row = c.execute("SELECT value FROM app_state WHERE key='main'").fetchone()
    return json.loads(row["value"]) if row else None

def save_state(state):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO app_state (key,value) VALUES ('main',?)",
                  (json.dumps(state, ensure_ascii=False),))

def uid(prefix):
    return f"{prefix}_{int(time.time()*1000):x}{os.urandom(3).hex()}"

def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

# ---------------------------------------------------------------------------
# Taxonomy / scoring engine (port of the JS deterministic engine)
# ---------------------------------------------------------------------------
PLATFORMS = ["YouTube", "Udemy", "Coursera", "GitHub", "LinkedIn", "Facebook",
             "Reddit", "TikTok", "Local PC", "Web"]
TYPES = ["Video", "Playlist", "Channel", "Course", "Repo", "Social Post",
         "Folder", "PDF", "MD", "TXT"]
STATUSES = ["Inbox", "To Review", "In Progress", "Done", "Archived"]
EFFORTS = ["5m", "15m", "30m", "1h", "3h", "10h+", "Multi-week"]
CATEGORIES = ["Core Tech", "Business Domain", "Tools & DevOps", "General"]
EFFORT_ORDER = {"5m": 1, "15m": 2, "30m": 3, "1h": 4, "3h": 5, "10h+": 6, "Multi-week": 7}

TAG_DICT = {
    "AI": ["ai", "llm", "rag", "transformer", "agent", "vlm", "nlp", "gpt",
           "ollama", "fine-tuning", "fine tuning", "embedding", "chatgpt"],
    "Data Science": ["data science", "machine learning", "ml ", "pytorch",
                     "scikit", "statistics", "modelling", "modeling", "apriori",
                     "regression", "classification"],
    "Data Engineering": ["data engineering", "spark", "kafka", "airflow", "dbt",
                         "pipeline", "etl", "snowflake", "bigquery", "docker",
                         "kubernetes", "argocd", "cassandra", "neo4j", "redis",
                         "cap theorem", "sql", "postgres", "postgis", "data stack",
                         "warehouse", "orchestration"],
    "Analytics": ["analytics", "bi", "power bi", "powerbi", "tableau", "dashboard",
                  "excel", "kpi", "maven", "visualization", "reporting"],
    "Supply Chain": ["supply chain", "logistics", "inventory", "shipping", "port",
                     "cscp", "cpim", "cltd", "procurement", "warehouse", "freight",
                     "maritime"],
    "Finance": ["finance", "banking", "accounting", "pnl", "cash flow", "valuation",
                "trading", "candlestick", "risk", "investment", "ledger"],
    "Management": ["management", "strategy", "leadership", "erp", "roadmap",
                   "product", "saas", "b2b", "operations management"],
    "Operations": ["operations", "optimization", "process", "automation",
                   "scheduling", "quality", "sla", "lean", "six sigma"],
}
TECH_PILLARS = ["AI", "Data Science", "Data Engineering", "Analytics"]
BUSINESS_DOMAINS = ["Supply Chain", "Finance", "Management", "Operations"]

def auto_tags(text):
    t = " " + (text or "").lower() + " "
    return [tag for tag, keys in TAG_DICT.items() if any(k in t for k in keys)]

def compute_priority(item):
    text = " ".join([item.get("title", ""), item.get("urlOrPath", ""),
                     item.get("notes", ""), item.get("rawPostText", ""),
                     " ".join(item.get("tags") or [])]).lower()
    # Per-category caps: tech subtotal ≤50, business subtotal ≤35.
    tech_score = min(sum(30 for tag in TECH_PILLARS
                         if any(k in text for k in TAG_DICT[tag])), 50)
    biz_score = min(sum(25 for tag in BUSINESS_DOMAINS
                        if any(k in text for k in TAG_DICT[tag])), 35)
    score = tech_score + biz_score
    if tech_score and biz_score:
        score += 15  # BI intersection bonus
    if item.get("resourceType") in ("Course", "Playlist", "Repo", "Folder"):
        score += 5
    score += item.get("manualPriorityBoost") or 0
    score = max(0, min(100, score))
    return score, level_for(score)

def level_for(s):
    return ("P1 Critical" if s >= 80 else "P2 High" if s >= 60 else
            "P3 Medium" if s >= 35 else "P4 Low")

def refresh_priority(item):
    score, level = compute_priority(item)
    if item.get("aiScored") and isinstance(item.get("aiPriority"), (int, float)):
        score = round((score + item["aiPriority"]) / 2)
        level = level_for(score)
    item["priorityScore"], item["priorityLevel"] = score, level

# ---------------------------------------------------------------------------
# URL normalization / detection / dedupe (port of JS logic)
# ---------------------------------------------------------------------------
TRACKING = re.compile(r"^(utm_.*|si|fbclid|gclid|mc_.*)$")

def normalize_url(u):
    try:
        p = urllib.parse.urlsplit(u.strip())
        qs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        qs = [(k, v) for k, v in qs if not TRACKING.match(k)]
        query = urllib.parse.urlencode(qs)
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path.rstrip("/") or "/",
                                        query, p.fragment)).rstrip("/") if not query else \
               urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, query, p.fragment))
    except Exception:
        return (u or "").rstrip("/")

def detect_platform_type(value):
    v = (value or "").strip()
    low = v.lower()
    if re.match(r"^(file:///|[a-zA-Z]:[\\/]|/home/|/Users/|/mnt/)", v) or \
       re.search(r"\.(pdf|md|txt|mp4|mkv|avi)$", v, re.I):
        if re.search(r"\.pdf$", v, re.I): t = "PDF"
        elif re.search(r"\.md$", v, re.I): t = "MD"
        elif re.search(r"\.txt$", v, re.I): t = "TXT"
        elif re.search(r"\.(mp4|mkv|avi)$", v, re.I): t = "Video"
        else: t = "Folder"
        return "Local PC", t, True
    if "youtu.be/" in low or "youtube.com" in low:
        is_channel = bool(re.search(r"youtube\.com/(?:@|channel/|c/|user/)", low))
        is_playlist = "list=" in low
        t = "Playlist" if is_playlist else ("Channel" if is_channel else "Video")
        return "YouTube", t, False
    if "udemy.com" in low: return "Udemy", "Course", False
    if "coursera.org" in low: return "Coursera", "Course", False
    if "github.com" in low: return "GitHub", "Repo", False
    if "linkedin.com" in low: return "LinkedIn", "Social Post", False
    if "facebook.com" in low or "fb.watch" in low: return "Facebook", "Social Post", False
    if "reddit.com" in low: return "Reddit", "Social Post", False
    if "tiktok.com" in low: return "TikTok", "Social Post", False
    if re.match(r"^https?://", v, re.I): return "Web", "Video", False
    return "Web", "Video", False

def extract_urls(text):
    out = []
    for m in re.finditer(r"https?://[^\s<>\"'()\[\]{}]+", text or "", re.I):
        u = re.sub(r"[.,;:!?]+$", "", m.group(0))
        if u not in out:
            out.append(u)
    return out

def find_duplicate(state, url_or_path):
    n = normalize_url(url_or_path or "")
    if not n:
        return None
    for it in state["items"]:
        if normalize_url(it.get("urlOrPath", "")) == n:
            return it
    return None

# ---------------------------------------------------------------------------
# Link Inspector — server-side fetchers with graceful fallbacks
# ---------------------------------------------------------------------------
class InspectResult:
    def __init__(self):
        self.ok = False
        self.status = "ok"               # ok | partial | needs_manual_paste
        self.title = ""
        self.description = ""
        self.extra_text = ""             # headings, readme summary, post text...
        self.video_entries = []          # [(title, url)] for playlists/channels
        self.outbound_links = []
        self.error = ""

def gh_headers():
    h = dict(UA)
    if GITHUB_TOKEN:
        h["Authorization"] = f"token {GITHUB_TOKEN}"
    return h

def inspect_github(url):
    r = InspectResult()
    m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url)
    if not m:
        r.status = "needs_manual_paste"; return r
    owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2))
    api = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers=gh_headers()) as c:
            meta = c.get(api)
            if meta.status_code != 200:
                r.status = "needs_manual_paste"
                r.error = f"GitHub API {meta.status_code}"
                return r
            d = meta.json()
            r.title = d.get("full_name") or d.get("name") or url
            r.description = d.get("description") or ""
            topics = d.get("topics") or []
            r.extra_text = " ".join(topics) + " " + (d.get("language") or "")
            # README summary
            try:
                rm = c.get(f"{api}/readme", headers={**gh_headers(),
                                                    "Accept": "application/vnd.github.raw"})
                if rm.status_code == 200:
                    r.extra_text += "\n" + rm.text[:1200]
            except Exception:
                pass
            r.ok = True
    except Exception as e:
        r.status = "needs_manual_paste"; r.error = str(e)
    return r

def inspect_youtube(url):
    r = InspectResult()
    # 1) Try yt-dlp (richest data: playlist entries, channel videos)
    try:
        proc = subprocess.run(
            ["yt-dlp", "-J", "--flat-playlist", "--playlist-end", "60",
             "--no-warnings", url],
            capture_output=True, text=True, timeout=40)
        if proc.returncode == 0 and proc.stdout.strip():
            d = json.loads(proc.stdout)
            r.title = d.get("title") or ""
            entries = d.get("entries") or []
            for e in entries[:60]:
                if isinstance(e, dict) and e.get("title"):
                    r.video_entries.append((e["title"], e.get("url") or e.get("id") or ""))
            r.ok = True
            return r
    except Exception:
        pass
    # 2) oEmbed fallback (title + author only)
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as c:
            oe = c.get("https://www.youtube.com/oembed",
                       params={"url": url, "format": "json"})
            if oe.status_code == 200:
                d = oe.json()
                r.title = d.get("title", "")
                r.description = d.get("author_name", "")
                r.ok = True
                r.status = "partial"
                return r
    except Exception:
        pass
    r.status = "needs_manual_paste"
    return r

def inspect_article(url):
    r = InspectResult()
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers=UA, follow_redirects=True) as c:
            resp = c.get(url)
            if resp.status_code != 200:
                r.status = "needs_manual_paste"; r.error = f"HTTP {resp.status_code}"; return r
            soup = BeautifulSoup(resp.text, "html.parser")
            t = soup.find("title")
            r.title = t.get_text(strip=True) if t else ""
            md = soup.find("meta", attrs={"name": "description"}) or \
                 soup.find("meta", attrs={"property": "og:description"})
            if md and md.get("content"):
                r.description = md["content"].strip()
            headings = [h.get_text(" ", strip=True) for h in
                        soup.find_all(["h1", "h2"], limit=10)]
            r.extra_text = "\n".join(h for h in headings if h)
            host = urllib.parse.urlsplit(url).netloc.lower()
            seen = set()
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href.startswith("http"):
                    continue
                h = urllib.parse.urlsplit(href).netloc.lower()
                if h == host or h.endswith("." + host) or "google." in h or "facebook.com/sharer" in h:
                    continue
                if href not in seen:
                    seen.add(href); r.outbound_links.append(href)
                if len(r.outbound_links) >= 15:
                    break
            r.ok = True
    except Exception as e:
        r.status = "needs_manual_paste"; r.error = str(e)
    return r

def inspect_social(url, platform):
    r = InspectResult()
    # Reddit exposes public JSON
    if platform == "Reddit":
        try:
            api_url = re.sub(r"reddit\.com", "www.reddit.com", url.split("?")[0])
            if not api_url.endswith(".json"):
                api_url += ".json"
            with httpx.Client(timeout=HTTP_TIMEOUT, headers=UA) as c:
                resp = c.get(api_url, params={"limit": "5"})
                if resp.status_code == 200:
                    data = resp.json()
                    post = data[0]["data"]["children"][0]["data"]
                    r.title = post.get("title", "")
                    body = post.get("selftext", "") or ""
                    r.extra_text = body[:2000]
                    if post.get("url") and post["url"].startswith("http"):
                        r.outbound_links.append(post["url"])
                    for m in re.finditer(r"https?://[^\s<>\"']+", body):
                        u = m.group(0).rstrip(".,)")
                        if "reddit.com" not in u and u not in r.outbound_links:
                            r.outbound_links.append(u)
                    r.ok = True; r.status = "partial"
                    return r
        except Exception:
            pass
    # Everything else (LinkedIn/FB/TikTok/Coursera/Udemy...) is login-walled.
    r.status = "needs_manual_paste"
    return r

def inspect(url, platform, resource_type):
    if platform == "GitHub":
        return inspect_github(url)
    if platform == "YouTube":
        return inspect_youtube(url)
    if platform == "Reddit":
        return inspect_social(url, platform)
    if platform in ("LinkedIn", "Facebook", "TikTok", "Coursera", "Udemy"):
        return inspect_social(url, platform)
    # Web / articles / unknown http(s)
    return inspect_article(url)

# ---------------------------------------------------------------------------
# Checklist builder (mirrors the JS decomposition rules, richer with real data)
# ---------------------------------------------------------------------------
def build_checklist(platform, rtype, insp: InspectResult, manual_text, is_local, is_folder):
    subs = []
    def add(title, sub_type="Task", url=""):
        subs.append({"id": uid("sub"), "title": title.strip()[:200],
                     "urlOrPath": url, "subType": sub_type, "done": False})

    if platform in ("LinkedIn", "Facebook", "Reddit", "TikTok"):
        add("Read / Watch the post & capture key insights")
        links = list(insp.outbound_links) + extract_urls(manual_text)
        for u in dict.fromkeys(links):
            add(f"Extracted Link: {u}", "Extracted Link", u)
    elif platform == "YouTube" and rtype == "Video":
        add("Watch video & take summary notes", "Video")
    elif platform == "YouTube" and rtype in ("Playlist", "Channel"):
        add("Watch playlist & take summary notes")
        if insp.video_entries:
            for title, u in insp.video_entries:
                add(title, "Video")
        else:
            lines = [l.strip() for l in (manual_text or "").splitlines() if l.strip()]
            for l in lines[:60]:
                add(l, "Video")
    elif platform in ("Udemy", "Coursera"):
        lines = [l.strip() for l in (manual_text or "").splitlines() if l.strip()]
        if lines:
            for l in lines[:80]:
                add(l, "Lesson")
        else:
            add("Complete course curriculum & take notes", "Lesson")
    elif platform == "GitHub" and rtype == "Repo":
        for t in ["Read README & understand architecture",
                  "Inspect core folders & dependencies",
                  "Test / run example locally",
                  "Extract reusable patterns / insights"]:
            add(t)
    elif platform == "Local PC" and rtype == "Folder":
        files = [l.strip() for l in (manual_text or "").splitlines() if l.strip()]
        if files:
            for f in files[:100]:
                ft = ("PDF" if re.search(r"\.pdf$", f, re.I) else
                      "MD" if re.search(r"\.md$", f, re.I) else
                      "TXT" if re.search(r"\.txt$", f, re.I) else
                      "Video" if re.search(r"\.(mp4|mkv|avi)$", f, re.I) else "File")
                add(f, ft if ft != "File" else "File")
        else:
            add("Browse folder & review contents")
    elif platform == "Local PC":
        add("Watch video & take notes" if rtype == "Video" else "Read / review file & take notes")
    elif platform == "Web":
        add("Read article & write key takeaways")
        for u in insp.outbound_links[:10]:
            add(f"Extracted Link: {u}", "Extracted Link", u)
    else:
        add("Open resource & review contents")
    return subs

# ---------------------------------------------------------------------------
# Auto section suggestion (tag-driven, mirrors JS autoAssignSection)
# ---------------------------------------------------------------------------
def suggest_category(tags):
    tech = [t for t in tags if t in TECH_PILLARS]
    biz = [t for t in tags if t in BUSINESS_DOMAINS]
    if tech and biz:
        return "Business Domain" if biz else "Core Tech"
    if biz:
        return "Business Domain"
    if tech:
        return "Core Tech"
    return "General"

def title_case(s):
    return " ".join(w[:1].upper() + w[1:].lower() for w in (s or "").split())

def suggest_section(state, item):
    best, bs = None, 0
    for sec in state.get("sections", []):
        text = " " + ((sec.get("title", "") + " " + sec.get("desc", "")).lower()) + " "
        sc = 0
        for t in item.get("tags") or []:
            if (" " + t.lower() + " ") in text:
                sc += 2
        cat = (item.get("category") or "").lower()
        if cat != "general" and cat in text:
            sc += 1
        if sc > bs:
            bs, best = sc, sec
    if best and bs > 0:
        return best["id"], best["title"]
    basis = (item.get("tags") or [title_case(item.get("category") or "General")])[0]
    name = title_case(basis) + " — Learning"
    for sec in state.get("sections", []):
        if sec.get("title", "").lower() == name.lower():
            return sec["id"], sec["title"]
    return None, name  # UI will create it

# ---------------------------------------------------------------------------
# API models & endpoints
# ---------------------------------------------------------------------------
class IngestReq(BaseModel):
    url: str
    section_hint: Optional[str] = None
    manual_text: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    effort: Optional[str] = None
    priority_boost: Optional[int] = 0

class StateReq(BaseModel):
    state: dict

@app.get("/api/health")
def health():
    return {"ok": True, "ts": now_iso()}

@app.get("/api/state")
def api_get_state():
    st = get_state()
    if st is None:
        st = {"version": "1.0", "settings": default_settings(),
              "sections": [], "items": [], "watchlist": []}
    return st

@app.post("/api/state")
def api_save_state(req: StateReq):
    st = req.state
    st.setdefault("version", "1.0")
    st.setdefault("settings", default_settings())
    st.setdefault("sections", [])
    st.setdefault("items", [])
    st.setdefault("watchlist", [])
    save_state(st)
    return {"ok": True}

@app.get("/api/export/markdown")
def export_markdown():
    st = get_state() or {}
    def prog(it):
        subs = it.get("checklist") or []
        if not subs:
            return (1, 1, 100) if it.get("status") == "Done" else (0, 1, 0)
        d = sum(1 for s in subs if s.get("done"))
        return d, len(subs), round(d / len(subs) * 100)
    md = "# ChecklistVault Export\n\n"
    for sec in sorted(st.get("sections", []), key=lambda s: s.get("order", 0)):
        md += f"\n## {sec.get('title','')}\n{sec.get('desc','')}\n\n"
        for it in [i for i in st.get("items", []) if i.get("sectionId") == sec.get("id")]:
            d, t, p = prog(it)
            md += f"### [{p}%] {it.get('title','')}\n"
            md += (f"- Platform: {it.get('platform')} | Type: {it.get('resourceType')} | "
                   f"Status: {it.get('status')} | Priority: {it.get('priorityScore')} "
                   f"({it.get('priorityLevel')}) | Effort: {it.get('effort')}\n")
            if it.get("urlOrPath"):
                md += f"- Link: {it['urlOrPath']}\n"
            if it.get("tags"):
                md += "- Tags: " + " ".join("#" + x for x in it["tags"]) + "\n"
            if it.get("notes"):
                md += "- Notes: " + it["notes"].replace("\n", " ") + "\n"
            for c in it.get("checklist") or []:
                md += f"- [{'x' if c.get('done') else ' '}] {c.get('title','')}\n"
            md += "\n"
    return JSONResponse({"markdown": md})

@app.post("/api/gist/push")
def gist_push(body: dict):
    token = (body.get("token") or "").strip()
    gist_id = (body.get("gist_id") or "").strip()
    if not token:
        return JSONResponse({"ok": False, "error": "token required"}, status_code=400)
    st = get_state() or {}
    payload = {"files": {"checklist_vault_data.json": {"content": json.dumps(st, ensure_ascii=False)}}}
    headers = {"Authorization": f"token {token}", "Content-Type": "application/json"}
    try:
        with httpx.Client(timeout=30) as c:
            if gist_id:
                r = c.patch(f"https://api.github.com/gists/{gist_id}", json=payload, headers=headers)
            else:
                payload.update({"public": False, "description": "ChecklistVault backup"})
                r = c.post("https://api.github.com/gists", json=payload, headers=headers)
        if r.status_code not in (200, 201):
            return JSONResponse({"ok": False, "error": r.text[:300]}, status_code=502)
        d = r.json()
        st.setdefault("settings", default_settings())
        st["settings"]["gistId"] = d.get("id", gist_id)
        st["settings"]["lastSyncedAt"] = now_iso()
        save_state(st)
        return {"ok": True, "gist_id": d.get("id", gist_id)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)

@app.post("/api/gist/pull")
def gist_pull(body: dict):
    token = (body.get("token") or "").strip()
    gist_id = (body.get("gist_id") or "").strip()
    if not token or not gist_id:
        return JSONResponse({"ok": False, "error": "token and gist_id required"}, status_code=400)
    try:
        with httpx.Client(timeout=30) as c:
            r = c.get(f"https://api.github.com/gists/{gist_id}",
                      headers={"Authorization": f"token {token}"})
        if r.status_code != 200:
            return JSONResponse({"ok": False, "error": r.text[:300]}, status_code=502)
        files = r.json().get("files", {})
        f = files.get("checklist_vault_data.json") or next(iter(files.values()), None)
        if not f or "content" not in f:
            return JSONResponse({"ok": False, "error": "no data file in gist"}, status_code=502)
        st = json.loads(f["content"])
        if "sections" not in st or "items" not in st:
            return JSONResponse({"ok": False, "error": "bad schema"}, status_code=502)
        st["version"] = "1.0"
        st["settings"] = {**default_settings(), **(st.get("settings") or {}),
                          "gistToken": "", "gistId": gist_id, "lastSyncedAt": now_iso()}
        save_state(st)
        return {"ok": True, "state": st}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)

@app.post("/api/ingest")
def ingest(req: IngestReq):
    state = get_state()
    if state is None:
        state = {"version": "1.0", "settings": default_settings(),
                 "sections": [], "items": [], "watchlist": []}

    raw_input = (req.url or "").strip() or (req.manual_text or "").strip()
    platform, rtype, is_local = detect_platform_type(raw_input)
    # manual override if caller passed a URL-looking title but it's actually text
    url_or_path = raw_input if re.match(r"^(https?://|file:///|[a-zA-Z]:[\\/]|/home/|/Users/)", raw_input) else ""

    insp = InspectResult()
    if url_or_path and re.match(r"^https?://", url_or_path, re.I):
        insp = inspect(url_or_path, platform, rtype)
    elif url_or_path:
        insp.status = "ok"  # local path: nothing to fetch

    is_folder = (platform == "Local PC" and rtype == "Folder") or \
                bool(re.search(r"[\\/]$", raw_input))

    # ---- title ----
    title = (insp.title or "").strip() or (req.url or "").strip() or "Untitled"
    if platform == "GitHub" and not insp.title:
        m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url_or_path or "")
        if m:
            title = f"{m.group(1)}/{m.group(2)}"

    # ---- tags / category ----
    corpus = " ".join([title, url_or_path, req.manual_text or "",
                       req.notes or "", insp.description or "",
                       insp.extra_text or ""])
    tags = auto_tags(corpus)
    cat = suggest_category(tags)
    if cat == "General" and platform == "Local PC":
        cat = "Business Domain"

    # ---- checklist ----
    checklist = build_checklist(platform, rtype, insp, req.manual_text or "",
                                is_local, is_folder)
    if not checklist:
        checklist = [{"id": uid("sub"), "title": "Open resource & review contents",
                      "urlOrPath": "", "subType": "Task", "done": False}]

    item = {
        "id": uid("item"),
        "sectionId": "",
        "title": title[:200],
        "urlOrPath": normalize_url(url_or_path) if url_or_path.startswith("http") else url_or_path,
        "platform": platform,
        "resourceType": rtype,
        "category": cat,
        "tags": tags[:8],
        "status": req.status if req.status in STATUSES else "Inbox",
        "effort": req.effort if req.effort in EFFORTS else "30m",
        "priorityScore": 0,
        "priorityLevel": "P4 Low",
        "manualPriorityBoost": max(-20, min(20, req.priority_boost or 0)),
        "notes": req.notes or "",
        "rawPostText": req.manual_text or "",
        "checklist": checklist,
        "createdAt": now_iso(),
        "updatedAt": now_iso(),
    }
    refresh_priority(item)

    # ---- dedupe ----
    dup = find_duplicate(state, item["urlOrPath"])

    # ---- section ----
    sec_id, sec_name = suggest_section(state, item)

    # ---- persist ----
    state["items"].append(item)
    # create suggested section if needed so item isn't orphaned
    if sec_id is None and sec_name:
        max_order = max([s.get("order", 0) for s in state["sections"]] or [0])
        sec = {"id": uid("sec"), "title": sec_name, "desc": "",
               "collapsed": False, "order": max_order + 1}
        state["sections"].append(sec)
        sec_id = sec["id"]
    item["sectionId"] = sec_id or (state["sections"][0]["id"] if state["sections"] else "")
    save_state(state)

    return {
        "ok": True,
        "status": insp.status,
        "inspector": {
            "platform": platform, "type": rtype,
            "fetched_title": insp.title, "description": insp.description,
            "entries_found": len(insp.video_entries),
            "links_found": len(insp.outbound_links),
            "error": insp.error,
        },
        "item": item,
        "suggested_section": sec_name,
        "duplicate": {"id": dup["id"], "title": dup["title"]} if dup else None,
    }

@app.post("/api/reorganize")
def reorganize():
    """Server-side 'AI re-organize': recompute tags, category, priority and
    section assignment for every item, creating sections as needed."""
    state = get_state()
    if state is None:
        state = {"version": "1.0", "settings": default_settings(),
                 "sections": [], "items": [], "watchlist": []}
    changed = 0
    for it in state.get("items", []):
        corpus = " ".join([it.get("title", ""), it.get("urlOrPath", ""),
                           it.get("notes", ""), it.get("rawPostText", ""),
                           " ".join(it.get("tags") or [])])
        auto = auto_tags(corpus)
        merged = list(dict.fromkeys((it.get("tags") or []) + auto))[:10]
        it["tags"] = merged
        it["category"] = suggest_category(merged) if suggest_category(merged) != "General" else it.get("category", "General")
        refresh_priority(it)
        sec_id, sec_name = suggest_section(state, it)
        if sec_id is None and sec_name:
            max_order = max([s.get("order", 0) for s in state["sections"]] or [0])
            sec = {"id": uid("sec"), "title": sec_name, "desc": "",
                   "collapsed": False, "order": max_order + 1}
            state["sections"].append(sec)
            sec_id = sec["id"]
        if sec_id:
            it["sectionId"] = sec_id
        it["updatedAt"] = now_iso()
        changed += 1
    save_state(state)
    return {"ok": True, "items": changed,
            "sections": len(state.get("sections", []))}

# Serve the UI next to the API (optional convenience)
try:
    app.mount("/", StaticFiles(directory=".", html=True), name="ui")
except Exception:
    pass

@app.on_event("startup")
def _startup():
    init_db()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=False)
