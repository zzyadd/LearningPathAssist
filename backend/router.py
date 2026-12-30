"""Ingest routing: turn any input into a roadmap item."""

import os
import re
import urllib.parse

from . import extractors, llm
from .db import get_state
from .models import (CATEGORIES, EFFORTS, STATUSES, TYPES, auto_tags,
                     detect_platform_type, extract_urls, fill_item_meta,
                     match_creator, normalize_url,
                     now_iso, refresh_priority, suggest_category,
                     suggest_section, tag_evidence, title_case, uid)

VALID_SUBTYPES = {"Lesson", "Video", "Extracted Link", "File", "Task",
                  "PDF", "MD", "TXT"}


def _sub(title, sub_type="Task", url=""):
    return {"id": uid("sub"), "title": title.strip()[:200],
            "urlOrPath": url, "subType": sub_type, "done": False}


def build_checklist(platform, rtype, insp: extractors.InspectResult,
                    manual_text, file_entries):
    subs = []
    if platform in ("LinkedIn", "Facebook", "Reddit", "TikTok"):
        subs.append(_sub("Read / Watch the post & capture key insights"))
        links = list(insp.outbound_links) + extract_urls(manual_text)
        for u in dict.fromkeys(links):
            subs.append(_sub(f"Extracted Link: {u}", "Extracted Link", u))
    elif platform == "YouTube" and rtype == "Video":
        subs.append(_sub("Watch video & take summary notes", "Video"))
    elif platform == "YouTube" and rtype in ("Playlist", "Channel"):
        subs.append(_sub("Watch playlist & take summary notes"))
        if insp.video_entries:
            for t, u in insp.video_entries:
                subs.append(_sub(t, "Video"))
        else:
            for l in [x.strip() for x in (manual_text or "").splitlines() if x.strip()][:60]:
                subs.append(_sub(l, "Video"))
    elif platform in ("Udemy", "Coursera"):
        lines = [x.strip() for x in (manual_text or "").splitlines() if x.strip()]
        if lines:
            for l in lines[:80]:
                subs.append(_sub(l, "Lesson"))
        else:
            subs.append(_sub("Complete course curriculum & take notes", "Lesson"))
    elif platform == "GitHub" and rtype == "Repo":
        for t in ["Read README & understand architecture",
                  "Inspect core folders & dependencies",
                  "Test / run example locally",
                  "Extract reusable patterns / insights"]:
            subs.append(_sub(t))
    elif platform == "Local PC" and rtype == "Folder":
        if file_entries:
            for rel, _full in file_entries:
                ft = ("PDF" if rel.lower().endswith(".pdf") else
                      "MD" if rel.lower().endswith(".md") else
                      "TXT" if rel.lower().endswith(".txt") else
                      "Video" if re.search(r"\.(mp4|mkv|avi|mov|webm)$", rel, re.I)
                      else "File")
                subs.append(_sub(rel, ft))
        else:
            files = [x.strip() for x in (manual_text or "").splitlines() if x.strip()]
            for f in files[:100]:
                ft = ("PDF" if re.search(r"\.pdf$", f, re.I) else
                      "MD" if re.search(r"\.md$", f, re.I) else
                      "TXT" if re.search(r"\.txt$", f, re.I) else
                      "Video" if re.search(r"\.(mp4|mkv|avi)$", f, re.I) else "File")
                subs.append(_sub(f, ft))
            if not files:
                subs.append(_sub("Browse folder & review contents"))
    elif platform == "Local PC":
        subs.append(_sub("Watch video & take notes" if rtype == "Video"
                         else "Read / review file & take notes"))
    elif platform == "Web":
        subs.append(_sub("Read article & write key takeaways"))
        for u in insp.outbound_links[:10]:
            subs.append(_sub(f"Extracted Link: {u}", "Extracted Link", u))
    else:
        subs.append(_sub("Open resource & review contents"))
    return subs


def _item_description(insp):
    """Short human-readable description shown under the item title."""
    d = (insp.description or "").strip()
    if d:
        return re.sub(r"\s+", " ", d)[:400]
    # fall back to a cleaned snippet of extracted text (skip transcripts —
    # they start mid-sentence and read badly as a description)
    t = (insp.extra_text or "").strip()
    if t and insp.confidence == "high" and len(t) < 3000:
        return re.sub(r"\s+", " ", t)[:300]
    return ""


def _build_links(platform, item, insp=None):
    """Labeled link buttons for the card: primary resource + discovered
    outbound links. Gemini-roadmap style — every source is one click away."""
    links = []
    u = item.get("urlOrPath", "")
    if u.startswith("http"):
        label = {"YouTube": "▶ Watch", "GitHub": "🐙 Open Repo",
                 "Udemy": "🎓 Course", "Coursera": "🎓 Course",
                 "Reddit": "👽 Open Post"}.get(platform, "🔗 Open")
        links.append({"label": label, "url": u})
    for lu in (insp.outbound_links if insp else []) or []:
        try:
            host = urllib.parse.urlsplit(lu).netloc.replace("www.", "")
        except Exception:
            host = "link"
        links.append({"label": f"🔗 {host or 'link'}", "url": lu})
    seen, out = set(), []
    for l in links:
        if l["url"] not in seen:
            seen.add(l["url"])
            out.append(l)
    return out[:10]


def find_duplicate(state, url_or_path):
    n = normalize_url(url_or_path or "")
    if not n:
        return None
    for it in state.get("items", []):
        if normalize_url(it.get("urlOrPath", "")) == n:
            return it
    return None


def ingest_payload(payload, insp: extractors.InspectResult,
                   detected_from=None):
    """Core pipeline: InspectResult + user payload → item dict (not yet saved)."""
    state = get_state() or {"version": "1.0", "settings": {},
                            "sections": [], "items": [], "watchlist": []}
    raw_input = detected_from or payload.get("url") or ""
    platform, rtype, is_local = detect_platform_type(raw_input)
    manual_text = payload.get("manual_text") or ""
    notes = payload.get("notes") or ""

    url_or_path = raw_input if re.match(
        r"^(https?://|file:///|[a-zA-Z]:[\\/]|/home/|/Users/|~/)", raw_input) else ""
    if payload.get("stored_path"):
        url_or_path = payload["stored_path"]

    is_folder = (platform == "Local PC" and rtype == "Folder") or \
                payload.get("kind") == "folder"

    title = (insp.title or "").strip() or raw_input.strip() or "Untitled"
    if platform == "GitHub" and not insp.title:
        m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url_or_path or "")
        if m:
            title = f"{m.group(1)}/{m.group(2)}"
    if payload.get("original_name"):
        title = payload.get("title_hint") or payload["original_name"]

    corpus = " ".join([title, url_or_path, manual_text, notes,
                       insp.description or "", insp.extra_text or ""])
    tags = auto_tags(corpus)
    tag_ev = tag_evidence(corpus)   # explainability: which keywords matched
    cat = suggest_category(tags)
    if cat == "General" and platform == "Local PC":
        cat = "Business Domain"

    checklist = build_checklist(platform, rtype, insp, manual_text,
                                insp.file_entries)
    if not checklist:
        checklist = [_sub("Open resource & review contents")]

    item = {
        "id": uid("item"),
        "sectionId": "",
        "title": title[:200],
        "urlOrPath": (normalize_url(url_or_path)
                      if url_or_path.startswith("http") else url_or_path),
        "platform": platform,
        "resourceType": rtype if rtype in TYPES else "Video",
        "category": cat if cat in CATEGORIES else "General",
        "tags": tags[:8],
        "status": payload.get("status") if payload.get("status") in STATUSES else "Inbox",
        "effort": payload.get("effort") if payload.get("effort") in EFFORTS else "30m",
        "priorityScore": 0,
        "priorityLevel": "P4 Low",
        "manualPriorityBoost": max(-20, min(20, payload.get("priority_boost") or 0)),
        "notes": notes,
        "description": _item_description(insp),
        "links": [],   # filled below once urlOrPath/platform are final
        "rawPostText": manual_text,
        "checklist": checklist,
        "checklistAuto": True,   # auto-generated → safe to rebuild on reprocess
        "confidence": insp.confidence if insp.confidence in ("high", "low") else "low",
        "provider": (insp.provider or "")[:80],
        "level": "", "subject": "", "frameworks": [], "tools": [],
        "creatorId": "",
        "tagEvidence": tag_ev,
        "createdAt": now_iso(),
        "updatedAt": now_iso(),
    }

    # ---- optional local LLM enrichment (never crashes) ----
    if llm.llm_enabled(state):
        try:
            res = llm.llm_enrich(item, extra_context=insp.extra_text)
            if res:
                llm_tags = set(res.get("tags") or [])
                llm.apply_llm_result(item, res)
                for t in llm_tags:   # mark LLM-sourced tags in evidence
                    item["tagEvidence"].setdefault(t, []).append("llm")
        except Exception:
            pass

    item["links"] = _build_links(platform, item, insp)

    # ---- rich metadata: deterministic backfill + trusted-creator match ----
    fill_item_meta(item)
    creator = match_creator(state, item)
    if creator:
        item["creatorId"] = creator["id"]

    refresh_priority(item)

    # ---- dedupe ----
    dup = find_duplicate(state, item["urlOrPath"])

    # ---- section ----
    sec_id, sec_name = suggest_section(state, item)
    if sec_id is None and sec_name:
        max_order = max([s.get("order", 0) for s in state.get("sections", [])] or [0])
        sec = {"id": uid("sec"), "title": sec_name, "desc": "",
               "collapsed": False, "order": max_order + 1}
        state.setdefault("sections", []).append(sec)
        sec_id = sec["id"]
        # persist NOW — get_state() returns a fresh copy each call, so
        # without this the auto-created section would be lost and the item
        # would point at a sectionId that doesn't exist (invisible item).
        from .db import save_state
        save_state(state)
    if sec_id:
        item["sectionId"] = sec_id
    elif state.get("sections"):
        item["sectionId"] = state["sections"][0]["id"]

    return {"item": item, "suggested_section": sec_name,
            "duplicate": {"id": dup["id"], "title": dup["title"]} if dup else None,
            "inspector": {
                "platform": platform, "type": rtype,
                "status": insp.status, "confidence": insp.confidence,
                "fetched_title": insp.title, "description": insp.description,
                "entries_found": len(insp.video_entries) + len(insp.file_entries),
                "links_found": len(insp.outbound_links),
                "error": insp.error,
            }}


def reprocess_item(item, insp: extractors.InspectResult):
    """Re-run tagging/scoring/extraction enrichment on an EXISTING item
    (used by pending mobile captures and the manual re-process button).
    Rebuilds the checklist only when it was auto-generated — manual edits
    are never wiped."""
    corpus = " ".join([item.get("title", ""), item.get("urlOrPath", ""),
                       item.get("notes", ""), item.get("rawPostText", ""),
                       insp.description or "", insp.extra_text or "",
                       " ".join(item.get("tags") or [])])
    tags = auto_tags(corpus)
    if tags:
        item["tags"] = tags[:8]
    item["tagEvidence"] = tag_evidence(corpus)
    cat = suggest_category(item.get("tags") or [])
    if cat != "General":
        item["category"] = cat
    if insp.confidence in ("high", "low"):
        item["confidence"] = insp.confidence
    item["pendingProcess"] = False
    if not item.get("description"):
        item["description"] = _item_description(insp)
    item["links"] = _build_links(
        item.get("platform", ""), item, insp)
    if item.get("checklistAuto", True):
        platform, rtype, _ = detect_platform_type(
            item.get("urlOrPath") or item.get("title", ""))
        subs = build_checklist(platform, rtype, insp,
                               item.get("rawPostText", ""), insp.file_entries)
        if subs:
            item["checklist"] = subs
    refresh_priority(item)
    item["updatedAt"] = now_iso()
    return item


def persist_ingest(result):
    """Insert item into state. `duplicate` is informational — the item is
    still saved; the UI offers to open/merge the pre-existing one."""
    state = get_state()
    if state is None:
        return
    state.setdefault("items", []).append(result["item"])
    from .db import save_state
    save_state(state)
    return result["item"]
