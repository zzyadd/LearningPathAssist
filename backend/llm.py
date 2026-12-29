"""Local LLM provider interface (Ollama) with deterministic fallback.

The engine NEVER crashes on LLM failure — every function returns None and the
caller falls back to the keyword/regex engine.
"""

import json
import os
import re

import httpx

from .models import uid

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1:8b")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "45"))


def llm_enabled(state):
    s = (state or {}).get("settings") or {}
    return bool(s.get("llmEnabled", True))


def _generate(prompt, timeout=LLM_TIMEOUT):
    """Raw Ollama /api/generate call. Returns text or None."""
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=3.0)) as c:
            r = c.post(f"{OLLAMA_URL}/api/generate",
                       json={"model": OLLAMA_MODEL, "prompt": prompt,
                             "stream": False, "options": {"temperature": 0.1}},
                       timeout=timeout)
            if r.status_code != 200:
                return None
            return (r.json().get("response") or "").strip()
    except Exception:
        return None


def llm_available():
    try:
        with httpx.Client(timeout=httpx.Timeout(2.0, connect=1.5)) as c:
            return c.get(f"{OLLAMA_URL}/api/tags").status_code == 200
    except Exception:
        return False


def llm_enrich(item, extra_context=""):
    """Ask the LLM to enrich one item. Returns dict or None on any failure.

    Result shape: {tags, category, priorityScore, checklist:[{title,subType}]}
    """
    prompt = (
        "You are a classification engine for a personal learning roadmap app.\n"
        "The input may be Arabic, English, or mixed — understand all of it.\n"
        "Return ONLY a JSON object (no markdown) with schema:\n"
        '{"tags":["..."],"category":"Core Tech|Business Domain|Tools & DevOps|General",'
        '"priorityScore":0-100,"checklist":[{"title":"...","subType":"Lesson|Video|Extracted Link|File|Task"}]}\n'
        "Rules:\n"
        "- tags: 3-6 short tags (English or Arabic). Prefer: AI, Data Science, Data Engineering, "
        "Analytics, Supply Chain, Finance, Management, Operations, Python, SQL, DevOps, BI.\n"
        "- category: single best fit.\n"
        "- priorityScore: 0-100 learning value for a data/AI/BI professional "
        "(supply chain, finance, management context counts high).\n"
        "- checklist: 3-6 concrete actionable sub-steps decomposing this resource. "
        "Same language as the resource title. URLs inside the text become "
        "subType \"Extracted Link\" with the URL inside the title.\n"
        f"Resource:\ntitle: {item.get('title','')}\n"
        f"url/path: {item.get('urlOrPath','')}\nplatform: {item.get('platform','')}\n"
        f"type: {item.get('resourceType','')}\n"
        f"extracted text: {(extra_context or '')[:3000]}\n"
        f"notes: {(item.get('notes') or '')[:800]}"
    )
    txt = _generate(prompt)
    if not txt:
        return None
    txt = re.sub(r"```(?:json)?", "", txt)
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None
    try:
        j = json.loads(m.group(0))
    except Exception:
        t = m.group(0)[: m.group(0).rfind("}") + 1]
        try:
            j = json.loads(t)
        except Exception:
            return None
    valid_sub = {"Lesson", "Video", "Extracted Link", "File", "Task",
                 "PDF", "MD", "TXT"}
    return {
        "tags": [str(x).strip() for x in (j.get("tags") or [])
                 if str(x).strip()][:8],
        "category": j.get("category")
        if j.get("category") in ("Core Tech", "Business Domain",
                                 "Tools & DevOps", "General") else None,
        "priorityScore": (max(0, min(100, round(j["priorityScore"])))
                          if isinstance(j.get("priorityScore"), (int, float))
                          else None),
        "checklist": [{"title": str(c.get("title", "")).strip()[:200],
                       "subType": c.get("subType") if c.get("subType") in valid_sub else "Task"}
                      for c in (j.get("checklist") or [])
                      if str(c.get("title", "")).strip()][:12],
    }


def apply_llm_result(item, res):
    """Merge an llm_enrich() result into an item in place."""
    if not res:
        return False
    if res.get("tags"):
        item["tags"] = list(dict.fromkeys(
            (item.get("tags") or []) + res["tags"]))[:10]
    if res.get("category"):
        item["category"] = res["category"]
    if res.get("priorityScore") is not None:
        item["aiPriority"] = res["priorityScore"]
        item["aiScored"] = True
    if res.get("checklist") and item.get("resourceType") not in ("Folder", "Repo"):
        item["checklist"] = [
            {"id": uid("sub"),
             "title": c["title"], "urlOrPath": "", "subType": c["subType"],
             "done": False}
            for c in res["checklist"]
        ]
    return True
