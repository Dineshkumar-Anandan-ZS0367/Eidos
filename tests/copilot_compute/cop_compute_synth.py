"""Synthetic helpers for tests/copilot_compute: scripted chat client, evidence, workbook rows, Q fakes."""

from __future__ import annotations

import json
import uuid


# ---------------------------------------------------------------------------------------------- fake chat
class FakeChat:
    """Scripted chat client routed by schema name: replies[schema_name] is a dict, a list (consumed in order) or a
    callable (messages) -> dict. Records every call."""

    model_name = "fake-compute-llm"

    def __init__(self, **replies):
        self.replies = replies
        self.calls: list[dict] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        from eidos.providers.openai_compat import ChatResult

        self.calls.append({"schema_name": schema_name, "messages": messages})
        r = self.replies.get(schema_name)
        if isinstance(r, list):
            r = r.pop(0) if r else None
        if callable(r):
            r = r(messages)
        if r is None:
            raise RuntimeError(f"no scripted reply for {schema_name}")
        return ChatResult(json.dumps(r), r, {}, self.model_name, 0.01, 1)

    def count(self, schema_name: str) -> int:
        return sum(1 for c in self.calls if c["schema_name"] == schema_name)


# ---------------------------------------------------------------------------------------------- synthetic data
def evidence(text: str, page: int = 1, **kw):
    from eidos.copilot.contracts import EvidenceItem

    base = {"ref_kind": "object", "ref_id": str(uuid.uuid4()), "document_version_id": str(uuid.uuid4()),
            "page_id": str(uuid.uuid4()), "page_number": page, "source_text": text, "source_type": "text",
            "retrieval_method": "lexical", "score": 0.9, "doc_number": f"DOC-{page:03d}"}
    base.update(kw)
    return EvidenceItem(**base)


def make_workbook(rows: list[dict], sheet: str = "Sheet1") -> list:
    """Workbook + requirement rows in the test DB. rows: {row, description, unit, item_code?, attributes?,
    existing?, column?, label?} -> requirement models in the given order."""
    from eidos.copilot import answers
    from eidos.db.models import EngineeringRequirement, Workbook
    from eidos.db.session import session_scope

    wid = uuid.uuid4()
    with session_scope() as s:
        s.add(Workbook(id=wid, filename="synthetic.xlsx", sha256=uuid.uuid4().hex, storage_uri="mem://x",
                       sheets=[{"name": sheet}], status="normalized", evidence_version_ids=[str(uuid.uuid4())]))
        s.flush()
        ids = []
        for r in rows:
            col = r.get("column", "D")
            rid = uuid.uuid4()
            ids.append(rid)
            s.add(EngineeringRequirement(
                id=rid, workbook_id=wid, sheet_name=sheet, source_row=r["row"],
                source_cells={"description": f"B{r['row']}", "target": f"{col}{r['row']}"},
                discipline=None, item_code=r.get("item_code"), description_raw=r["description"],
                description_normalized=r["description"], unit_raw=r.get("unit"),
                unit_normalized=r.get("unit_normalized") or r.get("unit"),
                dimension={"kind": "location" if r.get("label") else "none", "label": r.get("label"), "column": col},
                parent_context=r.get("parent_context") or [], attributes=r.get("attributes") or {},
                remarks=None, existing=r.get("existing"),
                target={"field": "quantity", "cell": f"{col}{r['row']}", "writable": r.get("existing") is None},
                status="skipped_existing" if r.get("existing") else "pending"))
    with session_scope() as s:
        return [answers.requirement_model(s.get(EngineeringRequirement, i)) for i in ids]


def query_plan(req, intent: str = "quantity"):
    from eidos.copilot.contracts import QueryPlan

    return QueryPlan(requirement_id=req.id, plan_key=uuid.uuid4().hex, intent=intent,
                     normalized_description=req.description_raw, sub_questions=[req.description_raw],
                     expected_fields=["quantity"], strategy=["lexical", "text"],
                     unit_constraints={"expected_unit": req.unit_normalized or req.unit_raw})


def install_q(monkeypatch, *, intent: str = "quantity", evidence_items=(), adjudicate=None, census=None):
    """Q functions for graph runs: fixed plan intent, fixed evidence, census off, adjudication scripted (default:
    insufficient). Returns the list of adjudicated requirement ids."""
    from eidos.copilot import graph
    from eidos.copilot.contracts import AdjudicationResult

    adjudicated: list[str] = []

    def _plan(req, **k):
        return query_plan(req, intent)

    def _retrieve(req, plan, **k):
        return list(evidence_items)

    def _adjudicate(req, plan, evidence, **k):
        adjudicated.append(req.id)
        if adjudicate is not None:
            return adjudicate(req, plan, evidence)
        return AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True,
                                  missing_fields=["quantity"])

    monkeypatch.setitem(graph.OVERRIDES, "plan", _plan)
    monkeypatch.setitem(graph.OVERRIDES, "retrieve", _retrieve)
    monkeypatch.setitem(graph.OVERRIDES, "census", census or (lambda req, plan, vids, **k: None))
    monkeypatch.setitem(graph.OVERRIDES, "adjudicate", _adjudicate)
    return adjudicated


def plan_reply(expression: str, variables: list[dict], output_unit: str | None, **kw) -> dict:
    return {"needed": True, "expression": expression, "variables": variables, "output_unit": output_unit,
            "assumptions": kw.get("assumptions", []), "rationale": kw.get("rationale", "derived from dimensions")}
