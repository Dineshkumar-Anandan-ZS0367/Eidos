"""Planner v2 (structured query decomposition) and the query execution orchestrator + sufficiency loop.

Synthetic requirements and scripted fake models only; retrieval / census / adjudication are replaced through
graph.OVERRIDES (or passed to orchestrator.execute directly)."""

from __future__ import annotations

import sys
import types
import uuid
from pathlib import Path

import pytest
import yaml
from cop_orch_synth import FakeBudget, FakeChat, evidence, make_workbook, req_model

from eidos.copilot import graph, orchestrator, planner
from eidos.copilot.contracts import AdjudicationResult, PlannedQuery

ROOT = Path(__file__).resolve().parents[2]
VIDS = [str(uuid.uuid4())]
PLAN_REPLY = {"intent": "quantity", "sub_questions": ["find it"], "expected_fields": ["quantity"],
              "strategy": ["lexical", "text"]}

PIPE_ROLES = {"item": "identity", "pipe_class": "identity", "size_inch": "identity", "rating": "identity",
              "material": "specification", "face": "specification", "standard": "specification",
              "size_mm": "consistency"}


def _pipe_req(**kw):
    attrs = {"item": "PIPE", "pipe_class": "A1A", "size_inch": "1 1/2", "rating": "SCH XS",
             "material": "ASTM A106 GR.B", "face": "PE", "standard": "ASME B36.10", "size_mm": "40",
             "_roles": dict(PIPE_ROLES)}
    return req_model("PIPE", "MTR", kind="revision", label="R-1", attributes=attrs, column="AT", row=12, **kw)


def _plan(req, chat=None, **kw):
    return planner.plan(req, client=chat or FakeChat(query_plan=dict(PLAN_REPLY)), use_cache=False, **kw)


def _texts(plan):
    return " | ".join(q.text for q in plan.queries)


# ---------------------------------------------------------------------------------------------- seed == code
def test_seed_matches_code_defaults(db):
    doc = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "orchestrator.yaml").read_text())
    rs = {}
    for r in sorted(doc["rulesets"], key=lambda r: r["version"]):  # latest version of each ruleset
        rs[r["ruleset_key"]] = r
    assert rs[planner.DECOMPOSITION_RULESET]["rules"][0]["then"] == planner.DECOMPOSITION_DEFAULTS
    assert rs[orchestrator.RULESET_KEY]["rules"][0]["then"] == orchestrator.DEFAULTS
    # seeded into the DB and read back unchanged
    assert planner.decomposition_settings()[0] == planner.DECOMPOSITION_DEFAULTS
    cfg, version = orchestrator.settings()
    assert cfg == orchestrator.DEFAULTS and version == 1
    q = {p["prompt_key"]: p for p in yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "query.yaml")
                                                    .read_text())["prompts"]}["copilot_query_planner"]
    assert q["version"] == 2 and q["output_schema"] == planner.OUTPUT_SCHEMA
    assert q["system_prompt"].strip() == planner.SYSTEM_PROMPT.strip()


# ---------------------------------------------------------------------------------------------- planner v2
def test_plan_shape_differs_per_target_column(db):
    """Same description, different target columns: the queries follow the column's role, unit and scope."""
    desc = "LEVEL SWITCH TUNING FORK - Receiving and transportation from owner storage facility to site"
    count_area = _plan(req_model(desc, "Nos", kind="area", label="COT Area"))
    weight = _plan(req_model(desc, "kg"))
    bc = {q.intent: q for q in count_area.queries}
    bw = {q.intent: q for q in weight.queries}
    assert set(bc) == {"identification", "scope", "quantity", "validation"}
    assert "scope" not in bw  # no scope column, no remarks: no scope query
    q4c, q4w = bc["quantity"], bw["quantity"]
    assert {"census", "visual"} <= set(q4c.retrieval) and "compute" not in q4c.retrieval
    assert "compute" in q4w.retrieval and "census" not in q4w.retrieval
    assert q4c.filters["location"] == "COT Area" and "location" not in q4w.filters
    assert "COT Area" in q4c.text and "QTY" in q4c.text and "WEIGHT" in q4w.text
    assert q4c.expected_unit.upper() == "NOS" and q4w.expected_unit.upper() == "KG"
    # the item's own words, not the activity text after the dash
    assert bw["identification"].text.startswith("LEVEL SWITCH TUNING FORK")
    assert "TRANSPORTATION" not in _texts(count_area).upper()
    assert bc["quantity"].depends_on == [bc["identification"].id]
    assert bc["validation"].optional and bc["validation"].retrieval == ["visual"]
    assert count_area.queries != weight.queries


def test_piping_row_gets_identity_only_filters_and_no_revision_filter(db):
    req = _pipe_req()
    p = _plan(req)
    assert p.queries, "structured plan expected"
    ident = {"item": "PIPE", "pipe_class": "A1A", "size_inch": "1 1/2", "rating": "SCH XS"}
    for q in p.queries:
        assert set(q.filters.get("identity") or {}) <= set(ident)
        assert "location" not in q.filters and "revision" not in q.filters
    q1 = next(q for q in p.queries if q.intent == "identification")
    assert q1.filters["identity"] == ident
    txt = _texts(p)
    for spec in ("A106", "B36.10", " PE"):  # specification values never search or filter
        assert spec not in txt
    # the revision label of the client's MTO column is never a location / document filter / sub-question
    assert "R-1" not in txt and not p.location_constraints and "structured" not in p.strategy
    assert not any("R-1" in s for s in p.sub_questions)
    assert all("structured" not in q.retrieval for q in p.queries)
    # specification constraints are soft, identity strict
    assert p.attribute_constraints["material"]["strict"] is False
    assert p.attribute_constraints["pipe_class"]["strict"] is True
    sub = orchestrator.query_retrieval_plan(p, q1)
    assert set(sub.attribute_constraints) <= set(ident) and not sub.location_constraints
    assert sub.normalized_description == q1.text and sub.queries == []


def test_identifiers_are_soft_and_bounded(db):
    req = req_model("SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1012 )", "kg")
    p = _plan(req)
    assert len(p.identifiers) == 12
    for q in p.queries:
        assert len(q.filters.get("identifiers") or []) <= planner.DECOMPOSITION_DEFAULTS["max_identifiers_per_query"]
    q4 = next(q for q in p.queries if q.intent == "quantity")
    assert q4.text.startswith("SHELL PLATE") and "WEIGHT" in q4.text
    assert "020-T-1004" not in _texts(p)  # never the full expanded range


def test_short_description_borrows_parent_context(db):
    req = req_model("0 m to 1.5 m", "Cum", kind="location", label="GATE HOUSE",
                    parent_context=["EARTHWORK", "Excavation in all kinds of soil"])
    p = _plan(req)
    q4 = next(q for q in p.queries if q.intent == "quantity")
    assert "EXCAVATION" in q4.text and "0 m to 1.5 m" in q4.text and "GATE HOUSE" in q4.text
    assert "compute" in q4.retrieval


def test_short_item_name_is_also_searched_alone(db):
    """A short row name borrows its section words for context, but the item's own name is searched alone too
    (scope-of-work text names "Static Radio" without the section heading)."""
    req = req_model("Static Radio", "Nos.", kind="area", label="COT Area",
                    parent_context=["VERY HIGH FREQUENCY", "Installation of VERY HIGH FREQUENCY sets"])
    ids = [q for q in _plan(req).queries if q.intent == "identification"]
    assert any(q.text.strip().upper() == "STATIC RADIO" and q.optional for q in ids)
    assert any("FREQUENCY" in q.text.upper() for q in ids)
    long = req_model("Pressure safety valve with inlet isolation", "Nos.", kind="area", label="COT Area")
    ids = [q for q in _plan(long).queries if q.intent == "identification"]
    assert len(ids) == 1  # the item name equals the subject: no duplicate query
    # a long item name under a section heading is also searched with that heading (not the paragraph under it)
    hh = req_model("IS Hand Held Equipments with accessories", "Nos.", kind="area", label="COT Area",
                   parent_context=["VERY HIGH FREQUENCY", "Installation of VERY HIGH FREQUENCY along with mounting"])
    texts = [q.text.upper() for q in _plan(hh).queries if q.intent == "identification"]
    assert any("HAND HELD" in x and "VERY HIGH FREQUENCY" in x and "INSTALLATION" not in x for x in texts)


def test_model_refinement_is_guarded_and_shared_across_location_columns(db):
    def reply(messages):
        user = messages[1]["content"]
        assert "{location}" in user and "ADMIN BLDG" not in user and "WARE HOUSE" not in user  # slot, not the label
        return {**PLAN_REPLY, "queries": [
            {"id": "Q1", "text": "PVC door schedule {location}", "evidence_type": "door schedule"},
            {"id": "Q2", "text": "door 900x2100 {location}"},  # an unstated size: baseline text kept
            {"id": "Q3", "text": "PVC DOOR quantity {location}", "drop": True},  # quantity is never dropped
            {"id": "N1", "intent": "scope", "text": "door finishing schedule {location}"},
            {"id": "N2", "intent": "quantity", "text": "door 1234 count"},  # invented number: not added
        ]}
    chat = FakeChat(query_plan=reply)
    base = {"description": "PVC DOOR", "unit": "Nos"}
    r1 = req_model(base["description"], base["unit"], kind="location", label="ADMIN BLDG", column="D")
    r2 = r1.model_copy(update={"id": str(uuid.uuid4()), "dimension": {"kind": "location", "label": "WARE HOUSE",
                                                                      "column": "E"},
                               "target": {"field": "quantity", "cell": "E10", "writable": True}})
    p1 = planner.plan(r1, client=chat)
    p2 = planner.plan(r2, client=chat)
    assert chat.count("query_plan") == 1  # one decomposition for the description, reused by the second column
    assert p1.plan_key != p2.plan_key and p2.versions["decomposition"] == "shared_cache"
    by1 = {q.id: q for q in p1.queries}
    by2 = {q.id: q for q in p2.queries}
    assert by1["Q1"].text == "PVC door schedule ADMIN BLDG" and by2["Q1"].text == "PVC door schedule WARE HOUSE"
    assert by1["Q1"].evidence_type == "door schedule"
    assert "900x2100" not in by1["Q2"].text
    assert "Q3" in by1 and by1["Q3"].intent == "quantity"
    assert by1["N1"].intent == "scope" and by1["N1"].text.endswith("ADMIN BLDG") and "N2" not in by1
    assert by1["N1"].filters.get("location") in (None, "ADMIN BLDG")


def test_revision_columns_share_one_decomposition(db):
    chat = FakeChat(query_plan=lambda m: {**PLAN_REPLY, "queries": []})
    r0 = _pipe_req()
    r1 = r0.model_copy(update={"id": str(uuid.uuid4()), "dimension": {"kind": "revision", "label": "R-0",
                                                                      "column": "AQ"}})
    p0, p1 = planner.plan(r0, client=chat), planner.plan(r1, client=chat)
    assert chat.count("query_plan") == 1 and "R-1" not in chat.user() and "R-0" not in chat.user()
    assert [q.text for q in p0.queries] == [q.text for q in p1.queries]


def test_decomposition_off_gives_legacy_plans(db, monkeypatch):
    monkeypatch.setattr(planner, "decomposition_settings",
                        lambda s=None: ({**planner.DECOMPOSITION_DEFAULTS, "enabled": False}, None))
    p = _plan(req_model("PVC DOOR", "Nos", kind="location", label="ADMIN BLDG"))
    assert p.queries == []


# ---------------------------------------------------------------------------------------------- execution
def _q(qid, intent, text, deps=(), retrieval=("lexical", "text"), optional=False, **filters):
    return PlannedQuery(id=qid, intent=intent, text=text, retrieval=list(retrieval), depends_on=list(deps),
                        optional=optional, filters=filters)


def test_dependency_order_tagging_and_merge(db):
    req = req_model("ELBOW 90 LR", "Nos")
    plan = _plan(req).model_copy(update={"queries": [
        _q("Q1", "identification", "ELBOW 90 LR"),
        _q("Q2", "quantity", "ELBOW 90 LR QTY", deps=["Q1"]),
        _q("Q3", "scope", "ELBOW scope"),
        _q("Q4", "validation", "ELBOW drawing", deps=["Q2"], retrieval=["visual"], optional=True)]})
    shared = evidence("ELBOW 90 LR QTY 4", 3, doc="BOM-7")
    calls: list[tuple] = []

    def retrieve(sub):
        calls.append((sub.normalized_description, list(sub.identifiers)))
        if sub.normalized_description == "ELBOW 90 LR":
            return [shared, evidence("ELBOW general note", 1, doc="SPEC-1")]
        if sub.normalized_description == "ELBOW 90 LR QTY":
            return [evidence("ELBOW QTY table", 5, doc="BOM-7"), shared]
        return [evidence("scope page", 9)]

    out = orchestrator.execute(req, plan, VIDS, retrieve=retrieve, retrieve_visual=lambda s: [], cfg=orchestrator.DEFAULTS)
    order = [c[0] for c in calls]
    assert order.index("ELBOW 90 LR") < order.index("ELBOW 90 LR QTY")  # dependency first
    q2_ids = dict(calls)["ELBOW 90 LR QTY"]
    assert q2_ids == ["BOM-7", "SPEC-1"]  # documents its dependency found, as soft identifiers
    runs = {r.query.id: r for r in out.runs}
    assert runs["Q4"].skipped and not runs["Q4"].items  # optional: only as a follow-up
    tagged = {e.source_text: e.extracted for e in out.evidence}
    assert tagged["ELBOW 90 LR QTY 4"]["query_ids"] == ["Q2", "Q1"] or set(
        tagged["ELBOW 90 LR QTY 4"]["query_ids"]) == {"Q1", "Q2"}
    assert out.evidence[0].extracted["query_id"] == "Q2"  # quantity evidence first (merge priority)
    assert len(out.evidence) == 4 and out.retrieval_key
    trace = out.trace()
    assert [q["id"] for q in trace["queries"]] == ["Q1", "Q3", "Q2", "Q4"]
    assert trace["queries"][2]["top"][0]["doc"] == "BOM-7"


def test_levels_break_cycles_and_ignore_unknown_dependencies():
    qs = [_q("A", "quantity", "a", deps=["B"]), _q("B", "identification", "b", deps=["A"]),
          _q("C", "scope", "c", deps=["ZZ"])]
    lv = orchestrator.levels(qs)
    assert [q.id for q in lv[0]] == ["C"] or "C" in [q.id for q in lv[0]]
    assert sorted(q.id for lvl in lv for q in lvl) == ["A", "B", "C"]


def test_failing_query_is_recorded_not_raised(db):
    req = req_model("ELBOW", "Nos")
    plan = _plan(req).model_copy(update={"queries": [_q("Q1", "identification", "x"), _q("Q2", "quantity", "y")]})

    def retrieve(sub):
        if sub.normalized_description == "x":
            raise RuntimeError("index down")
        return [evidence("ELBOW 2", 1)]
    out = orchestrator.execute(req, plan, VIDS, retrieve=retrieve, cfg=orchestrator.DEFAULTS)
    runs = {r.query.id: r for r in out.runs}
    assert "index down" in runs["Q1"].error and len(runs["Q2"].items) == 1 and len(out.evidence) == 1


# ---------------------------------------------------------------------------------------------- graph
def _install(monkeypatch, *, retrieve, adjudicate, census=None, compute_plan=None, planned=None):
    calls = {"retrieve": [], "adjudicate": 0, "compute_plan": 0, "visual": []}

    def _p(req, **k):
        return planned(req) if planned else _plan(req)

    def _r(req, plan, **k):
        calls["retrieve"].append(plan.normalized_description)
        return retrieve(plan)

    def _v(req, plan, **k):
        calls["visual"].append(plan.normalized_description)
        return retrieve(plan, visual=True) if retrieve.__code__.co_argcount > 1 else []

    def _a(req, plan, ev, **k):
        calls["adjudicate"] += 1
        return adjudicate(req, plan, ev)

    def _cp(req, plan, **k):
        calls["compute_plan"] += 1
        return compute_plan(req, plan) if compute_plan else None

    monkeypatch.setitem(graph.OVERRIDES, "plan", _p)
    monkeypatch.setitem(graph.OVERRIDES, "retrieve", _r)
    monkeypatch.setitem(graph.OVERRIDES, "retrieve_visual", _v)
    monkeypatch.setitem(graph.OVERRIDES, "adjudicate", _a)
    monkeypatch.setitem(graph.OVERRIDES, "census", census or (lambda req, plan, vids, **k: None))
    monkeypatch.setitem(graph.OVERRIDES, "compute_plan", _cp)
    return calls


def _value_adjudicator(marker: str, value: float, missing=("shell plate weight",)):
    def adj(req, plan, ev):
        hit = [e for e in ev if marker in (e.source_text or "")]
        if hit:
            d = hit[0].model_dump(mode="json")
            return AdjudicationResult(requirement_id=req.id, candidates=[
                {"value": value, "unit": req.unit_raw, "evidence": [d], "basis": "direct_extraction", "notes": "",
                 "handles": ["E1"]}])
        return AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True,
                                  missing_fields=list(missing))
    return adj


def _run(req, **opts):
    clients = opts.pop("clients", {})
    return graph.run_requirement_state(req, VIDS, options={"force": True, "investigate": False, **opts},
                                       clients=clients)


def test_follow_up_round_on_missing_then_sufficient(monkeypatch):
    [req] = make_workbook([{"row": 4, "description": "SHELL PLATE LAYOUT AND DETAILS (020-T-1001)", "unit": "kg"}])

    def retrieve(plan):
        if "summary" in plan.normalized_description.lower():  # only the follow-up asks for the weight summary
            return [evidence("WEIGHT SUMMARY: SHELL PLATES 41250 kg", 7, doc="020-T-1001-GA")]
        return [evidence("SHELL PLATE LAYOUT general notes", 2, doc="020-T-1001")]
    calls = _install(monkeypatch, retrieve=retrieve,
                     adjudicate=_value_adjudicator("41250", 41250, missing=("weight summary table",)))
    st = _run(req)
    ans = st["answer"]
    assert ans.value == {"value": 41250, "unit": "kg"} and calls["adjudicate"] == 2
    suff = ans.validation["sufficiency"]
    assert suff["decision"] == "sufficient" and suff["round"] == 1
    orch = ans.validation["orchestration"]
    fu = [q for q in orch["queries"] if q["id"].startswith("F1.")]
    assert fu and fu[0]["text"].lower().startswith("weight summary table") and orch["rounds"] == 1
    assert any("F1.1" in ids for ids in ans.validation["evidence_query_ids"])
    first = [q for q in orch["queries"] if not q["id"].startswith("F")]
    assert {q["intent"] for q in first} >= {"identification", "quantity"}


def test_stops_when_sufficient_without_follow_up(monkeypatch):
    [req] = make_workbook([{"row": 5, "description": "PVC DOOR", "unit": "Nos", "label": "ADMIN BLDG"}])
    calls = _install(monkeypatch, retrieve=lambda p: [evidence("PVC DOOR ADMIN BLDG 6 Nos", 3)],
                     adjudicate=_value_adjudicator("6 Nos", 6))
    ans = _run(req)["answer"]
    assert ans.value["value"] == 6 and calls["adjudicate"] == 1
    assert ans.validation["sufficiency"]["decision"] == "sufficient"
    assert not any(q["id"].startswith("F") for q in ans.validation["orchestration"]["queries"])


def test_absence_is_not_zero_and_the_loop_is_bounded(monkeypatch):
    [req] = make_workbook([{"row": 6, "description": "SPIRAL STAIRWAY (020-T-3001)", "unit": "kg"}])
    calls = _install(monkeypatch, retrieve=lambda p: [evidence("unrelated text", 1)],
                     adjudicate=_value_adjudicator("never", 1, missing=("stairway weight", "stringer weight",
                                                                         "tread weight", "landing weight")))
    ans = _run(req)["answer"]
    rounds = orchestrator.DEFAULTS["sufficiency"]["max_rounds"]
    assert ans.value is None and ans.status == "not_found" or ans.value is None
    assert calls["adjudicate"] == 1 + rounds
    suff = ans.validation["sufficiency"]
    assert suff["decision"] == "missing" and suff["stopped"].startswith("max_rounds")
    per_round = orchestrator.DEFAULTS["sufficiency"]["max_follow_ups_per_round"]
    fu = [q for q in ans.validation["orchestration"]["queries"] if q["id"].startswith("F")]
    assert 0 < len(fu) <= rounds * per_round
    texts = [q["text"] for q in ans.validation["orchestration"]["queries"]]
    assert any(q["retrieval"] == ["visual"] for q in ans.validation["orchestration"]["queries"]
               if q["id"].startswith("F"))  # the modality switch was tried
    assert len(set(zip(texts, [tuple(q["retrieval"]) for q in ans.validation["orchestration"]["queries"]],
                       strict=True))) == len(texts)  # nothing asked twice


def test_nothing_new_to_ask_stops_early(monkeypatch):
    [req] = make_workbook([{"row": 7, "description": "GASKET", "unit": "Nos"}])
    monkeypatch.setattr(orchestrator, "settings", lambda s=None: ({
        **orchestrator.DEFAULTS, "sufficiency": {**orchestrator.DEFAULTS["sufficiency"], "modality_switch": False}},
        1))
    calls = _install(monkeypatch, retrieve=lambda p: [], adjudicate=_value_adjudicator("x", 1, missing=("count",)))
    ans = _run(req)["answer"]
    assert calls["adjudicate"] == 1 and ans.value is None
    assert ans.validation["sufficiency"]["stopped"] == "nothing new to ask"


def test_budget_exhaustion_skips_queries_and_ends_the_loop(monkeypatch):
    [req] = make_workbook([{"row": 8, "description": "SHELL PLATE LAYOUT (020-T-1001)", "unit": "kg"}])
    calls = _install(monkeypatch, retrieve=lambda p: [evidence("notes", 1)],
                     adjudicate=_value_adjudicator("never", 1))
    budget = FakeBudget(retrieval=1, llm=5, vlm=0)
    ans = _run(req, clients={"budget": budget})["answer"]
    qs = ans.validation["orchestration"]["queries"]
    assert len(calls["retrieve"]) == 1 and budget.used["retrieval"] == 1
    assert any(q.get("skipped", "").startswith("budget exhausted") for q in qs)
    assert calls["adjudicate"] == 1 and ans.validation["sufficiency"]["stopped"] == "budget exhausted"
    assert ans.validation["orchestration"]["budget"]["retrieval"] == 0 and ans.value is None


def test_llm_budget_exhausted_adjudicates_without_a_model(monkeypatch, fake_chat):
    from eidos.copilot import adjudication

    [req] = make_workbook([{"row": 9, "description": "ELBOW", "unit": "Nos"}])
    _install(monkeypatch, retrieve=lambda p: [evidence("ELBOW QTY 3", 1)],
             adjudicate=lambda r, p, ev: adjudication.adjudicate_detailed(r, p, ev, client=FakeChat()))
    monkeypatch.delitem(graph.OVERRIDES, "adjudicate")
    chat = FakeChat(evidence_adjudication={"candidates": [], "insufficient": True})
    st = _run(req, clients={"budget": FakeBudget(llm=0), "client": chat})
    assert chat.count("evidence_adjudication") == 0  # blocked: no model call
    assert st["adjudication_llm"]["skipped"] == "budget exhausted (llm)"
    assert st["answer"].value is None


def test_conflict_runs_the_validation_query(monkeypatch):
    [req] = make_workbook([{"row": 11, "description": "VALVE GATE", "unit": "Nos", "label": "COT Area",
                            "kind": "area"}])
    seen = []

    def retrieve(plan, visual=False):
        seen.append((plan.normalized_description, visual))
        return [evidence("VALVE GATE 4 Nos", 2), evidence("VALVE GATE 5 Nos", 3)]

    def adj(req, plan, ev):
        ds = [e.model_dump(mode="json") for e in ev[:2]]
        cands = [{"value": 4, "unit": "Nos", "evidence": [ds[0]], "basis": "direct_extraction", "handles": ["E1"]},
                 {"value": 5, "unit": "Nos", "evidence": [ds[1]], "basis": "direct_extraction", "handles": ["E2"]}]
        return AdjudicationResult(requirement_id=req.id, candidates=cands,
                                  conflicts=[{"kind": "value_mismatch", "values": [{"value": 4}, {"value": 5}]}])
    calls = _install(monkeypatch, retrieve=retrieve, adjudicate=adj)
    ans = _run(req)["answer"]
    assert calls["visual"], "the optional validation query (visual) ran as the conflict follow-up"
    suff = ans.validation["sufficiency"]
    assert suff["decision"] == "conflicting" and ans.status == "conflict"
    assert calls["adjudicate"] == 2  # one validation round, then nothing new: the conflict is kept, no silent pick


def test_compute_planning_is_routed_by_the_quantity_query(monkeypatch):
    [count_req, weight_req] = make_workbook([{"row": 12, "description": "PRESSURE GAUGE", "unit": "Nos"},
                                             {"row": 13, "description": "PLATFORM", "unit": "kg"}])
    calls = _install(monkeypatch, retrieve=lambda p: [], adjudicate=_value_adjudicator("x", 1, missing=("count",)))
    _run(count_req)
    assert calls["compute_plan"] == 0  # a count's quantity query routes to census / visual, not to compute
    _run(weight_req)
    assert calls["compute_plan"] >= 1  # planned (and asked again on the nothing-stated gap path)


def test_legacy_flow_unchanged_without_queries(monkeypatch):
    [req] = make_workbook([{"row": 14, "description": "PVC DOOR", "unit": "Nos", "label": "ADMIN BLDG"}])
    calls = _install(monkeypatch, retrieve=lambda p: [evidence("PVC DOOR ADMIN BLDG 6 Nos", 3)],
                     adjudicate=_value_adjudicator("6 Nos", 6),
                     planned=lambda r: _plan(r).model_copy(update={"queries": []}))
    st = _run(req)
    assert calls["retrieve"] == ["PVC DOOR"] and calls["adjudicate"] == 1  # one retrieval with the plan itself
    assert "orchestration" not in st["answer"].validation and "sufficiency" not in st["answer"].validation
    assert st["adjudication"].sufficiency is None
    # option orchestrator=false: the legacy flow although the plan has queries
    calls2 = _install(monkeypatch, retrieve=lambda p: [evidence("PVC DOOR ADMIN BLDG 6 Nos", 3)],
                      adjudicate=_value_adjudicator("6 Nos", 6))
    st2 = _run(req, orchestrator=False)
    assert st2["plan"].queries and calls2["retrieve"] == [st2["plan"].normalized_description]
    assert "orchestration" not in st2["answer"].validation and st2["answer"].value["value"] == 6


def test_skip_by_applicability(monkeypatch):
    [keep, hold, run] = make_workbook([{"row": 20, "description": "A", "unit": "Nos"},
                                       {"row": 21, "description": "B", "unit": "Nos"},
                                       {"row": 22, "description": "C", "unit": "Nos"}])
    decisions = {keep.id: "keep: existing value kept", hold.id: "not_applicable: remark HOLD", run.id: "extract"}
    fake = types.ModuleType("eidos.copilot.applicability")
    fake.run_action = lambda req: decisions.get(req.id)
    monkeypatch.setitem(sys.modules, "eidos.copilot.applicability", fake)
    calls = _install(monkeypatch, retrieve=lambda p: [], adjudicate=_value_adjudicator("x", 1))
    assert _run(keep)["skipped"] == "keep: existing value kept"
    assert _run(hold)["skipped"] == "not_applicable: remark HOLD"
    st = _run(run)
    assert st["skipped"] is None and st["answer"] is not None and calls["adjudicate"] >= 1
    fake.run_action = lambda req: (_ for _ in ()).throw(RuntimeError("broken"))  # never blocks a requirement
    assert graph.skip_reason(run) is None


def test_sufficiency_decisions():
    from eidos.copilot import adjudication

    req = req_model("X", "Nos")
    plan = planner.deterministic_plan(req, planner.DEFAULTS, plan_key="t")
    ok = AdjudicationResult(requirement_id="r", candidates=[{"value": 3}])
    assert adjudication.sufficiency(req, plan, ok)["decision"] == "sufficient"
    part = AdjudicationResult(requirement_id="r", candidates=[{"value": 3}], insufficient=True,
                              missing_fields=["second sheet"])
    assert adjudication.sufficiency(req, plan, part)["missing"] == ["second sheet"]
    none = AdjudicationResult(requirement_id="r", candidates=[], insufficient=True)
    s = adjudication.sufficiency(req, plan, none, n_evidence=0)
    assert s["decision"] == "missing" and "no evidence was retrieved" in s["reason"] and s["missing"] == ["count"]
    # the model asks for the row's own attributes: they identify the item, they are not missing
    attrs = AdjudicationResult(requirement_id="r", candidates=[], insufficient=True,
                               missing_fields=["pipe_class", "length"])
    req2 = req_model("PIPE", "MTR", attributes={"pipe_class": "A1A"})
    plan2 = planner.deterministic_plan(req2, planner.DEFAULTS, plan_key="t")
    assert adjudication.sufficiency(req2, plan2, attrs)["missing"] == ["length"]
    oos = adjudication.sufficiency(req, plan, none, rejected_candidates=[
        {"reason": "scope_mismatch (whole): the value measures 'tank erection weight'"}])
    assert oos["decision"] == "out_of_scope"
    conf = AdjudicationResult(requirement_id="r", candidates=[{"value": 3}, {"value": 4}],
                              conflicts=[{"kind": "value_mismatch"}])
    assert adjudication.sufficiency(req, plan, conf)["decision"] == "conflicting"


def test_adjudicate_detailed_attaches_sufficiency_only_for_structured_plans(db):
    from eidos.copilot import adjudication

    req = req_model("ELBOW", "Nos")
    legacy = planner.deterministic_plan(req, planner.DEFAULTS, plan_key="t")
    chat = FakeChat(evidence_adjudication={"candidates": [], "insufficient": True, "missing_fields": ["count"]})
    assert adjudication.adjudicate_detailed(req, legacy, [evidence("ELBOW", 1)], client=chat).result.sufficiency is None
    structured = _plan(req)
    res = adjudication.adjudicate_detailed(req, structured, [evidence("ELBOW", 1)], client=chat).result
    assert res.sufficiency["decision"] == "missing" and res.sufficiency["missing"] == ["count"]


@pytest.mark.parametrize("missing,expect_text", [(["weight summary table"], True), (["unit", "count"], False),
                                                  (["shell_plate_weight"], False)])  # = the quantity query
def test_follow_up_queries_use_missing_fields_and_skip_generic(db, missing, expect_text):
    req = req_model("SHELL PLATE (020-T-1001)", "kg")
    plan = _plan(req)
    executed = [q for q in plan.queries if not q.optional]
    fus = orchestrator.follow_up_queries(req, plan, {"decision": "missing", "missing": missing}, executed,
                                         round_no=1, cfg=orchestrator.DEFAULTS)
    text_qs = [q for q in fus if q.retrieval != ["visual"]]
    assert bool(text_qs) is expect_text
    assert any(q.retrieval == ["visual"] for q in fus)  # modality switch
    assert all(q.intent == "follow_up" and q.id.startswith("F1.") for q in fus)
    assert orchestrator.follow_up_queries(req, plan, {"decision": "sufficient"}, executed, round_no=1) == []


def test_census_never_reads_a_revision_label_as_an_area(monkeypatch):
    [req] = make_workbook([{"row": 30, "description": "SPCR & BLIND", "unit": "Nos", "kind": "revision",
                            "label": "R-1", "column": "AT"}])
    seen = []
    _install(monkeypatch, retrieve=lambda p: [], adjudicate=_value_adjudicator("x", 1, missing=("count",)),
             census=lambda r, p, v, **k: seen.append(dict(r.dimension)))
    _run(req)
    assert seen and seen[0]["label"] is None and seen[0]["kind"] == "revision"


def test_real_budget_per_requirement_and_workbook_run(db):
    from eidos.copilot.budget import Budget

    req = req_model("ELBOW", "Nos")
    st = {"budget": {"requirement": {"retrieval": 2}, "workbook": {"llm": 1}}}
    Budget.reset(req.workbook_id)
    b = orchestrator.budget_for(None, st, req=req, run_id="run-1")
    plan = _plan(req).model_copy(update={"queries": [_q("Q1", "identification", "a"), _q("Q2", "quantity", "b"),
                                                     _q("Q3", "scope", "c")]})
    out = orchestrator.execute(req, plan, VIDS, retrieve=lambda s: [], budget=b, cfg=orchestrator.DEFAULTS)
    assert [r.skipped for r in out.runs].count("budget exhausted (retrieval)") == 1
    assert orchestrator.exhausted(b, "retrieval")
    other = orchestrator.budget_for(None, st, req=req_model("TEE", "Nos").model_copy(
        update={"workbook_id": req.workbook_id}), run_id="run-1")
    assert b.charge("llm") and not other.charge("llm")  # the workbook run's llm budget is shared
    assert orchestrator.budget_for(None, st, req=req, run_id="run-2").charge("llm")  # another run: own counters
    assert orchestrator.budget_view(b)["retrieval"] == 0
