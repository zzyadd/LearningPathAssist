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
LEVELS = ["beginner", "intermediate", "advanced", "expert"]

# Curated vocabularies for rich metadata — matched against title+extracted
# text so every item carries subject/framework/tool signals even without LLM.
FRAMEWORKS = {
    "PyTorch": ["pytorch", "torch"],
    "TensorFlow": ["tensorflow"],
    "scikit-learn": ["scikit-learn", "sklearn"],
    "dbt": ["dbt"],
    "Apache Airflow": ["airflow"],
    "Apache Spark": ["spark", "pyspark"],
    "Apache Kafka": ["kafka"],
    "React": ["react", "jsx"],
    "Next.js": ["next.js", "nextjs"],
    "Vue.js": ["vue.js", "vuejs"],
    "Angular": ["angular"],
    "Django": ["django"],
    "Flask": ["flask"],
    "FastAPI": ["fastapi"],
    "LangChain": ["langchain"],
    "Hugging Face": ["huggingface", "hugging face"],
    "Snowflake": ["snowflake"],
    "Power BI": ["power bi", "powerbi"],
    "Tableau": ["tableau"],
    "SAP": ["sap ", "sap/"],
    "Oracle": ["oracle"],
}
TOOLS = {
    "Python": ["python"],
    "SQL": [" sql", "sql ", "postgresql", "mysql", "bigquery"],
    "Git": ["git ", "github", "gitlab"],
    "Jupyter": ["jupyter", "ipython", "notebook"],
    "VS Code": ["vs code", "vscode", "visual studio code"],
    "Linux": ["linux", "ubuntu", "bash", "terminal"],
    "Docker": ["docker", "container"],
    "Kubernetes": ["kubernetes", "k8s"],
    "Terraform": ["terraform", "iac"],
    "AWS": ["aws", "amazon web services"],
    "GCP": ["gcp", "google cloud"],
    "Azure": ["azure"],
    "PostgreSQL": ["postgresql", "postgres"],
    "MongoDB": ["mongodb"],
    "Redis": ["redis"],
    "Neo4j": ["neo4j"],
    "Cassandra": ["cassandra"],
    "Excel": ["excel"],
    "Whisper": ["whisper"],
    "Ollama": ["ollama"],
    "MLflow": ["mlflow"],
}
LEVEL_KEYWORDS = {
    "expert": ["expert", "deep internals", "under the hood", "masterclass",
               "خبير", "متقدم جدا"],
    "advanced": ["advanced", "deep dive", "production-grade", "internals",
                 "متقدم", "معمق", "محترف"],
    "beginner": ["beginner", "basics", "basic ", "intro", "introduction",
                 "from scratch", "fundamentals", "starter", "أساسيات",
                 "للمبتدئين", "بداية", "مدخل"],
    "intermediate": ["intermediate", "middle", "next level", "متوسط"],
}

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
    if item.get("creatorId"):          # trusted-source boost
        score += 10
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

def detect_level(text):
    """Guess content difficulty from keywords. Most severe match wins."""
    t = " " + (text or "").lower() + " "
    for lvl in ("expert", "advanced", "beginner", "intermediate"):
        if any(k in t for k in LEVEL_KEYWORDS[lvl]):
            return lvl
    return ""


def detect_frameworks_tools(text):
    """Return (frameworks, tools) — canonical names whose keywords appear."""
    t = " " + (text or "").lower() + " "
    fw = [n for n, keys in FRAMEWORKS.items()
          if any(k in t for k in keys)]
    tl = [n for n, keys in TOOLS.items()
          if any(k in t for k in keys)]
    return fw[:6], tl[:6]


def fill_item_meta(item):
    """Deterministic backfill of rich metadata — never overwrites values
    already set (LLM or manual)."""
    text = " ".join([item.get("title", ""), item.get("urlOrPath", ""),
                     item.get("notes", ""), item.get("rawPostText", ""),
                     item.get("description", ""),
                     " ".join(item.get("tags") or []),
                     item.get("category", "")])
    if not item.get("level"):
        lvl = detect_level(text)
        if lvl:
            item["level"] = lvl
    if not item.get("subject"):
        tags = item.get("tags") or []
        if tags:
            item["subject"] = title_case(tags[0])
    if not item.get("frameworks") or not item.get("tools"):
        fw, tl = detect_frameworks_tools(text)
        if not item.get("frameworks") and fw:
            item["frameworks"] = fw
        if not item.get("tools") and tl:
            item["tools"] = tl
    return item


def _norm_domain(url):
    try:
        return urllib.parse.urlsplit(url or "").netloc.lower().lstrip("www.")
    except Exception:
        return ""


def match_creator(state, item):
    """Find a trusted creator matching this item by URL domain, channel
    handle, or provider name. Returns the creator dict or None."""
    creators = (state or {}).get("creators") or []
    if not creators:
        return None
    item_url = (item.get("urlOrPath") or "").lower()
    provider = (item.get("provider") or "").strip().lower()
    dom = _norm_domain(item_url)
    for cr in creators:
        urls = [u for u in (cr.get("urls") or {}).values() if u]
        name = (cr.get("name") or "").strip().lower()
        for u in urls:
            ul = u.lower()
            ud = _norm_domain(ul)
            # domain match for websites; substring match for channel/profile URLs
            if ud and dom and (dom == ud or dom.endswith("." + ud)):
                return cr
            if "youtube.com" in ul or "youtu.be" in ul:
                handle = ul.split("youtube.com/")[-1].strip("/").lower()
                if handle and handle in item_url:
                    return cr
            elif ul and ul in item_url:
                return cr
        if name and provider and (provider == name or
                                  provider in name or name in provider):
            return cr
    return None


def creator_by_id(state, cid):
    for cr in (state or {}).get("creators") or []:
        if cr.get("id") == cid:
            return cr
    return None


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
