"""Semantic-ish search over roadmap items — 100% free & local.

Two layers, blended:
  1. TF-IDF-lite scorer (pure Python, no deps) — always available.
  2. Ollama embeddings (model `nomic-embed-text`, free/local) — used when the
     Ollama server is reachable; otherwise silently skipped.

Embeddings are cached in memory keyed by item id + updatedAt, so repeat
searches are cheap. Nothing leaves the machine.
"""

import math
import os
import re
from collections import Counter

import httpx

from . import llm

EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
EMBED_TIMEOUT = float(os.environ.get("EMBED_TIMEOUT", "20"))
_WORD = re.compile(r"[a-zA-Z0-9\u0600-\u06FF_]{2,}")


def _tokens(text):
    return _WORD.findall((text or "").lower())


def _item_text(it):
    parts = [it.get("title", ""), it.get("urlOrPath", ""),
             it.get("notes", ""), it.get("rawPostText", ""),
             it.get("category", ""),
             " ".join(it.get("tags") or []),
             it.get("tagEvidence") and " ".join(
                 k for v in it["tagEvidence"].values() for k in v) or ""]
    parts += [c.get("title", "") for c in (it.get("checklist") or [])]
    return " ".join(p for p in parts if p)


# ---------------- TF-IDF-lite ----------------

def _tfidf_scores(items, query):
    docs = [_tokens(_item_text(it)) for it in items]
    q = _tokens(query)
    if not q or not docs:
        return [0.0] * len(items)
    df = Counter()
    for d in docs:
        df.update(set(d))
    n = len(docs)
    idf = {t: math.log(1 + n / (1 + df[t])) for t in set(q) | set(df)}
    qset = Counter(q)
    scores = []
    for d in docs:
        tf = Counter(d)
        s = sum(qset[t] * idf.get(t, 0) *
                (1 + math.log1p(tf.get(t, 0))) for t in qset)
        # phrase bonus: exact substring match in raw text
        scores.append(s)
    mx = max(scores) or 1.0
    return [s / mx for s in scores]


# ---------------- Ollama embeddings ----------------

_embed_cache = {}   # item_id -> (updatedAt, vector)


def _embed(texts, timeout=EMBED_TIMEOUT):
    """POST /api/embed for a list of strings → list of vectors (or None)."""
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=3.0)) as c:
            r = c.post(f"{llm.OLLAMA_URL}/api/embed",
                       json={"model": EMBED_MODEL, "input": texts},
                       timeout=timeout)
            if r.status_code != 200:
                return None
            embs = r.json().get("embeddings") or []
            return embs if len(embs) == len(texts) else None
    except Exception:
        return None


def _cosine(a, b):
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    return dot / (math.sqrt(na) * math.sqrt(nb) + 1e-9)


def _item_vectors(items):
    """Return {item_id: vector} using cache; None if embeddings unavailable."""
    missing_texts, missing_ids = [], []
    vecs = {}
    for it in items:
        key = it.get("id")
        stamp = it.get("updatedAt") or it.get("createdAt") or ""
        hit = _embed_cache.get(key)
        if hit and hit[0] == stamp:
            vecs[key] = hit[1]
        else:
            missing_ids.append(key)
            missing_texts.append(_item_text(it)[:4000])
    if not missing_ids:
        return vecs
    # probe once: embed everything missing in one batch (free/local model)
    embs = _embed(missing_texts[:64])   # cap batch for latency
    if embs is None:
        return None
    for iid, vec in zip(missing_ids[:64], embs):
        stamp = next((i.get("updatedAt") or i.get("createdAt") or ""
                      for i in items if i.get("id") == iid), "")
        _embed_cache[iid] = (stamp, vec)
        vecs[iid] = vec
    return vecs


# ---------------- public API ----------------

def search_items(state, query, limit=20):
    """Return [{item, score, method}] sorted desc. Never raises."""
    items = [i for i in (state or {}).get("items", [])]
    if not items or not (query or "").strip():
        return []
    try:
        tfidf = _tfidf_scores(items, query)
        mx = max(tfidf) or 1.0
        tfidf = [s / mx for s in tfidf]

        method = "tfidf"
        blended = list(tfidf)
        vecs = _item_vectors(items)
        qemb = _embed([query]) if vecs is not None else None
        if qemb:
            qv = qemb[0]
            cos = [_cosine(qv, vecs.get(i.get("id"), []))
                   for i in items]
            cmx = max(cos) or 1.0
            cos = [max(0.0, c) / cmx for c in cos]
            blended = [0.5 * t + 0.5 * c for t, c in zip(tfidf, cos)]
            method = "embeddings+tfidf"

        out = []
        for it, s in zip(items, blended):
            if s <= 0.02:
                continue
            out.append({"item": it, "score": round(s, 4), "method": method})
        out.sort(key=lambda x: -x["score"])
        return out[:limit]
    except Exception:
        return []
