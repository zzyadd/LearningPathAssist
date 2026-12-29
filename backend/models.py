"""Shared taxonomy, detection, scoring and pydantic models."""

import os
import re
import time
import urllib.parse
import uuid
from typing import Optional

from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Taxonomy
# ---------------------------------------------------------------------------
PLATFORMS = ["YouTube", "Udemy", "Coursera", "GitHub", "LinkedIn", "Facebook",
             "Reddit", "TikTok", "Local PC", "Web"]
TYPES = ["Video", "Playlist", "Channel", "Course", "Repo", "Social Post",
         "Folder", "PDF", "MD", "TXT"]
STATUSES = ["Inbox", "To Review", "In Progress", "Done", "Archived"]
EFFORTS = ["5m", "15m", "30m", "1h", "3h", "10h+", "Multi-week"]
CATEGORIES = ["Core Tech", "Business Domain", "Tools & DevOps", "General"]

TAG_DICT = {
    "AI": ["ai", "llm", "rag", "transformer", "agent", "vlm", "nlp", "gpt",
           "ollama", "fine-tuning", "fine tuning", "embedding", "chatgpt",
           "whisper", "asr", "speech"],
    "Data Science": ["data science", "machine learning", "ml ", "pytorch",
                     "scikit", "statistics", "modelling", "modeling", "apriori",
                     "regression", "classification", "forecasting"],
    "Data Engineering": ["data engineering", "spark", "kafka", "airflow", "dbt",
                         "pipeline", "etl", "snowflake", "bigquery", "docker",
                         "kubernetes", "argocd", "cassandra", "neo4j", "redis",
                         "cap theorem", "sql", "postgres", "postgis", "data stack",
                         "warehouse", "orchestration", "vector database"],
    "Analytics": ["analytics", "bi", "power bi", "powerbi", "tableau", "dashboard",
                  "excel", "kpi", "maven", "visualization", "reporting",
                  "business intelligence"],
    "Supply Chain": ["supply chain", "logistics", "inventory", "shipping", "port",
                     "cscp", "cpim", "cltd", "procurement", "warehouse", "freight",
                     "maritime", "last mile", "demand planning"],
    "Finance": ["finance", "banking", "accounting", "pnl", "cash flow", "valuation",
                "trading", "candlestick", "risk", "investment", "ledger",
                "financial"],
    "Management": ["management", "strategy", "leadership", "erp", "roadmap",
                   "product", "saas", "b2b", "operations management",
                   "supply chain management"],
    "Operations": ["operations", "optimization", "process", "automation",
                   "scheduling", "quality", "sla", "lean", "six sigma",
                   "ocr", "document processing"],
}
# Immutable base — Domain Packs merge extra keywords on top at runtime.
BASE_TAG_DICT = {k: list(v) for k, v in TAG_DICT.items()}
TECH_PILLARS = ["AI", "Data Science", "Data Engineering", "Analytics"]
BUSINESS_DOMAINS = ["Supply Chain", "Finance", "Management", "Operations"]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"

def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def normalize_url(u):
    try:
        p = urllib.parse.urlsplit((u or "").strip())
        qs = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
              if not re.match(r"^(utm_.*|si|fbclid|gclid|mc_.*)$", k)]
        path = p.path.rstrip("/") or "/"
        out = urllib.parse.urlunsplit((p.scheme, p.netloc, path,
                                       urllib.parse.urlencode(qs), p.fragment))
        return out.rstrip("/") if not qs else out
    except Exception:
        return (u or "").rstrip("/")

def detect_platform_type(value):
    """Returns (platform, resource_type, is_local_path)."""
    v = (value or "").strip()
    low = v.lower()
    if re.match(r"^(file:///|[a-zA-Z]:[\\/]|/home/|/Users/|/mnt/|~/)", v) or \
       re.search(r"\.(pdf|md|txt|mp4|mkv|avi|srt|vtt)$", v, re.I):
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

def _tag_dict():
    """Active keyword dict (base + any enabled Domain Pack). Lazy import
    avoids a circular dependency with packs.py."""
    try:
        from . import packs
        return packs.merged_tag_dict()
    except Exception:
        return TAG_DICT


def auto_tags(text):
    t = " " + (text or "").lower() + " "
    return [tag for tag, keys in _tag_dict().items()
            if any(k in t for k in keys)]

def tag_evidence(text):
    """Explainability: which keywords matched each tag.
    Returns {tag: [matched_keywords]} — shown in UI as tag tooltips."""
    t = " " + (text or "").lower() + " "
    ev = {}
    for tag, keys in _tag_dict().items():
        hits = [k for k in keys if k in t]
        if hits:
            ev[tag] = hits[:4]
    return ev

def level_for(s):
    return ("P1 Critical" if s >= 80 else "P2 High" if s >= 60 else
            "P3 Medium" if s >= 35 else "P4 Low")

def compute_priority(item):
    text = " ".join([item.get("title", ""), item.get("urlOrPath", ""),
                     item.get("notes", ""), item.get("rawPostText", ""),
                     " ".join(item.get("tags") or [])]).lower()
    td = _tag_dict()
    tech_score = min(sum(30 for tag in TECH_PILLARS
                         if any(k in text for k in td[tag])), 50)
    biz_score = min(sum(25 for tag in BUSINESS_DOMAINS
                        if any(k in text for k in td[tag])), 35)
    score = tech_score + biz_score
    if tech_score and biz_score:
        score += 15
    if item.get("resourceType") in ("Course", "Playlist", "Repo", "Folder"):
        score += 5
    score += item.get("manualPriorityBoost") or 0
    score = max(0, min(100, score))
    return score, level_for(score)

def refresh_priority(item):
    score, level = compute_priority(item)
    if item.get("aiScored") and isinstance(item.get("aiPriority"), (int, float)):
        score = round((score + item["aiPriority"]) / 2)
        level = level_for(score)
    item["priorityScore"], item["priorityLevel"] = score, level

def suggest_category(tags):
    tech = [t for t in tags if t in TECH_PILLARS]
    biz = [t for t in tags if t in BUSINESS_DOMAINS]
    if tech and biz:
        return "Business Domain"
    if biz:
        return "Business Domain"
    if tech:
        return "Core Tech"
    return "General"

def title_case(s):
    return " ".join(w[:1].upper() + w[1:].lower() for w in (s or "").split())

def suggest_section(state, item):
    """Return (section_id_or_None, section_title_to_create_or_match)."""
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
    return None, name

# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------
class IngestReq(BaseModel):
    url: str = ""
    section_hint: Optional[str] = None
    manual_text: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    effort: Optional[str] = None
    priority_boost: Optional[int] = 0

class StateReq(BaseModel):
    state: dict

class GistReq(BaseModel):
    token: str = ""
    gist_id: str = ""
