"""Agent-planned, unit-aware computation (eidos.copilot.compute): synthetic rows, scripted fake models only."""

from __future__ import annotations

import math
import uuid
from pathlib import Path

import pytest
import yaml
from cop_compute_synth import (
    FakeChat,
    evidence,
    install_q,
    make_workbook,
    plan_reply,
    query_plan,
)

from eidos.copilot import compute, graph, units
from eidos.copilot.contracts import AdjudicationResult

ROOT = Path(__file__).resolve().parents[2]
VIDS = [str(uuid.uuid4())]


def _ev_var(name, unit, what):
    return {"name": name, "description": what, "unit": unit, "source": "evidence", "sub_question": what}


def _run(req, client, **opts):
    return graph.run_requirement_state(req, VIDS, options={"force": True, **opts}, clients={"client": client})


# ------------------------------------------------------------------------------------------------ evaluator
@pytest.mark.parametrize("expr", [
    "__import__('os').system('echo x')", "D.real", "(lambda x: x)(1)", "x[0]", "open('f')", "'text'",
    "a if b else c", "a < b", "sum(x for x in y)", "max(a, key=b)", "a and b", "[a, b]", "D @ t", "a // b",
    "__builtins__", "pi.__class__",
])
def test_evaluator_rejects_everything_outside_the_whitelist(expr):
    with pytest.raises(compute.ExpressionError):
        compute.parse_expression(expr)


def test_evaluator_limits_and_dimension_algebra():
    with pytest.raises(compute.ExpressionError):
        compute.parse_expression("a+" * 300 + "a")
    with pytest.raises(compute.ExpressionError):
        compute.parse_expression("-(" * 40 + "a" + ")" * 40)  # nested 40 deep
    _tree, names = compute.parse_expression("ceil(L / s) + 1 + sqrt(A) * pi + max(a, b)")
    assert names == {"L", "s", "A", "a", "b", "pi"}
    ok = compute.execute("ceil(L / s) + 1", [{"name": "L", "value": 10, "unit": "m"},
                                            {"name": "s", "value": 300, "unit": "mm"}], "Nos")
    assert ok["result"]["value"] == 35  # ceil(33.33) + 1, dimensionless count
    with pytest.raises(compute.ComputeError, match="dimension mismatch"):  # metres + kilograms
        compute.execute("L + m", [{"name": "L", "value": 1, "unit": "m"}, {"name": "m", "value": 1, "unit": "kg"}],
                        "m")
    with pytest.raises(compute.ComputeError, match="dimensionless"):  # ceil of a length depends on the unit
        compute.execute("ceil(L)", [{"name": "L", "value": 1.2, "unit": "m"}], "m")
    with pytest.raises(compute.ComputeError, match="missing input"):
        compute.execute("L * B", [{"name": "L", "value": 1, "unit": "m"}], "m2")
    assert compute.expression_dims("sqrt(A) * rho * A", {"A": "m2", "rho": "kg/m3"}) == {"M": 1.0}


def test_unit_registry_si_and_typed_attributes():
    assert units.si("kg/m3")[1] == {"M": 1.0, "L": -3.0}
    assert units.si("t/m^3")[0] == 1000.0 and units.si("MT") == (1000.0, {"M": 1.0}, "t")
    assert units.si("Sq.m")[1] == {"L": 2.0} and units.si("Cub.m")[1] == {"L": 3.0} and units.si("Nos")[1] == {}
    with pytest.raises(units.UnitError):
        units.si("furlongs")
    with pytest.raises(units.UnitError):  # a lump sum has no dimension: never computed
        units.si("LS")
    t = units.typed_attributes({"size_inch": "1 1/2", "size_mm": "40", "rating": "150#", "material": "A 105",
                                "length": "450 mm", "flags": ["x"], "_typed": {}})
    assert t["size_inch"] == {"value": 1.5, "unit": "in", "kind": "quantity", "raw": "1 1/2"}
    assert t["size_mm"]["unit"] == "mm" and t["rating"]["value"] == 150 and t["material"]["kind"] == "text"
    assert t["length"] == {"value": 450.0, "unit": "mm", "kind": "quantity", "raw": "450 mm"}
    assert "flags" not in t and "_typed" not in t


# ------------------------------------------------------------------------------------------------ graph runs
def test_tank_shell_course_weight_from_evidence_dimensions(monkeypatch):
    [req] = make_workbook([{"row": 12, "description": "Shell course 1 plates - weight", "unit": "MT",
                            "unit_normalized": "t"}])
    ev = [evidence("TANK 020-T-1001 NOMINAL DIAMETER 30 m", 3),
          evidence("SHELL COURSE 1: HEIGHT 2000 mm, THICKNESS 8 mm", 4)]
    adjudicated = install_q(monkeypatch, intent="weight", evidence_items=ev)
    client = FakeChat(
        computation_plan=plan_reply("pi * (D + t) * h * t * rho", [
            _ev_var("D", "m", "tank nominal diameter"), _ev_var("h", "mm", "shell course 1 height"),
            _ev_var("t", "mm", "shell course 1 thickness"),
            {"name": "rho", "description": "steel density", "unit": "kg/m3", "source": "constant",
             "ref": "density_carbon_steel"}], "MT", assumptions=["mean diameter = D + t"]),
        computation_inputs={"values": [{"name": "D", "value": 30, "unit": "m", "evidence_handles": ["E1"]},
                                       {"name": "h", "value": 2000, "unit": "mm", "evidence_handles": ["E2"]},
                                       {"name": "t", "value": 8, "unit": "mm", "evidence_handles": ["[E2]"]}],
                            "missing": []})
    st = _run(req, client)
    ans = st["answer"]
    expected = round(math.pi * 30.008 * 2.0 * 0.008 * 7850 / 1000, 6)
    assert ans.status == "calculated" and ans.basis == "calculated"
    assert ans.value == {"value": expected, "unit": "t"}
    calc = ans.calculation
    assert calc["operation"] == "expression" and calc["expression"] == "pi * (D + t) * h * t * rho"
    by = {x["name"]: x for x in calc["inputs"]}
    assert by["rho"]["source"] == "constant" and by["rho"]["constant"] == "density_carbon_steel"
    assert "carbon steel" in by["rho"]["citation"] and by["rho"]["value"] == 7850
    assert ans.evidence[by["D"]["evidence_index"]].page_number == 3
    assert ans.evidence[by["t"]["evidence_index"]].page_number == 4 and by["h"]["unit"] == "mm"
    conv = {c["name"]: c for c in calc["conversions"]}
    assert conv["h"]["to"]["value"] == 2 and conv["t"]["to"]["value"] == 0.008 and conv["result"]["factor"] == 0.001
    assert calc["dimension_check"]["status"] == "passed" and calc["dimension_check"]["target_dimension"] == "M"
    v = ans.validation
    assert v["arithmetic_check"] == "passed" and v["evidence_sufficient"] is True and v["unit_valid"] is True
    assert v["compute"]["status"] == "ready" and v["compute"]["expression"] == calc["expression"]
    assert adjudicated == []  # computed: no adjudication call
    assert st["answer_id"] and client.count("computation_plan") == 1 and client.count("computation_inputs") == 1
    # provenance shows the formula with the values substituted
    from eidos.copilot import provenance

    norm = provenance.normalize_calculation(calc, [str(i) for i in range(len(ans.evidence))])
    assert norm["display"].startswith("pi * (30 m + 8 mm) * 2000 mm * 8 mm * 7850 kg/m3 = ")
    assert norm["inputs"][3]["constant"] == "density_carbon_steel"


def test_civil_area_from_mm_evidence_with_an_assumed_unit(monkeypatch):
    [req] = make_workbook([{"row": 20, "description": "Vitrified tile flooring - control room", "unit": "Sq.m",
                            "unit_normalized": "m2"}])
    install_q(monkeypatch, intent="area",
              evidence_items=[evidence("CONTROL ROOM 12000 x 8000 (ALL DIMENSIONS IN MM)", 7)])
    client = FakeChat(
        computation_plan=plan_reply("L * B", [_ev_var("L", "mm", "room length"), _ev_var("B", "mm", "room width")],
                                    "Sq.m"),
        computation_inputs={"values": [{"name": "L", "value": 12000, "unit": "mm", "evidence_handles": ["E1"]},
                                       {"name": "B", "value": "8,000", "unit": None, "evidence_handles": ["E1"]}]})
    ans = _run(req, client)["answer"]
    assert ans.status == "calculated" and ans.value == {"value": 96, "unit": "m2"}
    assert any("B: the evidence states no unit" in a for a in ans.calculation["assumptions"])
    assert any(i["severity"] == "warning" and "no unit" in i["message"] for i in ans.validation["issues"])


def test_volume_in_cubic_metres(monkeypatch):
    [req] = make_workbook([{"row": 21, "description": "PCC 1:4:8 below footing F1", "unit": "Cub.m",
                            "unit_normalized": "m3"}])
    install_q(monkeypatch, intent="volume", evidence_items=[evidence("FOOTING F1 10 m x 5 m, PCC 150 THK (mm)", 9)])
    client = FakeChat(
        computation_plan=plan_reply("L * B * D", [_ev_var("L", "m", "footing length"),
                                                  _ev_var("B", "m", "footing width"),
                                                  _ev_var("D", "mm", "PCC thickness")], "Cub.m"),
        computation_inputs={"values": [{"name": "L", "value": 10, "unit": "m", "evidence_handles": ["E1"]},
                                       {"name": "B", "value": 5, "unit": "m", "evidence_handles": ["E1"]},
                                       {"name": "D", "value": 150, "unit": "mm", "evidence_handles": ["E1"]}]})
    ans = _run(req, client)["answer"]
    assert ans.status == "calculated" and ans.value == {"value": 7.5, "unit": "m3"}


def test_dimension_mismatch_is_needs_review_never_coerced(monkeypatch):
    [req] = make_workbook([{"row": 30, "description": "Roof plates - weight", "unit": "MT", "unit_normalized": "t"}])
    adjudicated = install_q(monkeypatch, intent="weight", evidence_items=[evidence("ROOF 10 m x 10 m", 2)])
    client = FakeChat(computation_plan=plan_reply("L * B", [_ev_var("L", "m", "length"), _ev_var("B", "m", "w")],
                                                  "MT"))
    ans = _run(req, client)["answer"]
    assert ans.status == "needs_review" and ans.value is None
    assert "dimension mismatch" in ans.reasoning and "L^2" in ans.reasoning
    assert ans.validation["compute"]["status"] == "invalid"
    assert adjudicated == [req.id]  # a direct read was still tried
    assert client.count("computation_inputs") == 0  # an invalid plan is never filled


def test_extracted_value_must_be_written_in_the_cited_evidence(monkeypatch):
    [req] = make_workbook([{"row": 31, "description": "Floor slab area - store", "unit": "Sq.m",
                            "unit_normalized": "m2"}])
    install_q(monkeypatch, intent="area", evidence_items=[evidence("STORE 6 m x 4 m", 2)])
    client = FakeChat(
        computation_plan=plan_reply("L * B", [_ev_var("L", "m", "length"), _ev_var("B", "m", "width")], "Sq.m"),
        computation_inputs={"values": [{"name": "L", "value": 6, "unit": "m", "evidence_handles": ["E1"]},
                                       {"name": "B", "value": 5, "unit": "m", "evidence_handles": ["E1"]}]})
    ans = _run(req, client)["answer"]
    assert ans.status == "not_found" and ans.value is None  # 5 is not written in E1: a gap, not a number
    assert any("missing input B" in m and "not written" in m for m in ans.validation["calc"]["missing_fields"])


def test_missing_constant_is_a_gap_needing_review(monkeypatch):
    [req] = make_workbook([{"row": 40, "description": "Grating panels - weight", "unit": "Kg",
                            "unit_normalized": "kg"}])
    install_q(monkeypatch, intent="weight", evidence_items=[evidence("GRATING 2 m2", 5)])
    client = FakeChat(
        computation_plan=plan_reply("A * w", [_ev_var("A", "m2", "grating area"),
                                              {"name": "w", "description": "grating weight per area",
                                               "unit": "kg/m2", "source": "constant", "ref": "grating_mass_per_m2"}],
                                    "Kg"),
        computation_inputs={"values": [{"name": "A", "value": 2, "unit": "m2", "evidence_handles": ["E1"]}]})
    ans = _run(req, client)["answer"]
    assert ans.status == "needs_review" and ans.value is None
    assert "missing input w" in ans.reasoning and "not configured" in ans.reasoning
    assert any("grating_mass_per_m2" in w for w in ans.validation["compute"]["warnings"])


def test_missing_evidence_input_is_not_found_with_the_gap_named(monkeypatch):
    [req] = make_workbook([{"row": 41, "description": "Wall plaster - pump house", "unit": "Sq.m",
                            "unit_normalized": "m2"}])
    install_q(monkeypatch, intent="area", evidence_items=[evidence("PUMP HOUSE GA, GUIDE DRAWING", 5)])
    client = FakeChat(
        computation_plan=plan_reply("P * H", [_ev_var("P", "m", "wall perimeter"), _ev_var("H", "m", "wall height")],
                                    "Sq.m"),
        computation_inputs={"values": [], "missing": ["P", "H"]})
    ans = _run(req, client)["answer"]
    assert ans.status == "not_found" and ans.value is None
    missing = ans.validation["calc"]["missing_fields"]
    assert any(m.startswith("missing input P") for m in missing) and any(m.startswith("missing input H") for m in missing)


def test_not_needed_and_disabled_keep_todays_flow(monkeypatch):
    [req] = make_workbook([{"row": 50, "description": "Pressure gauge 0-10 bar", "unit": "Nos"}])
    e = evidence("PRESSURE GAUGES: 4 NOS", 8)

    def direct(r, p, evs):
        return AdjudicationResult(requirement_id=r.id, candidates=[
            {"value": 4, "unit": "Nos", "basis": "direct_extraction", "evidence": [evs[0].model_dump(mode="json")]}])

    install_q(monkeypatch, intent="count", evidence_items=[e], adjudicate=direct)
    client = FakeChat(computation_plan={"needed": False, "rationale": "stated in a schedule"})
    a1 = _run(req, client)["answer"]
    a2 = _run(req, FakeChat(), compute=False)["answer"]
    assert client.count("computation_plan") == 1
    for a in (a1, a2):
        assert a.status == "supported" and a.value == {"value": 4, "unit": "Nos"} and "compute" not in a.validation
    assert a1.confidence == a2.confidence


def test_census_count_path_is_unchanged(monkeypatch):
    from eidos.copilot import census as census_mod

    [req] = make_workbook([{"row": 51, "description": "Level transmitter", "unit": "Nos"}])
    evs = [evidence(f"020-LT-110{i}", 10 + i) for i in range(3)]

    class Out:
        def summary(self):
            return {"count": 3}

    def to_adj(r, out, vids):
        cands = [{"value": 1, "unit": "nos", "basis": "aggregated", "tag": f"020-LT-110{i}",
                  "evidence": [evs[i].model_dump(mode="json")]} for i in range(3)]
        return AdjudicationResult(requirement_id=r.id, candidates=cands), evs

    monkeypatch.setattr(census_mod, "to_adjudication", to_adj)
    adjudicated = install_q(monkeypatch, intent="count", evidence_items=[], census=lambda r, p, v, **k: Out())
    client = FakeChat()  # any model call would fail: the census needs none
    ans = _run(req, client)["answer"]
    assert ans.value == {"value": 3, "unit": "Nos"} and ans.basis == "aggregated"
    assert ans.validation["census"] == {"count": 3} and "compute" not in ans.validation
    assert client.calls == [] and adjudicated == []
    assert graph._after_cache({"cached": False}) == "adjudicate"
    assert graph.n_compute_plan({"req": req, "plan": query_plan(req, "count"), "census_adjudication": object()}) == {}


# ------------------------------------------------------------------------------------------------ plan cache
def test_plan_cache_hit_and_hashed_key(monkeypatch):
    rows = make_workbook([{"row": 60, "description": "Annular plates - weight", "unit": "MT", "label": "TK-1",
                           "column": "E"},
                          {"row": 60, "description": "Annular plates - weight", "unit": "MT", "label": "TK-2",
                           "column": "F"}])
    reply = plan_reply("A * t * rho", [_ev_var("A", "m2", "annular ring area"), _ev_var("t", "mm", "thickness"),
                                       {"name": "rho", "unit": "kg/m3", "source": "constant",
                                        "ref": "density_carbon_steel"}], "MT")
    client = FakeChat(computation_plan=[reply])
    first = compute.plan_computation(rows[0], query_plan(rows[0], "weight"), client=client)
    second = compute.plan_computation(rows[1], query_plan(rows[1], "weight"), client=client)  # other location column
    assert first.status == second.status == "ready" and first.cache == "miss" and second.cache == "hit"
    assert first.key == second.key and len(first.key) == 64 and client.count("computation_plan") == 1
    from eidos.copilot import caches

    row = caches.plan_row(first.key)
    assert row["plan"]["kind"] == "computation" and row["hits"] == 1
    third = compute.plan_computation(rows[0], query_plan(rows[0], "weight"), client=client, use_cache=False)
    assert third.status == "error"  # no scripted reply left: a planner failure is an outcome, never an exception


def test_disabled_policy_and_foreign_intents_skip_planning():
    [req] = make_workbook([{"row": 61, "description": "Valve make", "unit": None}])
    client = FakeChat()
    assert compute.plan_computation(req, query_plan(req, "attribute"), client=client).status == "skipped"
    off = {**compute.DEFAULTS, "enabled": False}
    assert compute.plan_computation(req, query_plan(req, "weight"), client=client, policy=off).status == "skipped"
    assert client.calls == []


# ------------------------------------------------------------------------------------------------ dependencies
def _run_workbook(wid, timeout=90):
    from eidos.copilot import runner

    r = runner.start_run(wid, {"concurrency": 1}, launch="thread")
    return runner.wait_run(r["id"], timeout=timeout, step=0.2)


def _current(req_id):
    from sqlalchemy import select

    from eidos.copilot import answers
    from eidos.db.models import EngineeringAnswer
    from eidos.db.session import session_scope

    with session_scope() as s:
        row = s.scalar(select(EngineeringAnswer).where(EngineeringAnswer.requirement_id == uuid.UUID(req_id),
                                                       EngineeringAnswer.superseded.is_(False)))
        return answers.to_model(s, row) if row is not None else None


def _install_planner(monkeypatch, client):
    monkeypatch.setitem(graph.OVERRIDES, "compute_plan",
                        lambda req, qplan, **k: compute.plan_computation(req, qplan, client=client))


def test_cell_reference_resolved_in_the_second_pass(monkeypatch):
    from eidos.copilot import runner

    gaskets, joints = make_workbook([{"row": 5, "description": "Gaskets 2\" 150#", "unit": "Nos"},
                                     {"row": 6, "description": "Flange joints 2\" 150#", "unit": "Nos"}])

    def direct(r, p, evs):
        if "joints" not in r.description_raw:
            return AdjudicationResult(requirement_id=r.id, candidates=[], insufficient=True)
        e = evidence("FLANGE JOINTS 2\" 150#: 12 NOS", 4)
        return AdjudicationResult(requirement_id=r.id, candidates=[
            {"value": 12, "unit": "Nos", "basis": "direct_extraction", "evidence": [e.model_dump(mode="json")]}])

    install_q(monkeypatch, intent="count", evidence_items=[evidence("PIPING MTO NOTES", 1)], adjudicate=direct)

    def planner(messages):
        user = messages[-1]["content"]
        if "Gaskets" in user:
            assert "S1: row 6" in user  # the sibling rows are offered as cell handles
            return plan_reply("joints", [{"name": "joints", "description": "flange joints", "unit": "Nos",
                                          "source": "cell", "ref": "S1"}], "Nos", rationale="one gasket per joint")
        return {"needed": False}

    _install_planner(monkeypatch, FakeChat(computation_plan=planner))
    run = _run_workbook(gaskets.workbook_id)
    assert run["state"] == "completed", run
    g, j = _current(gaskets.id), _current(joints.id)
    assert j.value == {"value": 12, "unit": "Nos"}
    assert g.status == "calculated" and g.value == {"value": 12, "unit": "Nos"}, g.validation.get("issues")
    inp = g.calculation["inputs"][0]
    assert inp["source"] == "cell" and inp["cell"] == "Sheet1!D6" and inp["requirement_id"] == joints.id
    assert g.validation["evidence_sufficient"] is True and g.validation["arithmetic_check"] == "passed"
    kinds = [e["kind"] for e in runner.run_events(run["id"])]
    assert "dependency_pass" in kinds and "dependency_final" not in kinds
    assert run["progress"]["done"] == 2 and run["progress"]["failed"] == 0


def test_dependency_cycle_is_needs_review(monkeypatch):
    from eidos.copilot import runner

    a, b = make_workbook([{"row": 5, "description": "Spacers A", "unit": "Nos"},
                          {"row": 6, "description": "Spacers B", "unit": "Nos"}])
    install_q(monkeypatch, intent="count", evidence_items=[evidence("NOTES", 1)])

    def planner(messages):
        return plan_reply("other", [{"name": "other", "unit": "Nos", "source": "cell", "ref": "S1"}], "Nos")

    _install_planner(monkeypatch, FakeChat(computation_plan=planner))
    run = _run_workbook(a.workbook_id)
    assert run["state"] == "completed", run
    for r in (a, b):
        ans = _current(r.id)
        assert ans.status == "needs_review" and ans.value is None
        assert "dependency cycle" in ans.reasoning
    events = runner.run_events(run["id"])
    final = next(e for e in events if e["kind"] == "dependency_final")
    assert set(final["data"]["cycles"]) == {a.id, b.id}
    assert compute.find_cycles({"x": ["y"], "y": ["z"], "z": ["x"], "w": ["x"]}) == {
        "x": ["x", "y", "z", "x"], "y": ["x", "y", "z", "x"], "z": ["x", "y", "z", "x"]}


def test_self_reference_is_an_invalid_plan():
    [req] = make_workbook([{"row": 70, "description": "Bolts", "unit": "Nos"}])
    plan = compute.plan_from_reply(plan_reply("n", [{"name": "n", "unit": "Nos", "source": "cell",
                                                      "ref": {"row": 70}}], "Nos"))
    _p, errors, _w = compute.validate_plan(plan, req, siblings=[])
    assert errors and "own row" in errors[0]


# ------------------------------------------------------------------------------------------------ attributes / tables
def test_attribute_and_reference_table_inputs(monkeypatch):
    """Stud bolts = joints x bolts per joint: joints is a cell, bolts per joint a reference-table row matched on the
    row's typed attribute columns. The table is added as a new ruleset version (as an admin would)."""
    from sqlalchemy import delete

    from eidos.db.models import ConfigRuleSet
    from eidos.db.session import session_scope

    table = {"key": "bolts_per_joint", "description": "bolts per flanged joint", "source": "synthetic test table",
             "columns": [{"name": "size_inch", "unit": "in"}, {"name": "rating"}, {"name": "bolts", "unit": "nos"}],
             "rows": [[2, 150, 4], [2, 300, 8], [4, 150, 8]]}
    with session_scope() as s:
        s.add(ConfigRuleSet(ruleset_key="copilot_reference_tables", version=99, description="test", rules=[table]))
    try:
        bolts, _joints = make_workbook([
            {"row": 8, "description": "Stud bolts with nuts", "unit": "Nos",
             "attributes": {"size_inch": "2", "rating": "300#",
                            "_typed": units.typed_attributes({"size_inch": "2", "rating": "300#"})}},
            {"row": 9, "description": "Flange joints", "unit": "Nos", "existing": {"kind": "value", "value": 5}}])
        plan = compute.plan_from_reply(plan_reply("j * n", [
            {"name": "j", "unit": "Nos", "source": "cell", "ref": "S1"},
            {"name": "n", "unit": "Nos", "source": "reference",
             "ref": {"table": "bolts_per_joint", "column": "bolts",
                     "match": {"size_inch": "attr:size_inch", "rating": "attr:rating"}}}], "Nos"))
        sib = compute.load_siblings(bolts, compute.compute_policy())
        plan, errors, _w = compute.validate_plan(plan, bolts, siblings=sib, tables=compute.load_tables()[0])
        assert not errors and plan.variables["j"].ref["row"] == 9
        fill = compute.fill_variables(bolts, query_plan(bolts), plan, [])
        assert fill.complete, fill.gaps
        by = {x["name"]: x for x in fill.inputs}
        assert by["j"]["value"] == 5 and by["j"]["cell_status"] == "existing"  # the workbook's own value
        assert by["n"]["value"] == 8 and by["n"]["reference"]["match"] == {"size_inch": 2.0, "rating": 300.0}
        out = compute.execute(plan.expression, fill.inputs, "Nos")
        assert out["result"]["value"] == 40
        # an attribute variable reads the typed column; a missing one is a recorded gap
        p2 = compute.plan_from_reply(plan_reply("s", [{"name": "s", "unit": "in", "source": "attribute",
                                                        "ref": "size_inch"}], "Nos"))
        f2 = compute.fill_variables(bolts, query_plan(bolts), p2, [])
        assert f2.inputs[0]["value"] == 2 and f2.inputs[0]["unit"] == "in"
        p3 = compute.plan_from_reply(plan_reply("s", [{"name": "s", "unit": "mm", "source": "attribute",
                                                        "ref": "schedule"}], "Nos"))
        assert compute.fill_variables(bolts, query_plan(bolts), p3, []).gaps[0]["name"] == "s"
    finally:
        with session_scope() as s:
            s.execute(delete(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == "copilot_reference_tables",
                                                  ConfigRuleSet.version == 99))


# ------------------------------------------------------------------------------------------------ config agreement
def test_seed_matches_code_defaults():
    doc = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "compute.yaml").read_text())
    pol = next(r for r in doc["rulesets"] if r["ruleset_key"] == "copilot_compute_policy")
    assert pol["rules"][0]["then"] == {**compute.DEFAULTS, "enabled": True}  # code default: off without the seed
    tables = next(r for r in doc["rulesets"] if r["ruleset_key"] == "copilot_reference_tables")
    assert all(t.get("example") for t in tables["rules"])  # seeded empty: the format example is never used

    class _Safe(dict):
        def __missing__(self, k):
            return "{" + k + "}"

    prompts = {p["prompt_key"]: p for p in doc["prompts"]}
    plan_p, inp_p = prompts[compute.PLAN_PROMPT_KEY], prompts[compute.INPUTS_PROMPT_KEY]
    assert plan_p["system_prompt"].format_map(_Safe()).strip() == compute.PLAN_SYSTEM_PROMPT.strip()
    assert inp_p["system_prompt"].format_map(_Safe()).strip() == compute.INPUTS_SYSTEM_PROMPT.strip()
    assert plan_p["user_prompt_template"].strip() == compute.PLAN_USER_PROMPT.strip()
    assert inp_p["user_prompt_template"].strip() == compute.INPUTS_USER_PROMPT.strip()
    assert plan_p["output_schema"] == compute.PLAN_OUTPUT_SCHEMA
    assert inp_p["output_schema"] == compute.INPUTS_OUTPUT_SCHEMA
    wb = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "workbook.yaml").read_text())
    u2 = next(r for r in wb["rulesets"] if r["ruleset_key"] == "copilot_units" and r["version"] == 2)
    assert u2["rules"][0]["dimensions"] == units.DIMENSION_EXPONENTS
    u1 = next(r for r in wb["rulesets"] if r["ruleset_key"] == "copilot_units" and r["version"] == 1)
    v2_codes = {r["code"]: r for r in u2["rules"] if r.get("code")}
    assert all(v2_codes[r["code"]] == r for r in u1["rules"])  # v2 only adds
    at = next(r for r in wb["rulesets"] if r["ruleset_key"] == "copilot_attribute_types")
    assert at["rules"] == units.ATTRIBUTE_TYPES_DEFAULT
    assert max(p["version"] for p in wb["prompts"] if p["prompt_key"] == "copilot_schema_proposal") == 2


# ------------------------------------------------------------------------------------------------ nothing stated
def _gap_case(monkeypatch, inputs):
    [req] = make_workbook([{"row": 4, "description": "SHELL PLATE LAYOUT AND DETAILS (020-T-1001)", "unit": "kg"}])
    ev = [evidence("TANK 020-T-1001 DIAMETER 20 m", 3), evidence("SHELL: HEIGHT 2 m, THICKNESS 10 mm", 4)]
    adjudicated = install_q(monkeypatch, intent="weight", evidence_items=ev)
    gap_plan = plan_reply("pi * D * h * t * rho", [
        _ev_var("D", "m", "tank diameter"), _ev_var("h", "m", "shell height"), _ev_var("t", "mm", "shell thickness"),
        {"name": "rho", "description": "steel density", "unit": "kg/m3", "source": "constant",
         "ref": "density_carbon_steel"}], "kg")
    client = FakeChat(computation_plan=[{"needed": False, "rationale": "a drawing BOM value"}, gap_plan],
                      computation_inputs=inputs)
    return req, client, adjudicated


def test_nothing_stated_weight_is_computed_and_always_reviewed(monkeypatch):
    req, client, adjudicated = _gap_case(monkeypatch, {"values": [
        {"name": "D", "value": 20, "unit": "m", "evidence_handles": ["E1"]},
        {"name": "h", "value": 2, "unit": "m", "evidence_handles": ["E2"]},
        {"name": "t", "value": 10, "unit": "mm", "evidence_handles": ["E2"]}], "missing": []})
    st = _run(req, client)
    ans = st["answer"]
    assert ans.basis == "calculated" and ans.status == "needs_review"
    assert ans.value["value"] == pytest.approx(math.pi * 20 * 2 * 0.01 * 7850, rel=1e-6)
    v = ans.validation
    assert v["computed_when_not_stated"] is True and v["compute_gap"]["status"] == "ready"
    assert any(i["check"] == "review_required" for i in v["issues"])
    assert len(adjudicated) == 1 and client.count("computation_plan") == 2
    second = client.calls[[c["schema_name"] for c in client.calls].index("computation_plan", 1)]
    assert "search_outcome" in second["messages"][-1]["content"]  # the planner is told nothing is stated
    from eidos.copilot import answers
    from eidos.db.models import EngineeringAnswer
    from eidos.db.session import session_scope

    with session_scope() as s:  # never served from the answer cache
        assert s.get(EngineeringAnswer, uuid.UUID(str(st["answer_id"]))).answer_key is None
    assert answers is not None


def test_nothing_stated_unfillable_stays_not_found(monkeypatch):
    req, client, _ = _gap_case(monkeypatch, {"values": [], "missing": ["D", "h", "t"]})
    ans = _run(req, client)["answer"]
    assert ans.status == "not_found" and ans.value is None and ans.basis == "not_found"
    assert ans.validation["compute_gap"]["status"] == "gap" and ans.validation["compute_gap"]["gaps"]
    assert "compute" not in ans.validation


def test_nothing_stated_counts_are_never_computed(monkeypatch):
    [req] = make_workbook([{"row": 9, "description": "Pressure gauges", "unit": "Nos"}])
    install_q(monkeypatch, intent="count", evidence_items=[evidence("PRESSURE GAUGE DATA SHEET", 2)])
    client = FakeChat(computation_plan=[{"needed": False, "rationale": "counted from schedules"}])
    ans = _run(req, client)["answer"]
    assert ans.status == "not_found" and client.count("computation_plan") == 1
    assert "compute_gap" not in ans.validation


def test_gap_planning_has_its_own_prompt_cache_key_and_a_repair_round(monkeypatch):
    [req] = make_workbook([{"row": 7, "description": "BOTTOM PLATE (020-T-9001)", "unit": "kg"}])
    qp = query_plan(req, "weight")
    bad = plan_reply("pi / 4 * D ** 2 * t * density_carbon_steel", [_ev_var("D", "m", "diameter"),
                                                                     _ev_var("t", "mm", "bottom thickness")], "kg")
    good = plan_reply("pi / 4 * D ** 2 * t * rho", [
        _ev_var("D", "m", "diameter"), _ev_var("t", "mm", "bottom thickness"),
        {"name": "rho", "description": "steel density", "unit": "kg/m3", "source": "constant",
         "ref": "density_carbon_steel"}], "kg")
    client = FakeChat(computation_plan=[{"needed": False, "rationale": "a BOM value"}, bad, good])
    normal = compute.plan_computation(req, qp, client=client)
    gap = compute.plan_computation(req, qp, client=client, gap={"missing_fields": ["weight"]})
    assert normal.status == "not_needed" and gap.status == "ready" and gap.key != normal.key
    assert gap.llm.get("repaired") is True and client.count("computation_plan") == 3
    system = client.calls[1]["messages"][0]["content"]
    assert "Nothing in the documents states" in system  # the gap prompt, not the normal planner's
    assert "is invalid" in client.calls[2]["messages"][-1]["content"]
    again = compute.plan_computation(req, qp, client=client, gap={"missing_fields": ["weight"]})
    assert again.cache == "hit" and again.status == "ready" and client.count("computation_plan") == 3


def test_variable_lookups_use_own_words_and_one_identifier_and_windows():
    """A row naming 12 tags must not drown a variable's lookup: one query with the variable's own words (no
    identifiers), one with the first identifier; the input extractor sees windows around those words."""
    [req] = make_workbook([{"row": 3, "description": "SHELL PLATE (020-T-1001 ~ 1012)", "unit": "kg"}])
    qp = query_plan(req, "weight").model_copy(update={"identifiers": [f"020-T-10{i:02d}" for i in range(1, 13)]})
    v = compute.ComputationVariable(description="shell course thicknesses of the crude storage tank", unit="mm",
                                    source="evidence", sub_question="What are the shell course thicknesses for "
                                                                    "020-T-1001 ~ 1012, in mm?")
    terms = compute.variable_terms(v, "shell_t", compute.DEFAULTS)
    assert terms[:3] == ["shell", "course", "thicknesses"] and not any(any(c.isdigit() for c in t) for t in terms)
    plans = compute.variable_plans(qp, "shell_t", v, compute.DEFAULTS)
    assert [p.identifiers for p in plans] == [[], ["020-T-1001"]] and len({p.plan_key for p in plans}) == 2
    assert "020" not in plans[0].normalized_description
    long = evidence("HEADER " * 200 + "S1=36, S2=30 SHELL COURSE THICKNESS (MM) " + "FILLER " * 200, 3233)
    w = compute._windowed(long, ["shell", "course"], 300)
    assert "S1=36" in w.source_text and len(w.source_text) < 400 and long.source_text.startswith("HEADER")


def test_gap_planner_uses_the_gap_reasoning_provider(monkeypatch):
    """settings.gap_reasoning_provider (e.g. a thinking model) plans the nothing-stated computation and is part of
    its cache key; the normal planner keeps the run's client."""
    from eidos import providers

    [req] = make_workbook([{"row": 5, "description": "BOTTOM PLATE (020-T-9002)", "unit": "kg"}])
    qp = query_plan(req, "weight")
    thinker = FakeChat(computation_plan=[{"needed": False, "rationale": "x"}])
    normal = FakeChat(computation_plan=[{"needed": False, "rationale": "y"}])
    monkeypatch.setattr(providers, "get_chat_client", lambda key: thinker if key == "think_test" else normal)
    out = compute.plan_computation(req, qp, client=normal, gap={"missing_fields": []},
                                   settings={"reasoning_provider": "r", "gap_reasoning_provider": "think_test"})
    assert out.status == "not_needed" and thinker.count("computation_plan") == 1 and normal.count("computation_plan") == 0
    out2 = compute.plan_computation(req, qp, client=normal, gap={"missing_fields": []},
                                    settings={"reasoning_provider": "r"})
    assert out2.key != out.key and normal.count("computation_plan") == 1


def test_thinking_gap_planner_that_runs_out_hands_its_reasoning_on(monkeypatch):
    """A thinking model that spends its whole budget reasoning returns no answer; the end of its reasoning goes to the
    run's reasoning model, which writes the plan."""
    from eidos import providers
    from eidos.providers.openai_compat import ChatResult

    [req] = make_workbook([{"row": 6, "description": "SHELL PLATE (020-T-9003)", "unit": "kg"}])
    qp = query_plan(req, "weight")

    class Thinker:
        model_name = "thinker"
        calls = 0

        def chat(self, messages, **kw):
            Thinker.calls += 1
            raw = {"choices": [{"finish_reason": "length", "message": {
                "content": "", "reasoning_content": "... the shell has courses S1..S3 of different thickness ..."}}]}
            return ChatResult("", None, raw, "thinker", 1.0, 1)

    good = plan_reply("pi * D * h * (t1 + t2 + t3) * rho", [
        _ev_var("D", "m", "diameter"), _ev_var("h", "m", "course height"), _ev_var("t1", "mm", "course 1"),
        _ev_var("t2", "mm", "course 2"), _ev_var("t3", "mm", "course 3"),
        {"name": "rho", "description": "steel density", "unit": "kg/m3", "source": "constant",
         "ref": "density_carbon_steel"}], "kg")
    writer = FakeChat(computation_plan=[good])
    monkeypatch.setattr(providers, "get_chat_client", lambda key: Thinker())
    out = compute.plan_computation(req, qp, client=writer, gap={"missing_fields": []}, use_cache=False,
                                   settings={"reasoning_provider": "r", "gap_reasoning_provider": "think"})
    assert out.status == "ready" and out.llm.get("handoff") is True and Thinker.calls == 1
    handed = writer.calls[0]["messages"]
    assert "courses S1..S3" in handed[-2]["content"] and "JSON plan only" in handed[-1]["content"]
