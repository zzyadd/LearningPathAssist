"""Obsidian vault export — turns roadmap items into a knowledge graph.

Every item becomes a Markdown note with YAML frontmatter and [[wikilinks]]
to its section (MOC). Obsidian's Graph View then renders the whole roadmap
as an interactive graph for free — no plugin, no account, fully local.

Layout written into <vault>/AutoChecklist/:
    index.md                  — dashboard linking every section
    Sections/<Section>.md     — MOC (map of content) linking its items
    Items/<Item Title>.md     — one note per resource, with checklist tasks
"""

import os
import re


def _safe_name(s, maxlen=80):
    """Filesystem-safe note name that stays readable in Obsidian."""
    s = re.sub(r'[\\/:*?"<>|#^\[\]]', "-", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .-") or "Untitled"
    return s[:maxlen]


def _yaml_list(tags):
    return "[" + ", ".join(str(t) for t in (tags or [])) + "]"


def _item_note(it, sec_title):
    tags = it.get("tags") or []
    fm = ["---",
          f"type: roadmap-item",
          f"platform: {it.get('platform','')}",
          f"resourceType: {it.get('resourceType','')}",
          f"category: {it.get('category','')}",
          f"status: {it.get('status','')}",
          f"priority: {it.get('priorityScore',0)} ({it.get('priorityLevel','')})",
          f"effort: {it.get('effort','')}",
          f"confidence: {it.get('confidence','low')}",
          f"tags: {_yaml_list(tags)}",
          f"url: {it.get('urlOrPath','')}",
          f"created: {it.get('createdAt','')}",
          "---", ""]
    body = [f"# {it.get('title','')}", ""]
    if sec_title:
        body += [f"> Section: [[{sec_title}]]", ""]
    if it.get("urlOrPath"):
        body += [f"**Link:** {it['urlOrPath']}", ""]
    if it.get("notes"):
        body += ["## Notes", "", it["notes"], ""]
    if it.get("rawPostText"):
        body += ["## Raw Post", "", it["rawPostText"], ""]
    subs = it.get("checklist") or []
    if subs:
        body += ["## Checklist", ""]
        for c in subs:
            body.append(f"- [{'x' if c.get('done') else ' '}] {c.get('title','')}")
        body.append("")
    if tags:
        body += ["## Tags", ""]
        body += [f"- `#{t}`" for t in tags] + [""]
    body += ["---", f"*AutoChecklist Engine export — {it.get('updatedAt','')}*"]
    return "\n".join(fm + body) + "\n"


def export_vault(state, vault_dir):
    """Write the whole roadmap as an Obsidian vault folder.
    Returns {ok, files, path} — never raises on bad item data."""
    vault_dir = os.path.expanduser((vault_dir or "").strip())
    if not vault_dir:
        return {"ok": False, "error": "vault path required"}
    base = os.path.join(vault_dir, "AutoChecklist")
    sec_dir = os.path.join(base, "Sections")
    item_dir = os.path.join(base, "Items")
    os.makedirs(sec_dir, exist_ok=True)
    os.makedirs(item_dir, exist_ok=True)

    sections = state.get("sections", [])
    items = state.get("items", [])
    sec_by_id = {s.get("id"): s for s in sections}
    files = 0

    # --- section MOCs ---
    for sec in sorted(sections, key=lambda s: s.get("order", 0)):
        title = _safe_name(sec.get("title", "Section"))
        sec_items = [i for i in items if i.get("sectionId") == sec.get("id")]
        lines = [f"# {sec.get('title','')}", ""]
        if sec.get("desc"):
            lines += [sec["desc"], ""]
        lines += ["## Items", ""]
        for it in sec_items:
            lines.append(f"- [[{_safe_name(it.get('title','Untitled'))}]]")
        lines += ["", f"*{len(sec_items)} items — AutoChecklist*"]
        with open(os.path.join(sec_dir, title + ".md"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        files += 1

    # --- item notes ---
    used = set()
    for it in items:
        name = _safe_name(it.get("title", "Untitled"))
        fname = name
        n = 2
        while fname.lower() in used:
            fname = f"{name} ({n})"
            n += 1
        used.add(fname.lower())
        sec = sec_by_id.get(it.get("sectionId"))
        sec_title = _safe_name(sec.get("title")) if sec else ""
        try:
            with open(os.path.join(item_dir, fname + ".md"), "w",
                      encoding="utf-8") as f:
                f.write(_item_note(it, sec_title))
            files += 1
        except Exception:
            continue

    # --- index / dashboard ---
    idx = ["# AutoChecklist Vault", "",
           "Your learning roadmap as an Obsidian knowledge graph.",
           "Open **Graph view** (left sidebar) to see items, sections and",
           "tag relationships. Every note links back to its section.", "",
           "## Sections", ""]
    for sec in sorted(sections, key=lambda s: s.get("order", 0)):
        idx.append(f"- [[{_safe_name(sec.get('title','Section'))}]]")
    idx += ["", "## Stats", "",
            f"- Items: {len(items)}",
            f"- Sections: {len(sections)}",
            f"- Watchlist: {len(state.get('watchlist', []))}", ""]
    try:
        with open(os.path.join(base, "index.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(idx) + "\n")
        files += 1
    except Exception:
        pass

    return {"ok": True, "files": files, "path": base,
            "items": len(items), "sections": len(sections)}
