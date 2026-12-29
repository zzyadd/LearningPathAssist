"""Domain Packs — exportable scoring/tagging presets.

A pack is a plain JSON object:
    {"name": "...", "description": "...",
     "keywords": {"<existing tag>": ["extra", "keywords"]},
     "category": "Core Tech|Business Domain|Tools & DevOps|General"}

Packs only ADD keywords to the built-in taxonomy tags — they never remove
scoring pillars, so priority math stays consistent. Custom packs are stored
inside state.settings.customPacks and can be exported/imported as JSON files
(shareable, zero-cost, no service needed).
"""

import copy

from .models import BASE_TAG_DICT, TAG_DICT

BUILTIN_PACKS = {
    "general": {
        "name": "General (default)",
        "description": "Built-in taxonomy — balanced Tech × Business scoring.",
        "keywords": {},
    },
    "supply-chain": {
        "name": "Supply Chain & Operations",
        "description": "Boosts logistics, procurement, warehouse and ops terms.",
        "keywords": {
            "Supply Chain": ["procurement", "freight", "customs", "hs code",
                             "landed cost", "safety stock", "eoq",
                             "material requirements planning", "mrp", "wms",
                             "tms", "3pl", "fourth party logistics", "4pl",
                             "demand forecast", "port congestion", "bullwhip",
                             "vendor managed inventory", "vmi", "cross dock",
                             "last mile delivery", "cold chain", "harmonized"],
            "Operations": ["erp", "sap", "oracle", "workforce planning",
                           "capacity planning", "sla", "kpi dashboard",
                           "continuous improvement", "kaizen", "oee",
                           "total productive maintenance", "tpm"],
            "Analytics": ["control tower", "otd", "perfect order",
                          "inventory turns", "fill rate", "forecast accuracy"],
        },
    },
    "finance-bi": {
        "name": "Finance & Business Intelligence",
        "description": "Boosts accounting, FP&A, BI tooling and reporting terms.",
        "keywords": {
            "Finance": ["ifrs", "gaap", "npv", "irr", "wacc", "ebitda",
                        "ebit", "capex", "opex", "balance sheet",
                        "income statement", "cash flow statement",
                        "working capital", "days sales outstanding", "dso",
                        "accounts payable", "accounts receivable", "fp&a",
                        "budgeting", "forecasting revenue", "audit"],
            "Analytics": ["power bi", "tableau", "looker", "dax", "power query",
                          "cohort analysis", "retention", "churn",
                          "unit economics", "ltv", "cac", "arr", "mrr",
                          "sql reporting", "semantic layer", "olap",
                          "data visualization best practices"],
            "Data Engineering": ["elt", "data mesh", "data vault", "star schema",
                                 "fact table", "dimension table"],
        },
    },
    "ai-data": {
        "name": "AI & Data Engineering",
        "description": "Boosts LLM, MLOps, vector DB and modern data-stack terms.",
        "keywords": {
            "AI": ["llm", "rag", "fine-tune", "finetune", "lora", "qlora",
                   "vector database", "embeddings", "langchain", "llamaindex",
                   "agents", "tool use", "prompt engineering", "guardrails",
                   "evals", "llmops", "multimodal", "ragas", "chunking",
                   "reranking", "semantic search", "ollama", "vllm", "onnx"],
            "Data Engineering": ["spark", "kafka", "airflow", "dbt", "etl",
                                 "elt", "snowflake", "bigquery", "databricks",
                                 "redshift", "clickhouse", "duckdb", "delta lake",
                                 "iceberg", "kafka connect", "flink", "beam",
                                 "data pipeline", "streaming", "cdc",
                                 "debezium", "great expectations", "mlops",
                                 "feature store", "feast"],
            "Data Science": ["pytorch", "tensorflow", "scikit-learn", "xgboost",
                             "lightgbm", "feature engineering", "hyperparameter",
                             "cross validation", "time series", "prophet",
                             "anomaly detection", "recommendation", "nlp",
                             "computer vision"],
        },
    },
}

# Runtime overlay applied on top of BASE_TAG_DICT.
_ACTIVE_KEYWORDS = {}


def merged_tag_dict():
    """TAG_DICT with the active pack's extra keywords merged in."""
    if not _ACTIVE_KEYWORDS:
        return TAG_DICT
    out = {tag: list(keys) for tag, keys in BASE_TAG_DICT.items()}
    for tag, keys in _ACTIVE_KEYWORDS.items():
        if tag in out:
            out[tag] = out[tag] + [k for k in keys if k not in out[tag]]
    return out


def _custom_packs(state):
    return ((state or {}).get("settings") or {}).get("customPacks") or []


def list_packs(state):
    """All packs visible to the UI: builtins + user-imported customs."""
    out = []
    for key, p in BUILTIN_PACKS.items():
        out.append({"id": key, "name": p["name"],
                    "description": p.get("description", ""),
                    "builtin": True,
                    "keywords": sum(len(v) for v in p["keywords"].values())})
    for i, p in enumerate(_custom_packs(state)):
        out.append({"id": f"custom:{i}", "name": p.get("name", f"Custom {i+1}"),
                    "description": p.get("description", ""),
                    "builtin": False,
                    "keywords": sum(len(v) for v in
                                    (p.get("keywords") or {}).values())})
    return out


def _pack_keywords(pack_id, state):
    if pack_id in BUILTIN_PACKS:
        return BUILTIN_PACKS[pack_id]["keywords"]
    if isinstance(pack_id, str) and pack_id.startswith("custom:"):
        try:
            idx = int(pack_id.split(":", 1)[1])
            return (_custom_packs(state)[idx].get("keywords") or {})
        except Exception:
            return {}
    return {}


def activate(state, pack_id):
    """Set the active pack in settings and rebuild the keyword overlay."""
    global _ACTIVE_KEYWORDS
    _ACTIVE_KEYWORDS = _pack_keywords(pack_id or "general", state)
    st = state.setdefault("settings", {})
    st["activePack"] = pack_id or "general"


def init_from_state(state):
    """Called on startup / state load so the overlay matches settings."""
    activate(state or {}, ((state or {}).get("settings") or {})
             .get("activePack", "general"))


def export_pack(pack_id, state):
    """Return a portable JSON-able dict for a pack (builtin or custom)."""
    kw = _pack_keywords(pack_id, state)
    if pack_id in BUILTIN_PACKS:
        name = BUILTIN_PACKS[pack_id]["name"]
        desc = BUILTIN_PACKS[pack_id].get("description", "")
    elif isinstance(pack_id, str) and pack_id.startswith("custom:"):
        try:
            p = _custom_packs(state)[int(pack_id.split(":", 1)[1])]
            name, desc = p.get("name", "Custom"), p.get("description", "")
        except Exception:
            return None
    else:
        return None
    return {"name": name, "description": desc, "keywords": kw}


def validate_pack(obj):
    """Sanity-check an imported pack dict. Returns cleaned pack or None."""
    if not isinstance(obj, dict):
        return None
    name = str(obj.get("name") or "Custom Pack")[:80]
    desc = str(obj.get("description") or "")[:300]
    kw = obj.get("keywords")
    if not isinstance(kw, dict):
        return None
    clean = {}
    valid_tags = set(BASE_TAG_DICT.keys())
    for tag, words in kw.items():
        if tag not in valid_tags or not isinstance(words, list):
            continue
        ws = [str(w).strip().lower()[:60] for w in words
              if str(w).strip()][:200]
        if ws:
            clean[tag] = ws
    if not clean:
        return None
    return {"name": name, "description": desc, "keywords": clean}


def import_pack(state, obj):
    """Add a validated custom pack to settings.customPacks. Returns its id."""
    pack = validate_pack(obj)
    if not pack:
        return None
    st = state.setdefault("settings", {})
    customs = st.setdefault("customPacks", [])
    customs.append(pack)
    return f"custom:{len(customs) - 1}"
