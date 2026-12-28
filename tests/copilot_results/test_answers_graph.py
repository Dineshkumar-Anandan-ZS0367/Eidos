"""Answers (persist + supersede, evidence rows, answer cache reuse / invalidation, HITL #2) and the LangGraph
per-requirement flow (success, cache hit, investigate branch, failure path, skips) with fake Q functions."""

from __future__ import annotations

import uuid

import cop_r_fakes
import pytest
from sqlalchemy import func, select

from eidos.copilot import answers, graph
from eidos.db.models import AnswerEvidence, AuditLog, EngineeringAnswer, EngineeringRequirement, HitlApproval
from eidos.db.session import session_scope

VIDS = ["11111111-1111-4111-8111-111111111111"]


def _current(req_id: str) -> EngineeringAnswer:
    with session_scope() as s:
        row = s.scalar(select(EngineeringAnswer).where(EngineeringAnswer.requirement_id == uuid.UUID(req_id),
                                                       EngineeringAnswer.superseded.is_(False)))
        s.expunge(row)
        return row


# ---------------------------------------------------------------------------------------------- graph
def test_run_requirement_persists_supported_answer(workbook, h):
    wid = workbook()
    rid = h.make_req(wid, "General Civil", 5, "D5", "PCC 1:4:8", "Cum", "ADMIN BLDG")
    ans = graph.run_requirement(rid, VIDS)
    assert ans.status == "supported" and ans.value == {"value": 5, "unit": "Cum"}
    row = _current(rid)
    assert row.status == "supported" and row.plan_key and row.retrieval_key and row.answer_key
    assert row.validation["computed_status"] == "supported"
    with session_scope() as s:
        evs = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == row.id)))
        assert len(evs) == 1 and evs[0].doc_number == "020-T-1001" and evs[0].page_id is not None
        assert s.get(EngineeringRequirement, uuid.UUID(rid)).status == "answered"
    assert [c["fn"] for c in cop_r_fakes.calls()] == ["plan", "retrieve", "adjudicate"]


def answers_wb_versions(wid: str) -> list[str]:
    from eidos.db.models import Workbook

    with session_scope() as s:
        return list(s.get(Workbook, uuid.UUID(wid)).evidence_version_ids)


def test_answer_cache_reuse_and_invalidation(workbook, h, monkeypatch):
    wid = workbook()
    rid = h.make_req(wid, "General Civil", 6, "D6", "RCC M25", "Cum", "ADMIN BLDG")
    first = graph.run_requirement_state(rid, VIDS)
    assert not first["cached"]
    second = graph.run_requirement_state(rid, VIDS)
    assert second["cached"] and second["answer"].value == first["answer"].value
    assert second["answer"].validation["cache"]["hit"] is True
    assert len(cop_r_fakes.calls("adjudicate")) == 1  # the cached run skipped adjudication
    with session_scope() as s:  # history kept: two rows, one current
        rows = list(s.scalars(select(EngineeringAnswer).where(EngineeringAnswer.requirement_id == uuid.UUID(rid))))
        assert len(rows) == 2 and sum(1 for r in rows if not r.superseded) == 1
    # an approval never carries over through the cache
    answers.approve(str(_current(rid).id), actor="eng")
    third = graph.run_requirement_state(rid, VIDS)
    assert third["cached"] and third["answer"].status == "supported"
    # force bypasses the cache
    forced = graph.run_requirement_state(rid, [], options={"force": True})
    assert not forced["cached"]

    req = answers.load_requirement(rid)
    plan = cop_r_fakes.plan(req)
    vids = VIDS
    out = cop_r_fakes.retrieve(req, plan, version_ids=vids)
    ev, rkey = out.items, out.key
    assert answers.cached_answer(req, plan.plan_key, rkey, ev) is not None
    changed_ev = [ev[0].model_copy(update={"source_text": "RCC M25 - 99 Cum"})]
    assert answers.cached_answer(req, plan.plan_key, rkey, changed_ev) is None  # evidence changed
    assert answers.cached_answer(req, "other-plan", rkey, ev) is None
    assert answers.cached_answer(req, plan.plan_key, "other-retrieval", ev) is None
    assert answers.cached_answer(req, plan.plan_key, rkey) is None  # Q's retrieval cache does not know rkey
    monkeypatch.setattr(answers, "_retrieved_evidence", lambda k: [e.model_dump(mode="json") for e in ev]
                        if k == rkey else None)
    assert answers.cached_answer(req, plan.plan_key, rkey) is not None  # contract form: evidence from Q's cache
    assert answers.cached_answer(req.model_copy(update={"unit_raw": "Sqm"}), plan.plan_key, rkey, ev) is None
    # same description, different location: not the same requirement content
    assert answers.cached_answer(req.model_copy(update={"dimension": {"kind": "location", "label": "GATE HOUSE"}}),
                                 plan.plan_key, rkey, ev) is None


def test_answer_cache_invalidated_by_policy_change(workbook, h):
    from eidos.copilot import calc
    from eidos.db.models import ConfigRuleSet

    wid = workbook()
    rid = h.make_req(wid, "General Civil", 6, "D6", "RCC M25", "Cum", "ADMIN BLDG")
    graph.run_requirement(rid, VIDS)
    assert graph.run_requirement_state(rid, VIDS)["cached"]
    with session_scope() as s:
        rs = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == "copilot_calc_policy")
                      .order_by(ConfigRuleSet.version.desc()).limit(1))
        old = rs.rules
        rs.rules = [*old, {"id": "tweak", "then": {"round_digits": 4}}]
    calc.clear_policy_cache()
    try:
        assert not graph.run_requirement_state(rid, VIDS)["cached"]
    finally:
        with session_scope() as s:
            rs = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == "copilot_calc_policy")
                          .order_by(ConfigRuleSet.version.desc()).limit(1))
            rs.rules = old
        calc.clear_policy_cache()


def test_investigate_branch(workbook, h):
    wid = workbook()
    rid = h.make_req(wid, "General Civil", 8, "E8", "PVC Door VLM", "Nos", "WARE HOUSE")
    st = graph.run_requirement_state(rid, VIDS)
    assert st["investigated"] and st["answer"].value == {"value": 7, "unit": "Nos"}
    assert st["answer"].status == "supported" and st["answer"].evidence[0].retrieval_method == "vlm"
    rid2 = h.make_req(wid, "General Civil", 8, "F8", "PVC Door VLM", "Nos", "GATE HOUSE")
    st2 = graph.run_requirement_state(rid2, [], options={"investigate": False})
    assert not st2["investigated"] and st2["answer"].status == "not_found" and st2["answer"].value is None
    rid3 = h.make_req(wid, "General Civil", 9, "D9", "Earth work MISSING", "Cum", "ADMIN BLDG")
    st3 = graph.run_requirement_state(rid3, [])
    assert st3["investigated"] and st3["answer"].status == "not_found" and _current(rid3).value is None


def test_failure_path_never_raises(workbook, h):
    wid = workbook()
    rid = h.make_req(wid, "General Civil", 5, "E5", "PCC BOOM", "Cum", "WARE HOUSE")
    st = graph.run_requirement_state(rid, VIDS)
    ans = st["answer"]
    assert st["error"]["node"] == "retrieve"
    assert ans.status == "needs_review" and ans.value is None and "retrieval backend down" in ans.reasoning
    row = _current(rid)
    assert row.status == "needs_review" and row.validation["error"]["node"] == "retrieve" and row.answer_key is None
    with session_scope() as s:
        assert s.get(EngineeringRequirement, uuid.UUID(rid)).status == "failed"
    assert graph.run_requirement(str(uuid.uuid4()), []) is None  # unknown requirement: no exception


def test_skips_existing_and_not_writable(workbook, h):
    wid = workbook()
    a = h.make_req(wid, "General Civil", 7, "E7", "Reinforcement steel", "MT", "WARE HOUSE",
                   status="skipped_existing", existing={"formula": "=94+75+102+82+77", "kind": "formula"})
    b = h.make_req(wid, "General Civil", 5, "G5", "PCC total", "Cum", None, writable=False)
    assert graph.run_requirement(a, []) is None
    assert graph.run_requirement_state(b, [])["skipped"] == "not_writable"
    assert cop_r_fakes.calls() == []


def test_conflict_from_two_sources(workbook, h):
    wid = workbook()
    rid = h.make_req(wid, "General Civil", 8, "E8", "PVC Door CONFLICT", "Nos", "WARE HOUSE")
    ans = graph.run_requirement(rid, VIDS)
    assert ans.status == "conflict" and ans.value is None
    with session_scope() as s:
        n = s.scalar(select(func.count()).select_from(AnswerEvidence)
                     .where(AnswerEvidence.answer_id == _current(rid).id))
    assert n == 2  # both sources kept


# ---------------------------------------------------------------------------------------------- HITL #2
def test_hitl_approve_correct_reject_with_audit(workbook, h):
    wid = workbook()
    r1 = h.make_req(wid, "General Civil", 5, "D5", "PCC 1:4:8", "Cum", "ADMIN BLDG")
    r2 = h.make_req(wid, "General Civil", 6, "D6", "RCC M25", "Cum", "ADMIN BLDG")
    r3 = h.make_req(wid, "General Civil", 9, "D9", "Earth work MISSING", "Cum", "ADMIN BLDG")
    for r in (r1, r2, r3):
        graph.run_requirement(r, [], options={"investigate": False})
    a1, a2, a3 = (str(_current(r).id) for r in (r1, r2, r3))

    out = answers.approve(a1, actor="alice", note="checked")
    assert out["status"] == "approved" and out["reviewed_by"] == "alice" and out["effective_value"]["value"] == 5
    with pytest.raises(answers.AnswerConflict):
        answers.approve(a3)  # nothing to approve on a not_found answer
    out3 = answers.correct(a3, {"value": "42", "unit": "Cum"}, actor="bob", note="from BBS sheet 4")
    assert out3["status"] == "approved" and out3["corrected_value"] == {"value": 42, "unit": "Cum"}
    assert out3["value"] is None  # the computed answer is kept as it was
    with pytest.raises(answers.AnswerInvalid):
        answers.correct(a2, {"value": ""})
    with pytest.raises(answers.AnswerInvalid):
        answers.correct(a2, {"value": -3})
    out2 = answers.reject(a2, actor="carol", note="wrong building")
    assert out2["status"] == "rejected"

    detail = answers.get_answer(a3)
    assert [x["action"] for x in detail["approvals"]] == ["correct"]
    assert detail["requirement"]["target"]["cell"] == "D9"
    with session_scope() as s:
        acts = sorted(x.action for x in s.scalars(select(HitlApproval).where(HitlApproval.workbook_id ==
                                                                             uuid.UUID(wid))))
        assert acts == ["approve", "correct", "reject"]
        audits = {x.action for x in s.scalars(select(AuditLog).where(AuditLog.action.like("copilot.answer_%")))}
        assert {"copilot.answer_approve", "copilot.answer_correct", "copilot.answer_reject"} <= audits

    graph.run_requirement(r1, [], options={"force": True})  # a new answer supersedes the reviewed one
    with pytest.raises(answers.AnswerConflict):
        answers.approve(a1)


def test_bulk_approve_by_status(workbook, h):
    wid = workbook()
    good = [h.make_req(wid, "General Civil", r, f"D{r}", f"Item {r}", "Cum", "ADMIN BLDG") for r in (5, 6)]
    other = h.make_req(wid, "GI", 5, "C5", "Stone column 5", "Nos", "TFA1")
    conflict = h.make_req(wid, "General Civil", 8, "E8", "PVC Door CONFLICT", "Nos", "WARE HOUSE")
    for r in (*good, other, conflict):
        graph.run_requirement(r, [])
    with pytest.raises(answers.AnswerInvalid):
        answers.bulk_approve(wid, statuses=["conflict"])
    res = answers.bulk_approve(wid, statuses=["supported"], sheet="General Civil", actor="lead")
    assert res["approved"] == 2
    rows = {a["requirement_id"]: a for a in answers.list_answers(wid)}
    assert all(rows[r]["status"] == "approved" for r in good)
    assert rows[other]["status"] == "supported" and rows[conflict]["status"] == "conflict"
    assert {a["status"] for a in answers.list_answers(wid, status="approved")} == {"approved"}
    counts = answers.status_counts(wid)
    assert counts["by_sheet"]["General Civil"]["approved"] == 2 and counts["total"] == 4


def test_q_shapes_aggregated_components_rejected_and_inferred(workbook, h):
    wid = workbook()
    agg = h.make_req(wid, "General Civil", 5, "D5", "Radar AGG", "Nos", "ADMIN BLDG")
    a = graph.run_requirement(agg, VIDS)
    assert a.basis == "aggregated" and a.value == {"value": 7, "unit": "Nos"}
    assert a.calculation["duplicates_dropped"] == 1 and len(a.calculation["inputs"]) == 2
    assert a.status == "calculated"
    rej = h.make_req(wid, "General Civil", 6, "D6", "Gasket REJ", "Nos", "ADMIN BLDG")
    r = graph.run_requirement(rej, VIDS)
    assert r.status == "supported" and r.value == {"value": 6, "unit": "Nos"}  # unit_assumed used
    assert [e.role for e in r.evidence] == ["support", "rejected"]
    with session_scope() as s:
        roles = sorted(x.role for x in s.scalars(select(AnswerEvidence)
                                                 .where(AnswerEvidence.answer_id == _current(rej).id)))
    assert roles == ["rejected", "support"]  # rejected evidence is never discarded
    assert answers.get_answer(str(_current(rej).id))["evidence"][1]["extracted"]["rejection_reasons"] == [
        "location_mismatch"]
    inf = h.make_req(wid, "General Civil", 8, "E8", "Door INFER", "Nos", "WARE HOUSE")
    i = graph.run_requirement(inf, VIDS)
    assert i.value == {"value": 8, "unit": "Nos"} and i.status == "needs_review"
    assert any(x["check"] == "inferred" for x in i.validation["issues"])
