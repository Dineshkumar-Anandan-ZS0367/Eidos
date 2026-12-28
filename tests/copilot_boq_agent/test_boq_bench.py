"""Offline benchmark (spec §13): dry runs (no answers written), failure groups, a candidate staged INACTIVE, the dev /
held-out gate, promotion refused on an unverified key or without an approver, promotion and rollback."""

from __future__ import annotations

import pytest
from boq_synth import (
    HV,
    MV,
    SCOPE,
    VERSION,
    FakeRetriever,
    accept_all,
    build_workbook,
    fake_adjudicate,
    row_of,
    text_reply,
)

from eidos.copilot import graph as cell_graph
from eidos.copilot.boq_agent import benchmark, runtime
from eidos.copilot.boq_agent import config as bcfg

KEY = """sheet,cell,expected,status,unit,pages,field,section,modality,complexity,verified,split
Sheet1,D{r31},1200,value,m,1,qty,power_cable,table,simple,{v},dev
Sheet1,K{r31},,not_in_evidence,,,remarks,power_cable,text,simple,{v},dev
Sheet1,D{r52},,not_in_evidence,,,qty,power_cable,table,simple,{v},dev
Sheet1,D{r14},,not_in_evidence,,,qty,junction_box,table,simple,{v},heldout
"""
VAL = bcfg.VALIDATION_RULESET.format(discipline="electrical")


def _fakes(fake_chat):
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([HV, MV, SCOPE])
    cell_graph.OVERRIDES["retrieve_visual"] = FakeRetriever([])
    cell_graph.OVERRIDES["adjudicate"] = fake_adjudicate
    runtime.OVERRIDES["reasoning"] = fake_chat(boq_text_fields=text_reply)
    runtime.OVERRIDES["critic"] = fake_chat(boq_critic=accept_all)


def _answers(wb_id) -> int:
    from sqlalchemy import func, select

    from eidos.db.models import EngineeringAnswer, EngineeringRequirement
    from eidos.db.session import session_scope

    with session_scope() as s:
        return int(s.scalar(select(func.count()).select_from(EngineeringAnswer).join(
            EngineeringRequirement, EngineeringRequirement.id == EngineeringAnswer.requirement_id).where(
            EngineeringRequirement.workbook_id == wb_id)) or 0)


def _active_version(key: str):
    from eidos.copilot import caches

    return caches.ruleset_rules(key)[1]


def test_compare_gate():
    base = {"answerable_accuracy": 0.5, "abstention_correctness": 1.0, "unsupported_rate": 0.0,
            "abstained_without_proof": 0.0, "attribution_accuracy": None, "calculation_accuracy": None}
    better = {**base, "answerable_accuracy": 1.0}
    assert benchmark.compare(base, better)["passed"]
    assert benchmark.compare(base, better)["improvements"] == ["answerable_accuracy"]
    worse = {**better, "unsupported_rate": 0.25}              # a gain does not buy an unsupported value
    g = benchmark.compare(base, worse)
    assert not g["passed"] and g["regressions"] == ["unsupported_rate"]
    assert not benchmark.compare(base, dict(base))["passed"]  # no gain on dev: nothing to promote
    assert benchmark.compare(base, dict(base), require_gain=False)["passed"]  # held-out: no regression is enough
    # a gain no larger than the spread of two baseline runs is model variance, not an improvement
    small = {**base, "abstention_correctness": 1.0 + 0.0}
    noisy = benchmark.compare({**base, "abstention_correctness": 0.98}, small,
                              noise={"abstention_correctness": 0.02})
    assert not noisy["passed"] and noisy["within_noise"] == ["abstention_correctness"]
    assert benchmark.compare(base, better, noise={"answerable_accuracy": 0.1})["passed"]
    band = benchmark.noise_band({"answerable_accuracy": 0.5, "unsupported_rate": None},
                                {"answerable_accuracy": 0.25, "unsupported_rate": 0.1})
    assert band["answerable_accuracy"] == 0.25 and band["unsupported_rate"] == 0.0


def test_failure_groups_and_proposal():
    def cell(status, *, filled=False, correct=False, agent=None, proof=False, usable=False, field="qty"):
        return {"key": {"status": status}, "filled": filled, "correct_tol": correct, "agent_status": agent,
                "proof_valid": proof, "coverage": {"usable": usable}, "field": field, "section": "power_cable",
                "cell": "D1"}
    cells = [cell("value", correct=True), cell("value"), cell("value", usable=True),
             cell("value", filled=True), cell("not_in_evidence", filled=True),
             cell("not_in_evidence", agent="NEEDS_REVIEW"), cell("not_in_evidence", agent="NOT_FOUND", proof=True)]
    kinds = [benchmark.failure_kind(c) for c in cells]
    assert kinds == [None, "missed_no_evidence", "missed_with_evidence", "wrong_value", "unsupported",
                     "abstained_without_proof", None]
    groups = benchmark.failure_groups(cells)
    assert sum(g["n"] for g in groups) == 5
    patch, reasons = benchmark.propose(groups)
    agent = patch[bcfg.AGENT_RULESET]
    assert agent["retrieval"]["per_query_top_k"] > bcfg.AGENT_DEFAULTS["retrieval"]["per_query_top_k"]
    assert agent["budgets"]["max_retrieval_rounds"] == bcfg.AGENT_DEFAULTS["budgets"]["max_retrieval_rounds"] + 1
    assert patch[VAL]["identity"]["min_subject_hits"] == 2
    assert reasons and all("->" in r or " on:" in r for r in reasons)
    assert benchmark.propose([]) == ({}, [])


def test_bench_stage_promote_rollback(db, fake_chat, tmp_path, monkeypatch):
    from eidos.db.session import session_scope

    wb, _rows = build_workbook(f"bench{id(object())}")
    _fakes(fake_chat)
    monkeypatch.setattr(benchmark, "_version_ids", lambda _wb: [VERSION])
    rows = {"r31": row_of("3.1"), "r52": row_of("5.2"), "r14": row_of("14")}
    key = tmp_path / "key.csv"
    key.write_text(KEY.format(v="true", **rows))
    original = _active_version(VAL)
    opts = {"refine_queries": False, "investigate": False}
    # a deliberately bad active configuration: an item must be named 9 times -> the remarks are left for review
    # without an absence proof
    bad = benchmark.stage({VAL: {"identity": {"min_subject_hits": 9}}}, bench_id="bad", actor="test")
    with session_scope() as s:
        benchmark._activate(s, VAL, bad[VAL]["version"])
    try:
        base = benchmark.run_split(str(wb.id), key, split="dev", options=opts, version_ids=[VERSION])
        assert base["rows"] == 2 and base["key_cells"] == 3
        assert base["metrics"]["abstention_correctness"] == 0.5
        assert [(g["kind"], g["field"]) for g in base["failures"]] == [("abstained_without_proof", "remarks")]
        assert _answers(wb.id) == 0                              # dry: the workbook is untouched

        res = benchmark.bench(str(wb.id), key, patch={VAL: {"identity": {"min_subject_hits": 1}}}, options=opts,
                              actor="test")
        assert _answers(wb.id) == 0
        staged = res["staged"][VAL]["version"]
        assert _active_version(VAL) == bad[VAL]["version"]        # staged inactive: real runs unchanged
        assert res["gate"]["dev"]["passed"] and set(res["gate"]["dev"]["improvements"]) == {"abstention_correctness",
                                                                  "abstained_without_proof"}
        assert res["candidate"]["dev"]["metrics"]["abstention_correctness"] == 1.0
        assert res["gate"]["heldout"]["passed"] and res["passed"]
        assert res["noise"]["abstention_correctness"] == 0.0 and res["baseline_flips"] == []
        assert {(f["field"], f["first"], f["second"]) for f in res["candidate_flips"]} == {
            ("remarks", "abstained_without_proof", "ok")}
        md = benchmark.markdown(res)
        assert "copilot-boq-promote" in md and "| abstention_correctness | 0.5 | 1.0 | 0.5 |" in md

        with pytest.raises(benchmark.BenchBlocked, match="approve-by"):
            benchmark.promote(res["bench_id"], approve_by=" ")
        unverified = tmp_path / "key_unverified.csv"
        unverified.write_text(KEY.format(v="false", **rows))
        with pytest.raises(benchmark.BenchBlocked, match="not verified"):
            benchmark.promote(res["bench_id"], approve_by="engineer A", key_path=unverified)

        p = benchmark.promote(res["bench_id"], approve_by="engineer A", key_path=key)
        assert p["promoted"] == {VAL: staged} and p["previous"] == {VAL: bad[VAL]["version"]}
        assert _active_version(VAL) == staged
        cfg, ver = bcfg.validation_settings("electrical")
        assert ver == staged and cfg["identity"]["min_subject_hits"] == 1

        rb = benchmark.rollback(actor="engineer A")
        assert rb["restored"] == {VAL: bad[VAL]["version"]} and _active_version(VAL) == bad[VAL]["version"]
        with pytest.raises(benchmark.BenchBlocked):
            benchmark.promote("nope", approve_by="engineer A")
    finally:
        with session_scope() as s:
            benchmark._activate(s, VAL, original)


def test_bench_no_gain_is_not_promotable(db, fake_chat, tmp_path, monkeypatch):
    wb, _rows = build_workbook(f"bench0{id(object())}")
    _fakes(fake_chat)
    monkeypatch.setattr(benchmark, "_version_ids", lambda _wb: [VERSION])
    key = tmp_path / "key.csv"
    key.write_text(KEY.format(v="true", r31=row_of("3.1"), r52=row_of("5.2"), r14=row_of("14")))
    original = _active_version(VAL)
    try:
        res = benchmark.bench(str(wb.id), key, patch={VAL: {"words": {"tolerance": 0.004}}},
                              options={"refine_queries": False, "investigate": False}, actor="test")
        assert res["staged"] and not res["passed"] and "heldout" not in res["gate"]
        with pytest.raises(benchmark.BenchBlocked, match="did not pass"):
            benchmark.promote(res["bench_id"], approve_by="engineer A", key_path=key)
        assert _active_version(VAL) == original
    finally:
        from eidos.db.session import session_scope

        with session_scope() as s:
            benchmark._activate(s, VAL, original)


def test_stage_seeds_a_missing_ruleset_first_and_promote_checks_the_candidate(db, tmp_path):
    """A ruleset never seeded in the DB gets its seed as active v1 before the candidate (v2, inactive) - the
    candidate never takes the seed's version; promotion refuses a version that is not this round's candidate."""
    from sqlalchemy import delete, select

    from eidos.audit import record
    from eidos.db.models import ConfigRuleSet
    from eidos.db.session import session_scope

    key = bcfg.COMMERCIAL_RULESET
    with session_scope() as s:
        s.execute(delete(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key))
    staged = benchmark.stage({key: {"version_ids": ["x"]}}, bench_id="seedtest", actor="test")
    assert staged[key]["version"] == 2 and staged[key]["base_version"] == 1
    with session_scope() as s:
        rows = {r.version: r for r in s.scalars(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key))}
        assert rows[1].active and not rows[2].active
        assert rows[1].rules == [{"id": "defaults", "then": bcfg.COMMERCIAL_DEFAULTS}]
        # a bench result pointing at v1 (not its candidate) is refused even when it passed on a verified key
        k = tmp_path / "k.csv"
        k.write_text("sheet,cell,expected,status,field,verified,split\nSheet1,D1,,not_in_evidence,qty,true,dev\n")
        record(s, "boq_bench.result", "workbook", "wb", "fake", {"bench_id": "forged", "key": str(k), "passed": True,
                                                                 "staged": {key: {"version": 1}}}, actor="test")
    with pytest.raises(benchmark.BenchBlocked, match="no longer the candidate"):
        benchmark.promote("forged", approve_by="engineer A")
    assert bcfg.commercial_settings()[1] == 1
