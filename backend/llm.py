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
        '"priorityScore":0-100,'
        '"effort":"5m|15m|30m|1h|3h|10h+|Multi-week",'
        '"description":"one precise sentence describing what this resource actually covers",'
        '"summary":"2-4 sentence factual summary of the CONTENT (topics covered, '
        'what the viewer/reader learns) — ground it in the extracted text, '
        'never invent details",'
        '"checklist":[{"title":"...","subType":"Lesson|Video|Extracted Link|File|Task"}],'
        '"provider":"instructor/channel/org/site name or null",'
        '"level":"beginner|intermediate|advanced|expert or null",'
        '"subject":"one-word main subject",'
        '"frameworks":["framework names mentioned or taught"],'
        '"tools":["tools/platforms used or taught"]}\n'
        "Rules:\n"
        "- tags: 3-6 short tags (English or Arabic). Prefer: AI, Data Science, Data Engineering, "
        "Analytics, Supply Chain, Finance, Management, Operations, Python, SQL, DevOps, BI.\n"
        "- category: single best fit.\n"
        "- priorityScore: 0-100 learning value for a data/AI/BI professional "
        "(supply chain, finance, management context counts high).\n"
        "- effort: realistic total time to work through this resource.\n"
        "- description/summary: MUST reflect the actual extracted content "
        "(transcript/readme/article text), not just the title. Same language "
        "as the resource.\n"
        "- checklist: 3-6 concrete actionable sub-steps that mirror the "
        "resource's REAL structure — video topics/chapters, article sections, "
        "repo components, course modules. Same language as the title. "
        "URLs inside the text become subType \"Extracted Link\" with the URL "
        "inside the title.\n"
        "- provider: who teaches/publishes it (channel, instructor, org, site).\n"
        "- level: audience difficulty — beginner (basics/intro), intermediate, "
        "advanced (deep/pro), expert (research/production internals).\n"
        "- subject: the single main topic (e.g. \"Data Engineering\", \"ML\", "
        "\"Project Management\").\n"
        "- frameworks/tools: only names actually taught or used in the content "
        "(e.g. PyTorch, dbt, Airflow, Docker, Excel, SAP). Empty list if none.\n"
        f"Resource:\ntitle: {item.get('title','')}\n"
        f"url/path: {item.get('urlOrPath','')}\nplatform: {item.get('platform','')}\n"
        f"type: {item.get('resourceType','')}\n"
        f"extracted text: {(extra_context or '')[:8000]}\n"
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
    valid_levels = {"beginner", "intermediate", "advanced", "expert"}

    def _str_list(key, n):
        return [str(x).strip()[:60] for x in (j.get(key) or [])
                if str(x).strip()][:n]

    return {
        "tags": [str(x).strip() for x in (j.get("tags") or [])
                 if str(x).strip()][:8],
        "category": j.get("category")
        if j.get("category") in ("Core Tech", "Business Domain",
                                 "Tools & DevOps", "General") else None,
        "priorityScore": (max(0, min(100, round(j["priorityScore"])))
                          if isinstance(j.get("priorityScore"), (int, float))
                          else None),
        "description": (str(j.get("description") or "").strip()[:400]
                        or None),
        "summary": (str(j.get("summary") or "").strip()[:1200]
                    or None),
        "effort": (j.get("effort") if j.get("effort") in
                   ("5m", "15m", "30m", "1h", "3h", "10h+", "Multi-week")
                   else None),
        "checklist": [{"title": str(c.get("title", "")).strip()[:200],
                       "subType": c.get("subType") if c.get("subType") in valid_sub else "Task"}
                      for c in (j.get("checklist") or [])
                      if str(c.get("title", "")).strip()][:12],
        "provider": (str(j.get("provider") or "").strip()[:80] or None),
        "level": (j.get("level") if j.get("level") in valid_levels else None),
        "subject": (str(j.get("subject") or "").strip()[:60] or None),
        "frameworks": _str_list("frameworks", 6),
        "tools": _str_list("tools", 6),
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
    if res.get("description"):
        item["description"] = res["description"]
    if res.get("summary"):
        item["summary"] = res["summary"]
    if res.get("effort"):
        item["effort"] = res["effort"]
    if res.get("provider") and not item.get("provider"):
        item["provider"] = res["provider"]
    if res.get("level") and not item.get("level"):
        item["level"] = res["level"]
    if res.get("subject") and not item.get("subject"):
        item["subject"] = res["subject"]
    if res.get("frameworks") and not item.get("frameworks"):
        item["frameworks"] = res["frameworks"]
    if res.get("tools") and not item.get("tools"):
        item["tools"] = res["tools"]
    if res.get("checklist") and item.get("resourceType") not in ("Folder", "Repo"):
        item["checklist"] = [
            {"id": uid("sub"),
             "title": c["title"], "urlOrPath": "", "subType": c["subType"],
             "done": False}
            for c in res["checklist"]
        ]
    item["aiEnriched"] = True   # durable marker: this node's AI pass is done —
    return True                 # future re-organizes skip it (sorting only)


def llm_plan_sections(items):
    """Ask the LLM to cluster roadmap items into named sections (Gemini-style
    phases). Returns [{"name": str, "tags": [str]}] or None on any failure.
    Every returned tag group must cover the items' dominant tags."""
    if not items:
        return None
    tag_count = {}
    for it in items:
        for t in (it.get("tags") or ["General"])[:3]:
            tag_count[t] = tag_count.get(t, 0) + 1
    top_tags = [t for t, _ in sorted(tag_count.items(),
                                     key=lambda kv: -kv[1])[:12]]
    if not top_tags:
        return None
    samples = [f"- {it.get('title','')[:70]} [{','.join((it.get('tags') or [])[:3])}]"
               for it in items[:40]]
    prompt = (
        "You organize a personal learning roadmap into sections/phases.\n"
        "Given these resources and their tags, group them into 3-8 coherent "
        "learning sections ordered like a study plan (foundations first, "
        "advanced last).\n"
        "Return ONLY a JSON object (no markdown):\n"
        '{"groups":[{"name":"short section title","tags":["tag1","tag2"]}]}\n'
        "Rules:\n"
        "- name: concise title, Arabic or English (e.g. \"أساسيات هندسة البيانات\").\n"
        "- tags: the dominant tags that belong to this group — use the tags "
        "shown in brackets verbatim.\n"
        "- Every listed tag should appear in exactly one group.\n"
        f"Tags in use: {', '.join(top_tags)}\n"
        "Resources:\n" + "\n".join(samples)
    )
    txt = _generate(prompt, timeout=60)
    if not txt:
        return None
    txt = re.sub(r"```(?:json)?", "", txt)
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None
    try:
        j = json.loads(m.group(0))
    except Exception:
        return None
    groups = j.get("groups")
    if not isinstance(groups, list):
        return None
    out = []
    for g in groups[:10]:
        name = str(g.get("name") or "").strip()[:80]
        tags = [str(t).strip() for t in (g.get("tags") or []) if str(t).strip()]
        if name and tags:
            out.append({"name": name, "tags": tags[:8]})
    return out or None
