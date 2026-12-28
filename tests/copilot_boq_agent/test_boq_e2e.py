"""End-to-end rows through the BOQ agent graph with fake retrieval / adjudication / models: the cable row (a sibling's
evidence is never transferred), commercial fields with and without an approved commercial source, the evaluator loops
(critic retry -> bounded rounds -> NEEDS_REVIEW; deterministic unit failure -> bounded recompute of the field and its
dependents only), absence proof on NOT_FOUND, and the failure path. Every row is persisted and read back."""

from __future__ import annotations

import pytest
from boq_synth import (
    COM_VERSION,
    HV,
    MV,
    PRICE,
    SCOPE,
    VERSION,
    FakeRetriever,
    accept_all,
    build_workbook,
    ev,
    fake_adjudicate,
    row_of,
    text_reply,
)
from sqlalchemy import select

from eidos.copilot import graph as cell_graph
from eidos.copilot.boq_agent import config as bcfg
from eidos.copilot.boq_agent import graph as row_graph
from eidos.copilot.boq_agent import runtime
from eidos.db.models import EngineeringAnswer
from eidos.db.session import session_scope


@pytest.fixture
def wb_rows(db):
    return build_workbook(f"e2e{id(object())}")


@pytest.fixture
def fakes(fake_chat):
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([HV, MV, SCOPE, PRICE])
    cell_graph.OVERRIDES["retrieve_visual"] = FakeRetriever([])
    cell_graph.OVERRIDES["adjudicate"] = fake_adjudicate
    chat = fake_chat(boq_text_fields=text_reply, boq_commercial_fields={"fields": [
        {"field": "unit_rate", "status": "FOUND", "value": "1,250.00", "evidence": ["E1"], "quote": "unit rate 1,250.00",
         "reason": "price schedule"},
        {"field": "contingency", "status": "NOT_FOUND", "value": None, "evidence": [], "reason": "not printed"}]})
    critic = fake_chat(boq_critic=accept_all)
    runtime.OVERRIDES["reasoning"] = chat
    runtime.OVERRIDES["critic"] = critic
    return chat, critic


def _answers(state) -> dict:
    ids = [i for f, i in (state.get("persisted") or {}).items() if not f.startswith("_") and i]
    with session_scope() as s:
        rows = s.scalars(select(EngineeringAnswer).where(EngineeringAnswer.id.in_(ids))).all()
        return {(a.validation or {}).get("boq_agent", {}).get("field"): {
            "status": a.status, "value": a.value, "agent": (a.validation or {}).get("boq_agent")} for a in rows}


OPTS = {"refine_queries": False, "investigate": False}


def test_cable_row_without_commercial_source(wb_rows, fakes):
    chat, critic = fakes
    _wb, rows = wb_rows
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION], options=OPTS, run_id=None)
    assert st.get("error") is None, st.get("error")
    cf = st["computed_fields"]
    assert cf["qty"]["status"] == "FOUND" and cf["qty"]["value"] == 1200       # not the sibling's 800
    assert cf["scope_of_supply"]["status"] == "FOUND" and "termination kits" in cf["scope_of_supply"]["value"]
    assert cf["remarks"]["status"] == "NOT_FOUND" and cf["remarks"]["absence_proof"]["valid"]
    for f in ("unit_rate", "unit_rate_words", "total_amount", "contingency"):
        assert cf[f]["status"] == "NOT_FOUND", f
        assert cf[f]["absence_proof"]["kind"] == "no_commercial_source"
    assert st["final_status"] == "partial"
    # the bundle kept the sibling's evidence as wrong_item and the qty answer does not cite it
    wrong = [b["evidence_id"] for b in st["evidence_bundle"] if b["validation_status"] == "wrong_item"]
    assert wrong and not set(wrong) & set(cf["qty"]["evidence_ids"])
    # 5-10 queries, every worker type ran or recorded why not
    assert 5 <= len(st["executed_queries"]) <= 14
    workers_ran = {r["worker"] for r in st["retrieval_results"]}
    assert {"exact", "semantic", "table", "parent", "commercial"} <= workers_ran
    assert next(r for r in st["retrieval_results"] if r["worker"] == "commercial")["skipped"]
    assert critic.count("boq_critic") == 1 and chat.count("boq_commercial_fields") == 0
    assert st["token_usage"]["critic_calls"] == 1 and st["token_usage"]["llm_calls"] == 1
    got = _answers(st)
    assert got["qty"]["status"] == "supported" and got["qty"]["value"]["value"] == 1200
    assert got["scope_of_supply"]["status"] == "supported"
    assert got["unit_rate"]["status"] == "not_found" and got["unit_rate"]["value"] is None
    assert got["remarks"]["agent"]["absence_proof"]["queries"] >= 1


def test_commercial_fields_from_an_approved_source(wb_rows, fakes, monkeypatch):
    chat, _critic = fakes
    _wb, rows = wb_rows
    monkeypatch.setattr(bcfg, "commercial_settings", lambda: ({"metadata_key": "commercial_source",
                                                               "version_ids": [COM_VERSION]}, None))
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION, COM_VERSION], options=OPTS)
    cf = st["computed_fields"]
    assert cf["unit_rate"]["status"] == "FOUND" and cf["unit_rate"]["normalized_value"] == 1250
    assert cf["unit_rate_words"]["status"] == "CALCULATED"
    assert cf["unit_rate_words"]["value"] == "Rupees One Thousand Two Hundred Fifty Only"
    assert cf["total_amount"]["status"] == "CALCULATED" and cf["total_amount"]["value"] == 1_500_000
    assert cf["contingency"]["status"] == "NOT_FOUND"
    assert cf["contingency"]["absence_proof"]["kind"] == "commercial_absent"
    assert all(c["ok"] for c in cf["unit_rate"]["checks"]), cf["unit_rate"]["checks"]
    assert all(c["ok"] for c in cf["total_amount"]["checks"]), cf["total_amount"]["checks"]
    assert chat.count("boq_commercial_fields") == 1
    # a price never comes from a technical document: the price text in the technical version is not offered
    user = next(c for c in chat.calls if c["schema_name"] == "boq_commercial_fields")["messages"][1]["content"]
    assert "PRICE-SCH-01" in user and "HV cable schedule" not in user


def test_critic_objection_loops_then_needs_review(wb_rows, fakes, fake_chat):
    _wb, rows = wb_rows
    runtime.OVERRIDES["critic"] = fake_chat(boq_critic=lambda m: {"verdicts": [
        {"field": "qty", "decision": "retry_retrieval", "supported": False, "right_item": True,
         "failure_type": "missing_evidence", "recommended_query": "HV cable route length 1C X 630", "reason": "?"}]})
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION], options={**OPTS, "fields": ["qty"]})
    acfg = bcfg.agent_settings()[0]
    assert st["retry_count"]["retrieval"] == acfg["budgets"]["max_retrieval_rounds"]
    assert st["computed_fields"]["qty"]["status"] == "NEEDS_REVIEW"
    assert "unresolved" in st["computed_fields"]["qty"]["reason"]
    fb_queries = [q for q in st["executed_queries"] if q.get("source") == "feedback"]
    assert fb_queries and all("1C X 630" in q["text"].upper() for q in fb_queries)
    assert {r["round"] for r in st["retrieval_results"]} >= {0, 1}
    assert st["final_status"] == "needs_review"


def test_unit_failure_recomputes_only_the_field_and_dependents(wb_rows, fakes, monkeypatch):
    _wb, rows = wb_rows
    bad = ev("HV cable schedule: 1C X 630 sq.mm 33 kV A2XFY XLPE cable, 12 nos drums", value=12, unit="nos")
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([bad, SCOPE])
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION],
                           options={**OPTS, "fields": ["qty", "scope_of_supply", "total_amount"]})
    cf = st["computed_fields"]
    max_re = bcfg.agent_settings()[0]["budgets"]["max_recompute_per_field"]
    assert cf["qty"]["status"] == "NEEDS_REVIEW" and "wrong_unit" in cf["qty"]["reason"]
    assert cf["qty"]["attempts"] == 1 + max_re
    assert cf["scope_of_supply"]["attempts"] == 1                  # never recomputed
    computed = st["answer_metrics"]["computed"]
    assert computed[0] == ["qty", "scope_of_supply", "total_amount"]
    assert all(c == ["qty", "total_amount"] for c in computed[1:]) and len(computed) == 1 + max_re
    assert st["retry_count"]["fields"]["qty"] == max_re


def test_weight_row_needs_kg_or_t(wb_rows, fakes):
    _wb, rows = wb_rows
    ismc = ev("Tray support schedule: ISMC 75 channel, 2450 kg", value=2450, unit="kg")
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([ismc])
    st = row_graph.run_row(rows[row_of("12.52")], [VERSION], options={**OPTS, "fields": ["qty"]})
    q = st["computed_fields"]["qty"]
    assert q["status"] == "FOUND" and q["value"] == 2450 and q["unit"] == "kg"
    assert any(c["check"] == "unit" and c["ok"] for c in q["checks"])


def test_no_evidence_is_not_found_with_proof(wb_rows, fakes):
    _wb, rows = wb_rows
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([])
    st = row_graph.run_row(rows[row_of("14")], [VERSION], options={**OPTS, "fields": ["qty", "remarks"]})
    for f in ("qty", "remarks"):
        r = st["computed_fields"][f]
        assert r["status"] == "NOT_FOUND" and r["value"] is None
        p = r["absence_proof"]
        assert p["valid"] and p["queries"] >= 1 and p["bundle"]["usable"] == 0
    assert st["computed_fields"]["qty"]["absence_proof"]["probe"]["state"] == "no_candidate"
    assert st["retry_count"]["retrieval"] == bcfg.agent_settings()[0]["budgets"]["max_retrieval_rounds"]
    assert st["final_status"] == "not_found"
    got = _answers(st)
    assert got["qty"]["status"] == "not_found" and got["qty"]["agent"]["absence_proof"]["valid"]


def test_conflict_without_sourced_values_is_not_found(wb_rows, fakes):
    """The adjudicator 'reports' a conflict with no values and no evidence (its own reasoning note): not a conflict
    between sources -> NOT_FOUND with the absence proof, not CONFLICTING."""
    from types import SimpleNamespace

    from eidos.copilot.contracts import AdjudicationResult

    _wb, rows = wb_rows

    def noted(req, plan, evidence_items, *, client=None):
        res = AdjudicationResult(requirement_id=req.id, candidates=[], conflicts=[
            {"kind": "reported", "values": [], "handles": [], "evidence": [],
             "description": "the item is listed, which may imply one per line"}])
        return SimpleNamespace(result=res, accepted=[], rejected=[])

    cell_graph.OVERRIDES["adjudicate"] = noted
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION], options={**OPTS, "fields": ["qty"]})
    r = st["computed_fields"]["qty"]
    assert r["status"] == "NOT_FOUND" and r["value"] is None and r["reason"].startswith("no sourced value")
    assert r["absence_proof"]["valid"]


def test_failure_path_persists_needs_review(wb_rows, fakes, monkeypatch):
    from eidos.copilot.boq_agent import evidence_bundle

    _wb, rows = wb_rows

    def boom(*a, **k):
        raise RuntimeError("bundle exploded")

    monkeypatch.setattr(evidence_bundle, "build", boom)
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION], options=OPTS)
    assert st["final_status"] == "failed" and st["error"]["node"] == "merge_evidence"
    assert all(r["status"] == "NEEDS_REVIEW" and "bundle exploded" in r["reason"]
               for r in st["computed_fields"].values())
    got = _answers(st)
    assert len(got) == 7 and all(a["status"] == "needs_review" for a in got.values())


class _Killed(BaseException):
    """A process kill (not an Exception: nodes do not catch it)."""


def test_killed_row_resumes_from_its_checkpoint(wb_rows, fakes, monkeypatch):
    from eidos.copilot.boq_agent import answer_agent

    _wb, rows = wb_rows
    fake = FakeRetriever([HV, MV, SCOPE])
    cell_graph.OVERRIDES["retrieve"] = fake
    real = answer_agent.compute
    state = {"n": 0}

    def compute(*a, **k):
        state["n"] += 1
        if state["n"] == 1:
            raise _Killed()
        return real(*a, **k)

    monkeypatch.setattr(answer_agent, "compute", compute)
    run_id = f"00000000-0000-0000-0000-{id(state) % 10**12:012d}"
    with pytest.raises(_Killed):
        row_graph.run_row(rows[row_of("3.1")], [VERSION], options=OPTS, run_id=run_id)
    retrieved = len(fake.calls)
    assert retrieved > 0
    saver, g = row_graph.checkpointer()
    thread = {"configurable": {"thread_id": f"{run_id}:{rows[row_of('3.1')].boq_item_id}"}}
    assert g.get_state(thread).next == ("compute_fields",)
    st = row_graph.run_row(rows[row_of("3.1")], [VERSION], options=OPTS, run_id=run_id)
    assert len(fake.calls) == retrieved                  # retrieval was not repeated
    assert st["computed_fields"]["qty"]["value"] == 1200 and st["final_status"] == "partial"
    assert not g.get_state(thread).next and saver.get_tuple(thread) is None   # finished thread deleted
