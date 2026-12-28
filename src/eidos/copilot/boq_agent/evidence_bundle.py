"""Evidence bundle of one BOQ row (spec §8): the merged, deduplicated output of every retrieval worker.

    build(row, plan, results, vcfg, acfg) -> (bundle: [BundleItem dict], metrics)

- one entry per evidence unit (calc.evidence_key: the same region / row found by several queries or workers counts
  once; two regions of one page stay two entries); it keeps every query id and worker that found it
- evidence_id = sha of the key (stable across runs: feedback and answers cite it)
- applicable_fields = union of the target fields of the queries that found it ("*" = every row field)
- validation_status from validators.identity on the evidence text: names_item / partial / wrong_item / unrelated,
  parent_scope for the parent worker's hits that do not name the item
- commercial_source only for hits of the commercial worker (approved commercial documents)
- ordered names_item > partial > parent_scope > unrelated > wrong_item, then best rank / score; capped at
  retrieval.max_evidence (wrong_item entries are kept, at the end, so the evaluator can show why they were rejected)
"""

from __future__ import annotations

import hashlib
import re

from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.state import BundleItem, RowQueryPlan

STATUS_ORDER = {"names_item": 0, "partial": 1, "parent_scope": 2, "unchecked": 3, "unrelated": 4, "wrong_item": 5}


def evidence_id(key: str) -> str:
    return "ev_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _text(e) -> str:
    ex = e.extracted or {}
    parts = [e.source_text or ""]
    for k in ("value", "unit", "observation", "description"):
        if ex.get(k) not in (None, ""):
            parts.append(str(ex.get(k)))
    attrs = ex.get("attributes")
    if isinstance(attrs, dict):
        parts.extend(f"{k} {v}" for k, v in attrs.items() if v not in (None, ""))
    return " ".join(p for p in parts if p)


def _tag(text: str, identifiers: list[str]) -> str | None:
    up = text.upper()
    for i in identifiers or []:
        if i and i.upper() in up:
            return i
    return None


def _item_words(plan: RowQueryPlan, row: BoqRow) -> list[str]:
    words = [w for w in str(plan.slots.get("item") or "").split() if len(w) >= 3]
    return words or [w for w in re.findall(r"[A-Za-z]{4,}", row.description or "")][:6]


def row_voltages(row: BoqRow) -> set[float]:
    """The row's voltage grade: its own text, else its nearest parent that states one (sibling cables of another
    grade print another voltage)."""
    from eidos.copilot.boq_agent import validators

    own = validators.voltages(" ".join(x for x in (row.item_label, row.description) if x))
    if own:
        return own
    for p in reversed(row.parent_context or []):
        v = validators.voltages(str(p or ""))
        if v:
            return v
    return set()


def classify(text: str, row: BoqRow, plan: RowQueryPlan, patterns: list[str], vcfg: dict, *,
             scope: str = "item") -> tuple[str, dict]:
    from eidos.copilot.boq_agent import validators

    icfg = vcfg.get("identity") or {}
    rv = row_voltages(row) if icfg.get("voltage_check", True) else set()
    status, detail = validators.identity(text, _item_words(plan, row), list(plan.slots.get("spec_tokens") or []),
                                         patterns, label=row.item_label,
                                         min_subject_hits=int(icfg.get("min_subject_hits") or 1), row_voltages=rv)
    if scope == "parent" and status in ("unrelated", "partial") and not detail.get("spec_found"):
        parent = [w for w in str(plan.slots.get("parent") or "").split() if len(w) >= 3]
        if parent and any(w.upper() in text.upper() for w in parent):
            return "parent_scope", {**detail, "parent": True}
    return status, detail


def build(row: BoqRow | dict, plan: RowQueryPlan | dict, results: list[dict], *, vcfg: dict, acfg: dict,
          patterns: list[str] | None = None) -> tuple[list[dict], dict]:
    from eidos.copilot.calc import as_evidence, evidence_key

    row = row if isinstance(row, BoqRow) else BoqRow.from_dict(row)
    plan = plan if isinstance(plan, RowQueryPlan) else RowQueryPlan(**plan)
    fields_of = {q.query_id: list(q.target_fields or []) for q in plan.queries}
    for r in results:  # feedback queries of later rounds are not in the original plan
        for q in r.get("query_defs") or []:
            fields_of.setdefault(q["query_id"], list(q.get("target_fields") or []))
    all_fields = list(row.target_fields)
    ids = list(plan.slots.get("identifier_list") or [])
    by_key: dict[str, dict] = {}
    raw = 0
    for res in results:
        for hit in res.get("items") or []:
            e = as_evidence(hit.get("item"))
            if e is None:
                continue
            raw += 1
            key = evidence_key(e)
            qid = hit.get("query_id")
            tf = fields_of.get(qid) or ["*"]
            tf = all_fields if "*" in tf else [f for f in tf if f in all_fields] or all_fields
            cur = by_key.get(key)
            if cur is None:
                by_key[key] = cur = {"e": e, "qids": [], "workers": [], "fields": [], "rank": hit.get("rank") or 99,
                                     "commercial": False, "scopes": set(), "score": e.score}
            if qid and qid not in cur["qids"]:
                cur["qids"].append(qid)
            w = hit.get("worker")
            if w and w not in cur["workers"]:
                cur["workers"].append(w)
            for f in tf:
                if f not in cur["fields"]:
                    cur["fields"].append(f)
            cur["rank"] = min(cur["rank"], hit.get("rank") or 99)
            cur["commercial"] = cur["commercial"] or bool(hit.get("commercial"))
            cur["scopes"].add(hit.get("scope") or "item")
            if e.score is not None and (cur["score"] is None or e.score > cur["score"]):
                cur["score"] = e.score
    bundle: list[BundleItem] = []
    for key, c in by_key.items():
        e = c["e"]
        text = _text(e)
        scope = "item" if "item" in c["scopes"] else "parent"
        status, detail = classify(text, row, plan, patterns or [], vcfg, scope=scope)
        ex = e.extracted or {}
        bundle.append(BundleItem(
            evidence_id=evidence_id(key), source_document_id=e.document_version_id,
            source_document_name=e.doc_number, source_revision=e.revision, page_number=e.page_number,
            page_id=e.page_id, drawing_number=e.doc_number, equipment_tag=_tag(text, ids),
            evidence_region={"region_id": e.region_id, "bbox": e.bbox} if (e.region_id or e.bbox) else None,
            extracted_text=(e.source_text or "")[:2000] or None,
            visual_observation=ex.get("observation") if isinstance(ex.get("observation"), str) else None,
            source_type=e.source_type, retrieval_query_id=c["qids"][0] if c["qids"] else None,
            retrieval_query_ids=c["qids"], retrieval_method=e.retrieval_method, workers=c["workers"],
            relevance_score=c["score"], applicable_boq_items=[row.boq_item_id], applicable_fields=c["fields"],
            confidence=None, validation_status=status, commercial_source=c["commercial"], ref_kind=e.ref_kind,
            ref_id=e.ref_id, item={**e.model_dump(mode="json"), "identity": detail, "rank": c["rank"]}))
    bundle.sort(key=lambda b: (STATUS_ORDER.get(b.validation_status, 9), b.item.get("rank") or 99,
                               -(b.relevance_score or 0.0)))
    cap = int((acfg.get("retrieval") or {}).get("max_evidence") or 48)
    keep = [b for b in bundle if b.validation_status != "wrong_item"][:cap]
    wrong = [b for b in bundle if b.validation_status == "wrong_item"][: max(0, cap // 6)]
    final = keep + wrong
    counts: dict[str, int] = {}
    for b in final:
        counts[b.validation_status] = counts.get(b.validation_status, 0) + 1
    metrics = {"raw_hits": raw, "unique": len(bundle), "kept": len(final), "dropped": len(bundle) - len(final),
               "by_status": counts,
               "by_worker": {w: sum(1 for b in final if w in b.workers) for w in {x for b in final for x in b.workers}},
               "commercial": sum(1 for b in final if b.commercial_source)}
    return [b.model_dump(mode="json") for b in final], metrics


def merge(old: list[dict], new: list[dict], cap: int) -> list[dict]:
    """Add a later round's bundle to the row's bundle (same evidence_id -> union of queries / workers / fields)."""
    out = {b["evidence_id"]: dict(b) for b in old or []}
    for b in new or []:
        cur = out.get(b["evidence_id"])
        if cur is None:
            out[b["evidence_id"]] = dict(b)
            continue
        for k in ("retrieval_query_ids", "workers", "applicable_fields"):
            cur[k] = list(dict.fromkeys([*(cur.get(k) or []), *(b.get(k) or [])]))
        cur["commercial_source"] = bool(cur.get("commercial_source") or b.get("commercial_source"))
    items = sorted(out.values(), key=lambda b: (STATUS_ORDER.get(b.get("validation_status"), 9),
                                                (b.get("item") or {}).get("rank") or 99,
                                                -(b.get("relevance_score") or 0.0)))
    keep = [b for b in items if b.get("validation_status") != "wrong_item"][:cap]
    return keep + [b for b in items if b.get("validation_status") == "wrong_item"][: max(0, cap // 6)]


def usable(bundle: list[dict], field: str, *, commercial: bool = False) -> list[dict]:
    """The bundle entries an answer for `field` may cite: they name the item (or are partial / parent scope) and
    apply to the field; commercial fields only take commercial-source entries."""
    out = [b for b in bundle if b.get("validation_status") in ("names_item", "partial", "parent_scope")
           and field in (b.get("applicable_fields") or [field])]
    if commercial:
        out = [b for b in out if b.get("commercial_source")]
    return out


def evidence_items(bundle: list[dict]) -> list:
    """BundleItem dicts -> EvidenceItem models (for the per-cell adjudication / answer path)."""
    from eidos.copilot.calc import as_evidence

    out = []
    for b in bundle:
        item = {k: v for k, v in (b.get("item") or {}).items() if k not in ("identity", "rank")}
        e = as_evidence(item)
        if e is not None:
            out.append(e)
    return out


__all__ = ["STATUS_ORDER", "build", "classify", "evidence_id", "evidence_items", "merge", "usable"]
