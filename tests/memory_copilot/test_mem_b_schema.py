"""HITL #1: approved schemas and alias decisions become template-scope notes (only with memory on)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.copilot.workbook import schema_agent as sa
from eidos.db.session import session_scope
from eidos.memory import service as m


def _notes(**kw) -> list[dict]:
    with session_scope() as s:
        return m.list_entries(s, **kw)["items"]


def _approve(wb, edit=None, actor="ana"):
    prop = sa.propose_schema(wb.id, use_llm=False)
    if edit:
        prop = edit(prop.model_copy(deep=True))
    return sa.approve_schema(wb.id, prop, actor, None)


def test_approved_schema_produces_template_notes(stored, memory_on):
    wb = stored("civil")
    row = _approve(wb)
    notes = _notes(scope_kind="template")
    assert notes and {n["scope_key"] for n in notes} == {row.header_signature}
    by_topic = {n["topic"]: n for n in notes}
    assert set(by_topic) >= {"sheet_general_civil", "sheet_gi"}  # one note per sheet
    gc = by_topic["sheet_general_civil"]
    assert gc["status"] == "active" and gc["source"]["kind"] == "hitl_schema" and gc["created_by"] == "ana"
    txt = gc["content"]
    assert "location matrix" in txt and "D (ADMIN BLDG)" in txt and "unit: C" in txt
    assert "total (formula, never filled): I" in txt and "Fill targets: D, E, F, G, H" in txt
    assert m.value_like(txt, m.DEFAULTS) is None and len(txt) <= m.DEFAULTS["max_entry_chars"]
    with session_scope() as s:
        files = m.render(s, [m.Scope("template", row.header_signature)])
    assert "sheet_general_civil" in files["/memories/template/AGENTS.md"]


def test_memory_off_or_switch_off_learns_nothing(stored, h):
    wb = stored("civil")
    _approve(wb)
    assert _notes() == []
    h.set_memory(enabled=True, copilot={"learn_from_schema": False, "learn_from_aliases": False})
    _approve(wb)
    assert _notes() == []


def test_hitl_notes_proposed_when_auto_activate_is_off(stored, memory_on):
    memory_on(auto_activate_from_hitl=False)
    _approve(stored("civil"))
    assert {n["status"] for n in _notes(scope_kind="template")} == {"proposed"}


def test_reapproval_supersedes_the_sheet_note(stored, memory_on):
    wb = stored("civil")
    _approve(wb)

    def drop_gate_house(p):
        for sh in p.sheets:
            for c in sh.columns:
                if c.column == "H" and sh.sheet_name == "General Civil":
                    c.target = False
        return p

    _approve(wb, drop_gate_house)
    gc = [n for n in _notes(scope_kind="template") if n["topic"] == "sheet_general_civil"]
    assert sorted(n["status"] for n in gc) == ["active", "disabled"]
    active = next(n for n in gc if n["status"] == "active")
    assert "Fill targets: D, E, F, G." in active["content"]


def test_edited_location_label_becomes_alias_note(stored, memory_on):
    wb = stored("civil")

    def rename(p):
        for sh in p.sheets:
            for c in sh.columns:
                if sh.sheet_name == "General Civil" and c.column == "D":
                    c.dimension_label = "ADMINISTRATION BUILDING"
        return p

    prop = sa.propose_schema(wb.id, use_llm=False)  # the AI / deterministic baseline
    sa.save_proposal(wb.id, rename(prop.model_copy(deep=True)), actor="ana")  # HITL #1 edit
    sa.approve_schema(wb.id, None, "ana", None)
    al = _notes(scope_kind="template", q="ADMINISTRATION")
    alias = [n for n in al if n["topic"] == "aliases"]
    assert len(alias) == 1 and alias[0]["source"]["kind"] == "hitl_alias"
    assert "'ADMIN BLDG'" in alias[0]["content"] and "'ADMINISTRATION BUILDING'" in alias[0]["content"]


def test_alias_endpoint_confirm_and_edit(stored, memory_on):
    from eidos.copilot import api_workbook

    wb = stored("civil")
    _approve(wb)
    app = FastAPI()
    app.include_router(api_workbook.router, prefix="/api/copilot")
    c = TestClient(app)
    r = c.post(f"/api/copilot/workbooks/{wb.id}/aliases",
               json={"label": "TFA1", "aliases": ["Tank Farm Area 1", "TFA-1"], "actor": "ana"})
    assert r.status_code == 200 and len(r.json()["memory_ids"]) == 1
    r = c.post(f"/api/copilot/workbooks/{wb.id}/aliases",
               json={"label": "PUMP HOUSE-2", "action": "edit", "header": "Pump House", "sheet": "GI", "column": "E"})
    assert r.status_code == 200 and len(r.json()["memory_ids"]) == 1
    assert c.post(f"/api/copilot/workbooks/{wb.id}/aliases", json={"label": "X"}).status_code == 422
    texts = [n["content"] for n in _notes(scope_kind="template") if n["topic"] == "aliases"]
    assert any("'Tank Farm Area 1', 'TFA-1'" in t for t in texts)
    assert any("'Pump House'" in t and "'PUMP HOUSE-2'" in t for t in texts)
    from sqlalchemy import select

    from eidos.db.models import HitlApproval

    with session_scope() as s:
        acts = s.scalars(select(HitlApproval.action).where(HitlApproval.workbook_id == wb.id,
                                                           HitlApproval.target_kind == "alias")).all()
    assert sorted(acts) == ["change", "confirm"]


def test_memory_failure_never_fails_the_approval(stored, memory_on, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("memory store down")

    monkeypatch.setattr(m, "remember", boom)
    wb = stored("civil")
    row = _approve(wb)
    assert row.status == "approved"
    with session_scope() as s:
        from eidos.db.models import Workbook

        assert s.get(Workbook, wb.id).status == "approved"
    assert _notes() == []


def test_hook_inside_callers_session_uses_a_savepoint(stored, memory_on):
    wb = stored("civil")
    prop = sa.propose_schema(wb.id, use_llm=False)
    with session_scope() as s:
        row = sa.approve_schema(wb.id, prop, "ana", None, s=s)
        sig = row.header_signature
    assert {n["scope_key"] for n in _notes(scope_kind="template")} == {sig}
