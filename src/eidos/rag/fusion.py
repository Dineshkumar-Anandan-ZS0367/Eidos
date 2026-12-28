"""Rank fusion of the Evidence RAG channels: weighted reciprocal-rank fusion (query.retrieval.fuse) over
canonical evidence keys, so raw scores of different models are never compared. Each candidate keeps every
channel's rank and raw score; duplicates (same Candidate.key()) are merged, keeping all their locations.

Settings: ruleset `rag_retrieval` (config/seed/rag/retrieval.yaml) < profile `rag.retrieval` < call options.
DEFAULTS below are identical to the seed so a database without the ruleset behaves the same."""

from __future__ import annotations

import copy

from sqlalchemy.orm import Session

from eidos.query.retrieval import Hit, fuse

DEFAULTS: dict = {
    "rrf_k": 60,
    "per_signal_limit": 50,
    "snippet_chars": 500,
    "weights": {"semantic": 1.0, "fulltext": 1.0, "identifier": 1.5, "entity": 1.2, "table_row": 1.0,
                "toc_node": 1.0, "reference": 0.5, "subquery": 0.6, "visual": 1.0, "visual_grounded": 0.8},
    "channels": {"lexical": ["fulltext", "table_row"], "text": ["semantic"],
                 "identifier": ["identifier", "entity", "toc_node"], "visual": ["visual", "visual_grounded"]},
    "parallel": True,
    "visual_grounding": {"top_units": 5, "per_unit": 2, "min_overlap": 1, "exclude_object_types": ["residual_text"]},
    "domain_boost": 0.15,
    "graph": {"max_depth": 2, "max_nodes": 60, "max_results": 25},
    "section_pages": {"max_window": 50},
    "page_objects_limit": 40,
}


def settings(s: Session | None = None, overrides: dict | None = None, version_id=None) -> dict:
    """DEFAULTS < ruleset rag_retrieval < profile rag.retrieval < overrides."""
    from eidos.index.config import deep_merge, ruleset_defaults

    cfg = copy.deepcopy(DEFAULTS)
    if s is not None:
        try:
            cfg = deep_merge(cfg, ruleset_defaults("rag_retrieval", s))
            from eidos.index.config import profile_key_for_version
            from eidos.registry import get_profile

            prof = get_profile(profile_key_for_version(version_id, s), s)
            cfg = deep_merge(cfg, ((prof.get("rag") or {}).get("retrieval")) or {})
        except Exception:  # noqa: BLE001 - config tables missing: code defaults
            s.rollback()
    return deep_merge(cfg, overrides or {})


def fuse_refs(signal_hits: dict[str, list[tuple[tuple, float]]], weights: dict, k: int) -> list[dict]:
    """signal -> [(key, raw)] in rank order -> [{key, rrf, score, channels: {signal: {rank, raw}}}], best first.
    Deterministic: ties are broken by the key."""
    raw: dict[tuple, dict] = {}
    hits: dict[str, list[Hit]] = {}
    for name, items in signal_hits.items():
        hits[name] = []
        for key, r in items:
            hits[name].append(Hit(key, raw=float(r or 0.0)))
            raw.setdefault(key, {}).setdefault(name, float(r or 0.0))
    out = []
    for f in fuse(hits, weights or {}, int(k)):
        key = f["hit"].key
        ch = {n: {"rank": v["rank"], "raw": raw.get(key, {}).get(n, v.get("score"))} for n, v in f["signals"].items()}
        out.append({"key": key, "rrf": f["rrf"], "score": f["score"], "channels": ch})
    out.sort(key=lambda f: (-round(f["rrf"], 12), f["key"]))
    return out
