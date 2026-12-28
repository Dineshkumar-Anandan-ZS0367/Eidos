"""api_query router (mounted the way package R mounts it) over a stored requirement row."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def stored_req(corpus):
    from sqlalchemy import text

    from eidos.db.models import EngineeringRequirement, Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        wb = Workbook(filename="copq_api.xlsx", sha256=uuid.uuid4().hex, storage_uri="file://none",
                      evidence_version_ids=[str(corpus["version_id"])])
        s.add(wb)
        s.flush()
        r = EngineeringRequirement(workbook_id=wb.id, sheet_name="Weights", source_row=7,
                                   source_cells={"description": "B7", "target": "E7"}, discipline="mechanical",
                                   item_code="3", description_raw="SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1002)",
                                   unit_raw="kg", dimension={"kind": "tank", "label": "Crude oil tank"},
                                   target={"field": "weight", "cell": "E7", "writable": True})
        s.add(r)
        s.flush()
        ids = {"workbook": wb.id, "req": r.id}
    yield ids
    with session_scope() as s:
        s.execute(text("DELETE FROM copilot_requirements WHERE id = :r"), {"r": ids["req"]})
        s.execute(text("DELETE FROM copilot_workbooks WHERE id = :w"), {"w": ids["workbook"]})


def test_api_plan_retrieve_adjudicate(stored_req, opts, monkeypatch):
    import eidos.rag.retrieval_service as rs
    from eidos.copilot.api_query import router

    real = rs.RetrievalService
    monkeypatch.setattr(rs, "RetrievalService", lambda vids, options=None: real(vids, options={"index": opts["index"]}))
    app = FastAPI()
    app.include_router(router, prefix="/api/copilot")
    c = TestClient(app)
    rid = str(stored_req["req"])
    p = c.post(f"/api/copilot/requirements/{rid}/plan", json={})
    assert p.status_code == 200, p.text
    plan = p.json()
    assert plan["requirement_id"] == rid and plan["identifiers"][:2] == ["020-T-1001", "020-T-1002"]
    assert plan["versions"]["planner"] == "deterministic_fallback"  # remote LLM blocked in tests
    r = c.post(f"/api/copilot/requirements/{rid}/retrieve", json={"use_cache": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["evidence"] and body["evidence"][0]["retrieval_method"].startswith("doc_number")
    row = c.get(f"/api/copilot/retrievals/{body['retrieval_key']}")
    assert row.status_code == 200 and row.json()["results"]
    a = c.post(f"/api/copilot/requirements/{rid}/adjudicate", json={"investigate": False})
    assert a.status_code == 200, a.text
    adj = a.json()
    assert adj["retrieval_cached"] is True and adj["llm"]["mode"] == "deterministic_fallback"
    vals = sorted(cnd["value"] for cnd in adj["adjudication"]["candidates"])
    assert 48250 in vals  # the row of 020-T-1001's weight table, read deterministically
    assert c.post(f"/api/copilot/requirements/{uuid.uuid4()}/plan", json={}).status_code == 404
    assert c.get("/api/copilot/plans/doesnotexist").status_code == 404
