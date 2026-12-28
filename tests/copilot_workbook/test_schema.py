"""Schema proposal: deterministic, fake-LLM path, repair round, fallback, template reuse, edit, approval."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from eidos.copilot.contracts import WorkbookSchemaProposal
from eidos.copilot.workbook import schema_agent as sa
from eidos.copilot.workbook.profiler import profile_workbook
from eidos.db.models import AuditLog, HitlApproval, SheetProfile, Workbook, WorkbookProfile
from eidos.db.session import session_scope


def _profile_body(wb_id) -> dict:
    return profile_workbook(wb_id).body


def test_deterministic_proposal_is_valid_and_complete(stored):
    wb = stored("tank")
    body = _profile_body(wb.id)
    prop = sa.deterministic_proposal(body)
    assert sa.validate_proposal(prop, body) == []
    by = {s.sheet_name: s for s in prop.sheets}
    assert by["Sheet1"].table_type == "comparison"
    assert by["Sheet1"].hierarchy["unit_from_header"] == "kg"
    assert any("K9 #REF!" in n for n in by["Sheet1"].notes)
    assert by["COT tank weight"].table_type == "weight_breakup"
    targets = [c.column for c in by["Sheet1"].columns if c.target]
    assert targets == ["C", "E"]


def test_validation_catches_bad_proposals(stored):
    wb = stored("electrical")
    body = _profile_body(wb.id)
    prop = sa.deterministic_proposal(body)
    bad = prop.model_copy(deep=True)
    bad.sheets[0].columns.append(bad.sheets[0].columns[0].model_copy(update={"column": "ZZ"}))
    bad.sheets[0].columns[2] = bad.sheets[0].columns[2].model_copy(update={"role": "rate", "target": True})
    bad.sheets.append(bad.sheets[0].model_copy(update={"sheet_name": "Nope"}))
    errs = sa.validate_proposal(bad, body)
    assert any("ZZ" in e for e in errs) and any("cannot be a target" in e for e in errs)
    assert any("unknown sheet" in e for e in errs)


def _llm_answer(body: dict, *, tweak: bool = True) -> dict:
    d = sa.deterministic_proposal(body).model_dump(mode="json")
    d["summary"] = "model summary"
    d["model"] = None
    if tweak:
        d["sheets"][0]["notes"] = ["model note"]
    return d


def test_fake_llm_proposal_path(stored, fake_chat):
    wb = stored("instrumentation")
    body = _profile_body(wb.id)
    ans = _llm_answer(body)
    ans["sheets"][0]["confidence"] = 0.93
    client = fake_chat([ans])
    prop = sa.propose_schema(wb.id, client=client, use_llm=True)
    assert prop.summary == "model summary" and prop.sheets[0].notes == ["model note"]
    assert prop.model == "fake-llm" and prop.prompt_version == 2  # v2: rows may be computed from attributes
    assert len(client.calls) == 1
    user = client.calls[0][1]["content"]
    assert "Quantity - COT Area" in user and "rows_by_type" not in user  # compact profile only
    latest = sa.latest_proposal(wb.id)
    assert latest["meta"]["source"] == "llm" and latest["meta"]["repaired"] is False
    with session_scope() as s:
        assert s.get(Workbook, wb.id).status == "proposed"


def test_repair_round_then_success(stored, fake_chat):
    wb = stored("electrical")
    body = _profile_body(wb.id)
    bad = _llm_answer(body)
    bad["sheets"][0]["columns"][0]["column"] = "ZZZ9"
    good = _llm_answer(body)
    client = fake_chat([bad, good])
    prop = sa.propose_schema(wb.id, client=client, use_llm=True)
    assert prop.summary == "model summary"
    assert len(client.calls) == 2 and "ZZZ9" in client.calls[1][-1]["content"]
    meta = sa.latest_proposal(wb.id)["meta"]
    assert meta["repaired"] is True and meta["first_errors"]


@pytest.mark.parametrize("responses", [
    ["not json at all", {"sheets": "nope"}],
    [RuntimeError("endpoint down")],
])
def test_fallback_to_deterministic(stored, fake_chat, responses):
    wb = stored("piping")
    client = fake_chat(responses)
    prop = sa.propose_schema(wb.id, client=client, use_llm=True)
    assert prop.model == "deterministic" and "Fallback" in prop.summary
    meta = sa.latest_proposal(wb.id)["meta"]
    assert meta["source"] == "deterministic" and meta["fallback_reason"]


def test_model_omitting_a_sheet_is_completed(stored, fake_chat):
    wb = stored("tank")
    body = _profile_body(wb.id)
    ans = _llm_answer(body)
    ans["sheets"] = ans["sheets"][:1]
    prop = sa.propose_schema(wb.id, client=fake_chat([ans]), use_llm=True)
    assert [s.sheet_name for s in prop.sheets] == ["Sheet1", "COT tank weight"]
    assert any("not covered by the model" in a for a in prop.sheets[1].ambiguities)


def test_no_model_configured_uses_deterministic(stored):
    wb = stored("electrical")
    prop = sa.propose_schema(wb.id)  # real client blocked / not configured -> deterministic
    assert prop.model == "deterministic"


def test_approve_creates_approved_profile_sheet_profiles_and_hitl(stored):
    wb = stored("civil")
    prop = sa.propose_schema(wb.id, use_llm=False)
    edited = prop.model_copy(deep=True)
    gc = next(s for s in edited.sheets if s.sheet_name == "General Civil")
    gc.columns = [c.model_copy(update={"target": False}) if c.column == "H" else c for c in gc.columns]
    row = sa.approve_schema(wb.id, edited, "ana", "GATE HOUSE out of scope")
    with session_scope() as s:
        appr = s.get(WorkbookProfile, row.id)
        assert appr.kind == "approved" and appr.status == "approved" and appr.approved_at is not None
        assert appr.header_signature == _profile_body(wb.id)["header_signature"]
        sps = s.scalars(select(SheetProfile).where(SheetProfile.workbook_profile_id == row.id)).all()
        by = {x.sheet_name: x for x in sps}
        assert set(by) == {"SOR_Note", "General Civil", "GI"}
        assert by["General Civil"].scope["target_columns"] == ["D", "E", "F", "G"]
        assert by["SOR_Note"].scope["enabled"] is False
        h = s.scalars(select(HitlApproval).where(HitlApproval.workbook_id == wb.id)).all()
        assert [(x.stage, x.action, x.actor, x.note) for x in h] == [("schema", "approve", "ana",
                                                                     "GATE HOUSE out of scope")]
        assert s.scalar(select(AuditLog).where(AuditLog.action == "copilot.schema.approve",
                                               AuditLog.target_id == str(wb.id))) is not None
        assert s.get(Workbook, wb.id).status == "approved"
    # approving again supersedes the previous approved version
    row2 = sa.approve_schema(wb.id, None, "ana", None)
    with session_scope() as s:
        assert s.get(WorkbookProfile, row.id).status == "superseded"
        assert s.get(WorkbookProfile, row2.id).version == 2


def test_approve_rejects_invalid(stored):
    wb = stored("electrical")
    prop = sa.propose_schema(wb.id, use_llm=False)
    bad = prop.model_copy(deep=True)
    bad.sheets[0].unit_source = "ZZ"
    with pytest.raises(sa.SchemaError) as e:
        sa.approve_schema(wb.id, bad, "ana", None)
    assert any("unit_source" in x for x in e.value.errors)


def test_save_proposal_records_change(stored):
    wb = stored("electrical")
    prop = sa.propose_schema(wb.id, use_llm=False)
    prop.sheets[0].ambiguities.append("checked by engineer")
    sa.save_proposal(wb.id, prop, actor="ana", note="edit")
    latest = sa.latest_proposal(wb.id)
    assert latest["version"] == 2 and latest["meta"]["source"] == "edited"
    assert "checked by engineer" in latest["proposal"]["sheets"][0]["ambiguities"]
    with session_scope() as s:
        h = s.scalars(select(HitlApproval).where(HitlApproval.workbook_id == wb.id)).all()
        assert [x.action for x in h] == ["change"] and h[0].before is not None


def test_template_reuse_by_header_signature(stored, fake_chat):
    first = stored("piping", "tpl-1")
    prop = sa.propose_schema(first.id, use_llm=False)
    prop = prop.model_copy(deep=True)
    cot = next(s for s in prop.sheets if s.sheet_name == "COT")
    cot.notes.append("engineer-approved mapping")
    sa.approve_schema(first.id, prop, "ana", None)
    second = stored("piping", "tpl-2")
    assert second.id != first.id
    client = fake_chat([])  # must not be called
    reused = sa.propose_schema(second.id, client=client, use_llm=True)
    assert client.calls == []
    assert reused.model == "template"
    assert "engineer-approved mapping" in next(s for s in reused.sheets if s.sheet_name == "COT").notes
    meta = sa.latest_proposal(second.id)["meta"]
    assert meta["source"] == "template" and meta["template_workbook_id"] == str(first.id)
    WorkbookSchemaProposal.model_validate(sa.latest_proposal(second.id)["proposal"])
