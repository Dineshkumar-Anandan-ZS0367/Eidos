"""Normalise whatever eidos.query.ask() (or a query_logs row) returns into one display structure.

The query module is built in parallel, so this accepts several reasonable shapes (dict / dataclass / pydantic)
and key aliases, instead of depending on an exact contract:

    {"answer": str, "citations": [...], "evidence"|"results"|"hits": [...],
     "plan"|"trace"|"route": {"intent", "identifiers", "toc_candidates"|"candidates", "scope"|"chosen_scope",
                              "fallback"|"fallback_used", "steps"}}
"""

from __future__ import annotations

import dataclasses
from typing import Any


def to_plain(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_plain(dataclasses.asdict(obj))
    if hasattr(obj, "model_dump"):
        return to_plain(obj.model_dump())
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def _get(d: dict, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, "", [], {}):
            return d[k]
    return default


def _bbox(d: dict) -> dict | None:
    b = _get(d, "bbox_normalized", "bbox", "box")
    if isinstance(b, dict) and {"x0", "y0", "x1", "y1"} <= set(b):
        return {k: float(b[k]) for k in ("x0", "y0", "x1", "y1")}
    if isinstance(b, (list, tuple)) and len(b) == 4:
        return dict(zip(("x0", "y0", "x1", "y1"), map(float, b), strict=True))
    return None


def _evidence_item(e: Any, i: int) -> dict:
    e = to_plain(e)
    if not isinstance(e, dict):
        return {"n": i, "text": str(e)}
    payload = e.get("payload") if isinstance(e.get("payload"), dict) else {}
    nested = e.get("evidence") if isinstance(e.get("evidence"), dict) else {}
    node = e.get("toc_node") if isinstance(e.get("toc_node"), dict) else {}
    node = {"toc_node_id": node.get("id"), "doc_number": node.get("doc_number"), "toc_title": node.get("title")}
    src = {**node, **payload, **nested, **{k: v for k, v in e.items() if v not in (None, "", [], {})}}
    return {
        "n": i,
        "page_id": _get(src, "page_id"),
        "page_number": _get(src, "page_number", "page"),
        "pack_page_number": _get(src, "pack_page_number", "pack_page"),
        "version_id": _get(src, "document_version_id", "version_id"),
        "toc_node_id": _get(src, "toc_node_id", "node_id"),
        "object_id": _get(src, "information_object_id", "object_id"),
        "doc_number": _get(src, "doc_number", "document_number"),
        "title": _get(src, "toc_title", "title", "doc_title"),
        "text": _get(src, "text", "snippet", "content_text", "source_text", "content", default=""),
        "object_type": _get(src, "object_type", "representation", "type"),
        "score": _get(src, "score", "rank_score"),
        "bbox": _bbox(src),
        "source": _get(src, "source", "retriever", "channel"),
        "crop_uri": _get(src, "crop_uri", "source_crop_uri"),
        "image_uri": _get(src, "image_uri"),
        "printed_label": _get(src, "printed_label"),
        "section": _get(src, "section"),
        "view_label": (src.get("view") or {}).get("label") if isinstance(src.get("view"), dict) else None,
        "uncertain": bool(e.get("uncertain")),
        "via": [h.get("rel_type") for h in ((e.get("graph") or {}).get("via") or []) if isinstance(h, dict)],
    }


def _candidate(c: Any) -> dict:
    c = to_plain(c)
    if not isinstance(c, dict):
        return {"label": str(c)}
    signals = _get(c, "signals", "scores", "signal_scores", default={})
    reasons = _get(c, "reasons", "why", "explanation", default=[])
    if isinstance(reasons, str):
        reasons = [reasons]
    return {
        "node_id": _get(c, "toc_node_id", "node_id", "id"),
        "doc_number": _get(c, "doc_number"),
        "title": _get(c, "title"),
        "start_page": _get(c, "start_page"),
        "end_page": _get(c, "end_page"),
        "score": _get(c, "score", "total", "combined_score"),
        "signals": signals if isinstance(signals, dict) else {},
        "reasons": reasons if isinstance(reasons, list) else [str(reasons)],
        "chosen": bool(_get(c, "chosen", "selected", default=False)),
    }


def normalize(res: Any) -> dict:
    r = to_plain(res)
    if not isinstance(r, dict):
        return {"answer": str(r), "citations": [], "evidence": [], "trace": {}, "raw": r}
    plan = _get(r, "plan", "trace", "route", "route_trace", default={})
    plan = plan if isinstance(plan, dict) else {"steps": plan}
    evid_raw = _get(r, "evidence", "results", "hits", "sources", default=[])
    if isinstance(evid_raw, dict):
        evid_raw = list(evid_raw.values())
    evidence = [_evidence_item(e, i + 1) for i, e in enumerate(evid_raw or [])]
    cands = _get(plan, "toc_candidates", "candidates", "toc", "routing", default=[]) or \
        _get(r, "toc_candidates", "candidates", default=[])
    if isinstance(cands, dict):
        cands = _get(cands, "candidates", "nodes", default=[])
    scope = _get(plan, "chosen_scope", "scope", "selected", default=None)
    fallback = _get(plan, "fallback_used", "fallback", "global_fallback", default=None)
    if fallback is None:
        fallback = _get(r, "fallback_used", "fallback", default=False)
    trace = {
        "fallback_reason": _get(plan, "fallback_reason"),
        "confidence": _get(plan, "routing_confidence", "confidence"),
        "answer_mode": _get(plan, "answer_mode", default=_get(r, "answer_mode")),
        "intent": _get(plan, "intent", "question_type", default=_get(r, "intent")),
        "identifiers": _get(plan, "identifiers", "ids", "entities", default=_get(r, "identifiers", default=[])),
        "candidates": [_candidate(c) for c in (cands or [])],
        "scope": scope,
        "fallback": fallback,
        "steps": _get(plan, "steps", "log", default=[]),
        "extra": {k: v for k, v in plan.items() if k not in {
            "intent", "question_type", "identifiers", "ids", "entities", "toc_candidates", "candidates", "toc",
            "routing", "chosen_scope", "scope", "selected", "fallback_used", "fallback", "global_fallback",
            "steps", "log", "fallback_reason", "routing_confidence", "confidence", "answer_mode"}},
    }
    citations = _get(r, "citations", "references", default=[])
    # mark candidates that ended up in the searched scope
    scope_ids = set((scope or {}).get("toc_node_ids") or []) if isinstance(scope, dict) else set()
    for c in trace["candidates"]:
        c["chosen"] = c["chosen"] or (c.get("node_id") in scope_ids)
    return {"answer": _get(r, "answer", "text", "response", default=None), "citations": to_plain(citations) or [],
            "evidence": evidence, "trace": trace, "raw": r}


def from_query_log(row: dict) -> dict:
    return normalize({"plan": row.get("plan") or {}, "results": row.get("results") or [], "answer": row.get("answer")})
