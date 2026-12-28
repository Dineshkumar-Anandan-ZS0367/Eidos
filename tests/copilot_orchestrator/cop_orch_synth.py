"""Synthetic helpers for tests/copilot_orchestrator: scripted chat client, requirements, evidence, Q fakes, budget."""

from __future__ import annotations

import json
import threading
import uuid


# ---------------------------------------------------------------------------------------------- fake chat
class FakeChat:
    """Scripted chat client routed by schema name: replies[schema_name] is a dict, a list (consumed in order) or a
    callable (messages) -> dict. Records every call."""

    model_name = "fake-orch-llm"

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

    def user(self, i: int = -1) -> str:
        return self.calls[i]["messages"][1]["content"]


class FakeBudget:
    """Budget.for_run-compatible: limits per kind (None = unlimited)."""

    def __init__(self, **limits):
        self.limits = dict(limits)
        self.used: dict[str, int] = {}
        self._lock = threading.Lock()

    def charge(self, kind: str, n: int = 1) -> bool:
        with self._lock:
            lim = self.limits.get(kind)
            used = self.used.get(kind, 0)
            if lim is not None and used + n > lim:
                return False
            self.used[kind] = used + n
            return True

    def remaining(self, kind: str) -> int | None:
        lim = self.limits.get(kind)
        return None if lim is None else max(0, lim - self.used.get(kind, 0))


# ---------------------------------------------------------------------------------------------- requirements
def req_model(description: str, unit: str = "Nos", *, kind: str = "none", label: str | None = None,
              attributes: dict | None = None, remarks: str | None = None, parent_context=None, row: int = 10,
              column: str = "D", **kw):
    """An in-memory requirement (planner / orchestrator unit tests; nothing persisted)."""
    from eidos.copilot.contracts import EngineeringRequirementModel

    return EngineeringRequirementModel(
        id=str(uuid.uuid4()), workbook_id=str(uuid.uuid4()), sheet_name="S", source_row=row,
        source_cells={"description": f"B{row}", "target": f"{column}{row}"}, discipline=kw.get("discipline"),
        item_code=kw.get("item_code"), description_raw=description, description_normalized=description,
        unit_raw=unit, unit_normalized=kw.get("unit_normalized") or unit,
        dimension={"kind": kind, "label": label, "column": column}, parent_context=list(parent_context or []),
        attributes=dict(attributes or {}), remarks=remarks, existing=None,
        target={"field": "quantity", "cell": f"{column}{row}", "writable": True})


def make_workbook(rows: list[dict], sheet: str = "Sheet1") -> list:
    """Workbook + requirement rows in the test DB (graph runs persist answers). rows: {row, description, unit,
    kind?, label?, attributes?, column?} -> requirement models in the given order."""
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
                dimension={"kind": r.get("kind") or ("location" if r.get("label") else "none"),
                           "label": r.get("label"), "column": col},
                parent_context=r.get("parent_context") or [], attributes=r.get("attributes") or {},
                remarks=r.get("remarks"), existing=None,
                target={"field": "quantity", "cell": f"{col}{r['row']}", "writable": True}, status="pending"))
    with session_scope() as s:
        return [answers.requirement_model(s.get(EngineeringRequirement, i)) for i in ids]


# ---------------------------------------------------------------------------------------------- evidence
def evidence(text: str, page: int = 1, doc: str | None = None, **kw):
    from eidos.copilot.contracts import EvidenceItem

    base = {"ref_kind": "object", "ref_id": str(uuid.uuid4()), "document_version_id": str(uuid.uuid4()),
            "page_id": str(uuid.uuid4()), "page_number": page, "source_text": text, "source_type": "text",
            "retrieval_method": "lexical", "score": 0.9, "doc_number": doc or f"DOC-{page:03d}"}
    base.update(kw)
    return EvidenceItem(**base)
