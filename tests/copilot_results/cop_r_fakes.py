"""Fake Q functions (plan / retrieve / adjudicate / investigate) for package R tests. No model calls.

Signatures and return shapes follow Q's real API: retrieve -> RetrievalOutcome-like (items, key, cached),
adjudicate -> Adjudication-like (result, accepted, rejected), investigate(..., evidence=...).

Behaviour by keyword in the requirement description:
  MISSING  -> no evidence, insufficient adjudication (investigation finds nothing)
  VLM      -> insufficient adjudication; investigate() finds 7 (vlm evidence)
  BOOM     -> retrieve raises
  CONFLICT -> two sources with different values (Q reports a value_mismatch conflict)
  AGG      -> one aggregated candidate with components (3 + 4, the 3 cited twice)
  INFER    -> candidate status "inferred" (vision read)
  REJ      -> plus one rejected evidence item (role rejected, rejection_reasons)
  default  -> one source stating value = source_row in the requirement's unit, at the requirement's location

Every call is appended to EIDOS_COP_R_CALLS (jsonl; also from worker processes). EIDOS_COP_R_SLOW_S slows retrieve.
Imported by a run worker through EIDOS_COPILOT_HOOKS=cop_r_fakes, it installs itself into graph.OVERRIDES.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from types import SimpleNamespace

from eidos.copilot.contracts import AdjudicationResult, EvidenceItem, QueryPlan

_LOCK = threading.Lock()
NS = uuid.UUID("6f1d3c2a-0000-4000-8000-00000000c0b5")


def reset() -> None:
    pass


def _log(fn: str, req) -> None:
    path = os.environ.get("EIDOS_COP_R_CALLS")
    if not path:
        return
    with _LOCK, open(path, "a") as f:
        f.write(json.dumps({"fn": fn, "req": str(req.id), "pid": os.getpid()}) + "\n")


def calls(fn: str | None = None) -> list[dict]:
    path = os.environ.get("EIDOS_COP_R_CALLS")
    if not path or not os.path.exists(path):
        return []
    with open(path) as f:
        out = [json.loads(x) for x in f.read().splitlines() if x.strip()]
    return [c for c in out if fn is None or c["fn"] == fn]


def evidence(req, value, *, unit=None, method="lexical", location=None, doc="020-T-1001", key="a",
             revision=None) -> EvidenceItem:
    page = uuid.uuid5(NS, f"page|{req.id}|{key}")
    return EvidenceItem(ref_kind="object", ref_id=str(uuid.uuid5(NS, f"obj|{req.id}|{key}")),
                        document_version_id=str(uuid.uuid5(NS, f"doc|{doc}")), doc_number=doc, revision=revision,
                        page_id=str(page), page_number=3, region_id=str(uuid.uuid5(NS, f"reg|{req.id}|{key}")),
                        bbox={"x0": 0.1, "y0": 0.2, "x1": 0.4, "y1": 0.3}, source_type="table",
                        source_text=f"{req.description_raw} - {value} {unit or req.unit_raw or ''}",
                        retrieval_method=method, score=0.8,
                        extracted={"value": value, "unit": unit or req.unit_raw,
                                   "location": location if location is not None else (req.dimension or {}).get("label")})


make_evidence = evidence  # investigate() has an `evidence` keyword (Q's signature)


def plan(req, *, client=None) -> QueryPlan:
    _log("plan", req)
    key = hashlib.sha256(f"{req.description_raw}|{req.unit_raw}|{req.dimension}".encode()).hexdigest()[:32]
    return QueryPlan(requirement_id=req.id, plan_key=key, intent="quantity",
                     normalized_description=(req.description_raw or "").lower(), sub_questions=["how many?"],
                     expected_fields=["value", "unit"], strategy=["lexical", "vlm"],
                     location_constraints={"label": (req.dimension or {}).get("label"), "aliases": []},
                     versions={"model": "fake"})


def retrieve(req, plan, *, version_ids, service=None, use_cache: bool = True):
    _log("retrieve", req)
    items = _items(req)
    key = hashlib.sha256(f"{plan.plan_key}|{sorted(map(str, version_ids or []))}".encode()).hexdigest()
    return SimpleNamespace(items=items, key=key, cached=False, trace={}, corpus={})


def _items(req) -> list[EvidenceItem]:
    slow = float(os.environ.get("EIDOS_COP_R_SLOW_S") or 0)
    if slow:
        time.sleep(slow)
    d = req.description_raw or ""
    if "BOOM" in d:
        raise RuntimeError("retrieval backend down")
    if "MISSING" in d or "VLM" in d:
        return []
    if "CONFLICT" in d:
        return [evidence(req, 10, key="a", doc="DOC-A"), evidence(req, 14, key="b", doc="DOC-B")]
    if "AGG" in d:
        return [evidence(req, 3, key="a", doc="DOC-A"), evidence(req, 4, key="b", doc="DOC-B")]
    out = [evidence(req, req.source_row)]
    if "REJ" in d:
        out.append(evidence(req, 99, key="rej", doc="DOC-OTHER", location="ELSEWHERE"))
    return out


def adjudicate(req, plan, evidence_items, *, client=None):
    _log("adjudicate", req)
    d = req.description_raw or ""
    rejected = [e.model_copy(update={"role": "rejected", "extracted": {**e.extracted, "rejection_reasons":
                                                                        ["location_mismatch"]}})
                for e in evidence_items if e.extracted.get("location") == "ELSEWHERE"]
    accepted = [e for e in evidence_items if e.extracted.get("location") != "ELSEWHERE"]
    if not accepted:
        res = AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True, missing_fields=["value"])
        return SimpleNamespace(result=res, accepted=[], rejected=rejected)
    dump = [e.model_dump(mode="json") for e in accepted]
    if "AGG" in d:
        cands = [{"value": 7, "unit": req.unit_raw, "evidence": dump, "basis": "aggregated", "notes": "",
                  "handles": ["E1", "E2"],
                  "components": [{"value": 3, "unit": req.unit_raw, "handle": "E1", "evidence_index": 0},
                                 {"value": 4, "unit": req.unit_raw, "handle": "E2", "evidence_index": 1},
                                 {"value": 3, "unit": req.unit_raw, "handle": "E1", "evidence_index": 0}]}]
        return SimpleNamespace(result=AdjudicationResult(requirement_id=req.id, candidates=cands),
                               accepted=accepted, rejected=rejected)
    cands = [{"value": e.extracted.get("value"), "unit": None, "unit_assumed": e.extracted.get("unit"),
              "evidence": [x], "basis": "direct_extraction", "notes": "", "handles": [f"E{i + 1}"]}
             for i, (e, x) in enumerate(zip(accepted, dump, strict=True))]
    if "INFER" in d:
        cands[0]["status"] = "inferred"
    conflicts = []
    if len({c["value"] for c in cands}) > 1:
        conflicts = [{"kind": "value_mismatch", "values": [{"value": c["value"]} for c in cands],
                      "handles": [h for c in cands for h in c["handles"]], "evidence": dump}]
    res = AdjudicationResult(requirement_id=req.id, candidates=cands, conflicts=conflicts)
    return SimpleNamespace(result=res, accepted=accepted, rejected=rejected)


def investigate(req, plan, adjudication, *, vision_client=None, evidence=None, image_loader=None):
    _log("investigate", req)
    assert evidence is not None  # the graph passes the retrieved evidence
    if "VLM" in (req.description_raw or ""):
        e = make_evidence(req, 7, method="vlm", key="vlm")
        return AdjudicationResult(requirement_id=req.id, candidates=[{"value": 7, "unit": req.unit_raw,
                                                                      "evidence": [e], "basis": "direct_extraction"}])
    return adjudication


FAKES = {"plan": plan, "retrieve": retrieve, "adjudicate": adjudicate, "investigate": investigate}

if "cop_r_fakes" in (os.environ.get("EIDOS_COPILOT_HOOKS") or ""):
    from eidos.copilot import graph as _graph

    _graph.OVERRIDES.update(FAKES)
