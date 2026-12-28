"""Row x column applicability (eidos.copilot.applicability): deterministic rules, the ambiguous location-matrix class,
the batched agent pass (one call per row, scripted fake model), caching, budget, engineer overrides that survive
re-normalisation, run_action, the matrix and the API."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
import yaml
from cop_sem_env import FakeChat, approve, stored
from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.copilot import applicability as A
from eidos.copilot.contracts import ColumnSemantics, EngineeringRequirementModel
from eidos.copilot.requirements import normalize

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------------------------- pure rules
def test_unit_decides_extract_or_calculate():
    tgt = ColumnSemantics(attribute_role="target", calculation_required=True)
    assert A.decide(existing_kind=None, remarks=None, unit="Cub.m", column=tgt)["action"] == "calculate"
    assert A.decide(existing_kind=None, remarks=None, unit="MT", column=None)["action"] == "calculate"
    assert A.decide(existing_kind=None, remarks=None, unit="Nos.", column=tgt)["action"] == "extract"
    assert A.decide(existing_kind=None, remarks=None, unit="LS", column=tgt)["action"] == "extract"
    assert A.decide(existing_kind=None, remarks=None, unit=None, column=tgt)["action"] == "extract"  # nothing to compute
    assert A.decide(existing_kind=None, remarks=None, unit=None, column=None)["action"] == "extract"
    read_only = ColumnSemantics(attribute_role="target", calculation_required=False, source="engineer")
    assert A.decide(existing_kind=None, remarks=None, unit="Cub.m", column=read_only)["action"] == "extract"
    # computed kinds come from the semantics ruleset, not from code
    assert A.decide(existing_kind=None, remarks=None, unit="MT", column=None,
                    sem_cfg={"computed_dimensions": ["volume"]})["action"] == "extract"


def test_existing_values_follow_the_policy():
    d = A.decide(existing_kind="value", remarks="HOLD", unit="Nos", column=None)
    assert (d["action"], d["rule"], d["source"]) == ("keep", "existing_value", "rule")  # existing wins over HOLD
    assert A.decide(existing_kind="formula", remarks=None, unit="Nos", column=None)["action"] == "keep"
    assert A.decide(existing_kind="error", remarks=None, unit="Nos", column=None)["action"] == "review"
    cfg = {**A.DEFAULTS, "existing_value_action": "validate_existing"}
    assert A.decide(existing_kind="value", remarks=None, unit="Nos", column=None, cfg=cfg)["action"] == \
        "validate_existing"


def test_scope_remarks_come_from_the_ruleset():
    d = A.decide(existing_kind=None, remarks="HOLD (OWS)", unit="Nos", column=None, basis="b1")
    assert d["action"] == "not_applicable" and d["rule"] == "remark:hold" and "HOLD (OWS)" in d["reason"]
    assert d["basis"] == "b1" and d["scope"] == "HOLD (OWS)"
    n = A.decide(existing_kind=None, remarks="REST QTY UNDER HOLD", unit="MTR", column=None)
    assert n["action"] == "calculate" and n["rule"] == "unit+remark:narrowed" and "REST QTY" in n["reason"]
    assert A.decide(existing_kind=None, remarks="HOLD-DOWN BOLTS", unit="Nos", column=None)["action"] == "extract"
    assert A.decide(existing_kind=None, remarks="Deleted in rev 2", unit="Nos", column=None)["action"] == \
        "not_applicable"
    # another vocabulary is configuration only
    cfg = {**A.DEFAULTS, "scope_remarks": [{"id": "frozen", "pattern": r"\bON ICE\b", "action": "review",
                                            "reason": "frozen by the client"}]}
    assert A.decide(existing_kind=None, remarks="HOLD", unit="Nos", column=None, cfg=cfg)["action"] == "extract"
    f = A.decide(existing_kind=None, remarks="item on ice", unit="Nos", column=None, cfg=cfg)
    assert (f["action"], f["rule"]) == ("review", "remark:frozen")


def test_column_semantics_rules():
    assert A.decide(existing_kind=None, remarks=None, unit="Nos",
                    column=ColumnSemantics(attribute_role="derived"))["action"] == "keep"
    assert A.decide(existing_kind=None, remarks=None, unit="Nos",
                    column=ColumnSemantics(attribute_role="target", applies_to="none"))["action"] == "not_applicable"


def _req(col: str, label: str, kind: str = "location", action: str = "extract") -> EngineeringRequirementModel:
    return EngineeringRequirementModel(
        id=str(uuid.uuid4()), workbook_id=str(uuid.uuid4()), sheet_name="S", source_row=9, source_cells={},
        discipline=None, item_code="1", description_raw="Door", description_normalized="Door", unit_raw="Nos",
        unit_normalized="nos", dimension={"kind": kind, "label": label, "column": col},
        attributes={"_applicability": A.decide(existing_kind=None, remarks=None, unit="Nos", column=None)
                    if action == "extract" else {"action": action, "reason": "x", "source": "rule", "rule": "r"}},
        target={"field": "location_quantity", "cell": f"{col}9", "writable": True})


def test_mark_ambiguous_needs_enough_location_columns():
    two = [_req("D", "A"), _req("E", "B")]
    assert A.mark_ambiguous(two) == 0 and all(r.attributes["_applicability"]["rule"] == "unit" for r in two)
    three = [_req("D", "A"), _req("E", "B"), _req("F", "C", action="keep"), _req("G", "D")]
    assert A.mark_ambiguous(three) == 3
    marked = [r.attributes["_applicability"] for r in three if r.attributes["_applicability"]["rule"] == A.AMBIGUOUS_RULE]
    assert len(marked) == 3 and all(m["action"] == "extract" and m["work_action"] == "extract" for m in marked)
    areas = [_req(c, c, kind="area") for c in "DEFG"]  # not a configured agent kind
    assert A.mark_ambiguous(areas) == 0
    rev = [_req("D", "A"), _req("E", "B"), _req("F", "C")]
    assert A.mark_ambiguous(rev, {**A.DEFAULTS, "ambiguous_action": "review"}) == 3
    assert {r.attributes["_applicability"]["action"] for r in rev} == {"review"}


def test_run_action_and_legacy():
    r = _req("D", "A")
    assert A.run_action(r) == "extract" and A.is_work(r)
    r.attributes = {"_applicability": {"action": "not_applicable", "reason": "x"}}
    assert A.run_action(r) == "not_applicable" and not A.is_work(r)
    r.attributes = {}
    assert A.run_action(r) is None and A.is_work(r)  # legacy: run as before
    assert A.run_action({"attributes": {}}) is None


# ---------------------------------------------------------------------------------------------- normalisation
def _by_cell(reqs, sheet):
    return {r.target["cell"]: r for r in reqs if r.sheet_name == sheet}


def test_piping_normalisation_applicability():
    wb = stored("piping")
    approve(wb)
    cot = _by_cell(normalize(wb.id), "COT")
    act = {c: A.run_action(r) for c, r in cot.items()}
    assert act["L9"] == act["M9"] == "not_applicable"  # 20" pipe on HOLD, nothing filled
    assert "HOLD" in cot["L9"].attributes["_applicability"]["reason"]
    assert act["L18"] == "keep" and act["M18"] == "keep"  # HOLD row with an existing value / formula: kept
    assert act["L17"] == act["M17"] == "keep"
    assert act["L7"] == "calculate" and act["M8"] == "calculate"  # MTR: a length is computed
    assert act["L10"] == "extract" and act["L19"] == "extract"  # NOS: counted / read
    assert all(r.attributes["_applicability"]["basis"] for r in cot.values())


def test_civil_location_matrix_is_ambiguous_until_the_agent_decides():
    wb = stored("civil")
    approve(wb)
    reqs = normalize(wb.id)
    gc = _by_cell(reqs, "General Civil")
    assert A.run_action(gc["G14"]) == "keep"
    amb = [r for r in gc.values() if r.attributes["_applicability"]["rule"] == A.AMBIGUOUS_RULE]
    assert len(amb) == len(gc) - 1  # every blank location cell: 5 location columns >= agent_min_columns
    assert A.run_action(gc["D10"]) == "calculate" and A.run_action(gc["D16"]) == "extract"  # Cub.m vs Nos.
    m = A.matrix(wb.id, "General Civil")
    sh = m["sheets"][0]
    assert [c["label"] for c in sh["columns"]] == ["ADMIN BLDG", "SUBSTATION", "CONTROL BLDG", "WARE HOUSE",
                                                   "GATE HOUSE"]
    assert sh["counts"]["pending_agent"] == len(amb) and sh["counts"]["total"] == len(gc)
    row14 = next(r for r in sh["rows"] if r["row"] == 14)
    assert row14["cells"]["G"]["action"] == "keep" and row14["cells"]["G"]["rule"] == "existing_formula"


# ---------------------------------------------------------------------------------------------- agent pass
def _asked(messages) -> dict[str, str]:
    """{letter: label} of the columns listed in the user prompt."""
    return dict(re.findall(r"^- ([A-Z]{1,3}): ([^\n(]+?)(?: \(header:.*)?$", messages[-1]["content"], re.MULTILINE))


def door_reply(messages):
    asked = _asked(messages)
    item = messages[-1]["content"]
    out = []
    for letter, label in asked.items():
        if "door" in item.lower():
            a, conf = {"GATE HOUSE": ("yes", 0.9), "SUBSTATION": ("no", 0.9), "WARE HOUSE": ("unsure", 0.5),
                       "ADMIN BLDG": ("no", 0.3)}.get(label, (None, None))
            if a is None:
                continue  # CONTROL BLDG left unanswered
            out.append({"column": letter, "applicable": a, "confidence": conf, "reason": f"{label} reason"})
        else:
            out.append({"column": letter, "applicable": "yes", "confidence": 0.8, "reason": "civil work"})
    out.append({"column": "ZZ", "applicable": "no", "reason": "never asked"})  # must be ignored
    return {"columns": out}


def _gc_rows(wb_id):
    return {r.target["cell"]: r for r in normalize(wb_id) if r.sheet_name == "General Civil"}


def test_agent_batches_one_call_per_row_and_maps_decisions():
    wb = stored("civil")
    approve(wb)
    gc = _gc_rows(wb.id)
    rows_with_amb = {r.source_row for r in gc.values() if r.attributes["_applicability"]["rule"] == A.AMBIGUOUS_RULE}
    fake = FakeChat(door_reply)
    out = A.run_agent(wb.id, sheet="General Civil", client=fake)
    assert out["calls"] == len(fake.calls) == len(rows_with_amb) and out["rows"] == len(rows_with_amb)
    assert out["cache_hits"] == 0 and out["failed"] == 0
    # one call per row, over all of the row's ambiguous columns, with the item's context
    call14 = next(c for c in fake.calls if "For TMT" in c[-1]["content"])
    assert set(_asked(call14).values()) == {"ADMIN BLDG", "SUBSTATION", "CONTROL BLDG", "GATE HOUSE"}  # G14 filled
    assert "WARE HOUSE" in call14[-1]["content"]  # ... but shown as a column with a value
    assert "Reinforcement HYSD" in call14[-1]["content"]  # parent context
    after = _by_cell(normalize(wb.id), "General Civil")  # re-normalisation keeps the agent's decisions
    door = {c[0]: after[c].attributes["_applicability"] for c in after if c.endswith("16")}
    assert door["H"]["action"] == "extract" and door["H"]["source"] == "agent"  # GATE HOUSE: yes
    assert door["E"]["action"] == "not_applicable" and "SUBSTATION" in door["E"]["reason"]
    assert door["G"]["action"] == "review"  # unsure
    assert door["D"]["action"] == "review" and door["D"]["confidence"] == 0.3  # a "no" below the floor
    assert door["F"]["rule"] == A.AMBIGUOUS_RULE and door["F"]["source"] == "rule"  # unanswered: unchanged
    assert A.run_action(after["E16"]) == "not_applicable" and A.run_action(after["H16"]) == "extract"
    assert all(after[f"{c}10"].attributes["_applicability"]["action"] == "calculate" for c in "DEFGH")
    m = A.matrix(wb.id, "General Civil")
    assert m["counts"]["by_action"]["not_applicable"] >= 2  # E16 and E18 (the other door row)


def test_agent_cache_budget_and_failures():
    wb = stored("civil", "a")
    approve(wb)
    gc = _gc_rows(wb.id)
    n_rows = len({r.source_row for r in gc.values() if r.attributes["_applicability"]["rule"] == A.AMBIGUOUS_RULE})
    # budget: two calls, the other rows stay undecided
    fake = FakeChat(door_reply)
    out = A.run_agent(wb.id, sheet="General Civil", client=fake, max_calls=2)
    assert out["calls"] == 2 == len(fake.calls) and out["skipped_budget"] == n_rows - 2
    still = [r for r in _gc_rows(wb.id).values() if A.of(r)["rule"] == A.AMBIGUOUS_RULE]
    assert len({r.source_row for r in still}) == n_rows - 2
    # a failing model call leaves its row undecided
    boom = FakeChat(lambda m: RuntimeError("model down"))
    out = A.run_agent(wb.id, sheet="General Civil", client=boom, max_calls=1)
    assert out["calls"] == 1 and out["failed"] == 1 and out["decided"] == {}
    # the same content in another workbook: answered from the cache, no call
    A.run_agent(wb.id, sheet="General Civil", client=FakeChat(door_reply))
    wb2 = stored("civil", "b")
    approve(wb2)
    _gc_rows(wb2.id)
    again = FakeChat(door_reply)
    out2 = A.run_agent(wb2.id, sheet="General Civil", client=again)
    assert out2["calls"] == 0 and out2["cache_hits"] == n_rows and not again.calls
    assert A.run_action(_gc_rows(wb2.id)["E16"]) == "not_applicable"
    # another model is another cache key
    wb3 = stored("civil", "c")
    approve(wb3)
    _gc_rows(wb3.id)
    other = FakeChat(door_reply)
    other.model_name = "another-model"
    assert A.run_agent(wb3.id, sheet="General Civil", client=other)["calls"] == n_rows


def test_agent_disabled_and_nothing_to_decide():
    wb = stored("piping")
    approve(wb)
    normalize(wb.id)
    fake = FakeChat(door_reply)
    assert A.run_agent(wb.id, client=fake)["rows"] == 0 and not fake.calls  # no location matrix
    assert A.run_agent(wb.id, client=fake, cfg={"agent_enabled": False}).get("disabled")


def test_engineer_override_survives_renormalisation_and_agent():
    wb = stored("civil", "o")
    approve(wb)
    gc = _gc_rows(wb.id)
    out = A.override(gc["H16"].id, "not_applicable", "no gate house doors in this package", actor="eng")
    assert out["source"] == "engineer" and out["previous"] == "extract" and out["cell"] == "H16"
    with pytest.raises(ValueError):
        A.override(gc["H16"].id, "maybe")
    with pytest.raises(LookupError):
        A.override(str(uuid.uuid4()), "keep")
    after = _gc_rows(wb.id)
    assert A.of(after["H16"])["source"] == "engineer" and A.run_action(after["H16"]) == "not_applicable"
    fake = FakeChat(door_reply)
    A.run_agent(wb.id, sheet="General Civil", client=fake)
    assert all("H: GATE HOUSE" not in c[-1]["content"] for c in fake.calls if "pressed steel door" in
               c[-1]["content"].lower())  # the engineer's cell is not asked again
    assert A.run_action(_gc_rows(wb.id)["H16"]) == "not_applicable"


def test_api_matrix_run_override():
    from eidos.copilot.api_workbook import router

    app = FastAPI()
    app.include_router(router, prefix="/api/copilot")
    client = TestClient(app)
    wb = stored("civil", "api")
    approve(wb)
    base = f"/api/copilot/workbooks/{wb.id}/applicability"
    r = client.post(f"{base}/run", json={"agent": False})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requirements"] == body["counts"]["total"] and body["counts"]["pending_agent"] > 0
    m = client.get(base, params={"sheet": "General Civil"}).json()
    cell = next(r for r in m["sheets"][0]["rows"] if r["row"] == 16)["cells"]["H"]
    r = client.post(f"{base}/override", json={"requirement_id": cell["requirement_id"], "action": "keep",
                                              "reason": "checked"})
    assert r.status_code == 200 and r.json()["action"] == "keep" and r.json()["source"] == "engineer"
    assert client.post(f"{base}/override", json={"requirement_id": cell["requirement_id"],
                                                 "action": "maybe"}).status_code == 422
    assert client.post(f"{base}/override", json={"requirement_id": str(uuid.uuid4()),
                                                 "action": "keep"}).status_code == 404
    assert client.get(f"/api/copilot/workbooks/{uuid.uuid4()}/applicability").status_code == 404
    m2 = client.get(base, params={"sheet": "General Civil"}).json()
    assert next(r for r in m2["sheets"][0]["rows"] if r["row"] == 16)["cells"]["H"]["source"] == "engineer"


def test_parse_reply_only_asked_columns():
    batch = {"columns": [{"column": "D", "label": "ADMIN BLDG"}, {"column": "O", "label": "GATE HOUSE"}]}
    dec = A.parse_reply({"columns": [{"column": "O", "applicable": "no", "reason": "r"},
                                     {"column": "gate house", "applicable": "yes", "reason": "dup"},
                                     {"column": "X", "applicable": "no", "reason": "not asked"},
                                     {"column": "D", "applicable": "perhaps", "reason": "odd"}]}, batch, A.DEFAULTS)
    assert set(dec) == {"gate house", "admin bldg"}
    assert dec["gate house"]["applicable"] == "no"  # first answer per column wins
    assert dec["admin bldg"]["applicable"] == "unsure"


def test_applicability_seed_matches_code():
    doc = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "applicability.yaml").read_text())
    rs = next(r for r in doc["rulesets"] if r["ruleset_key"] == A.RULESET_KEY)
    assert rs["rules"][0]["then"] == A.DEFAULTS
    p = next(p for p in doc["prompts"] if p["prompt_key"] == A.PROMPT_KEY)
    assert p["system_prompt"] == A.SYSTEM and p["user_prompt_template"] == A.USER
    variables = {"sheet": "S", "item": "{}", "columns": "- D: X", "n_columns": 1}
    system, user, version = A._prompt(variables)  # seeded into the test database by the conftest
    assert version == p["version"] and system == A.SYSTEM and user == A.USER.format(**variables)
    assert set(p["input_variables"]) == set(variables)


def test_agent_reply_budget_and_empty_reply():
    wb = stored("civil", "tok")
    approve(wb)
    _gc_rows(wb.id)
    seen = []

    class Recorder(FakeChat):
        def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
            seen.append(kw)
            return super().chat(messages, json_schema=json_schema, schema_name=schema_name, **kw)

    A.run_agent(wb.id, sheet="General Civil", client=Recorder(door_reply), max_calls=1)
    # default: a ceiling sized to the call's columns (a real 61-column reply used 1,671 tokens - close to radon's
    # 2,048 default cap, so the provider default is not relied on)
    assert len(seen) == 1 and seen[0]["max_tokens"] >= 400
    A.run_agent(wb.id, sheet="General Civil", client=Recorder(door_reply), max_calls=1, cfg={"agent_max_tokens": 1500})
    assert seen[-1] == {"max_tokens": 1500}
    # a reply without any usable decision (cut off / not JSON) counts as failed and is not cached
    out = A.run_agent(wb.id, sheet="General Civil", client=FakeChat({"columns": []}), max_calls=1)
    assert out["failed"] == 1 and out["decided"] == {}
    out2 = A.run_agent(wb.id, sheet="General Civil", client=FakeChat({"columns": []}), max_calls=1)
    assert out2["cache_hits"] == 0 and out2["calls"] == 1


def compact_reply(messages):
    """The compact reply format of prompt v3: c / a (y|n|u) / p / r."""
    asked = _asked(messages)
    return {"columns": [{"c": letter, "a": "n" if label == "SUBSTATION" else "y", "p": 0.9,
                         **({"r": "no doors there"} if label == "SUBSTATION" else {})}
                        for letter, label in asked.items()]}


def test_wide_rows_are_split_and_compact_replies_parsed():
    wb = stored("civil", "split")
    approve(wb)
    gc = _gc_rows(wb.id)
    n_rows = len({r.source_row for r in gc.values() if A.of(r)["rule"] == A.AMBIGUOUS_RULE})
    fake = FakeChat(compact_reply)
    out = A.run_agent(wb.id, sheet="General Civil", client=fake, cfg={"agent_columns_per_call": 2})
    assert out["rows"] == n_rows and out["calls"] == len(fake.calls) > n_rows  # 4-5 columns -> 2-3 calls per row
    assert all(len(_asked(c)) <= 2 for c in fake.calls)
    after = _gc_rows(wb.id)
    assert not [r for r in after.values() if A.of(r)["rule"] == A.AMBIGUOUS_RULE]  # every chunk decided its columns
    e16 = A.of(after["E16"])
    assert e16["action"] == "not_applicable" and "no doors there" in e16["reason"] and e16["confidence"] == 0.9
    assert A.of(after["H16"])["action"] == "extract" and A.of(after["H16"])["reason"] == "applicable at GATE HOUSE"


def test_bulk_override_moves_every_review_cell_to_its_work_action():
    wb = stored("civil", "bulk")
    approve(wb)
    gc = _gc_rows(wb.id)
    for cell in ("H16", "E16"):
        A.override(gc[cell].id, "review", "agent unsure", actor="agent-sim")
    with pytest.raises(ValueError):
        A.bulk_override(wb.id, "review", "  ")
    out = A.bulk_override(wb.id, "review", "run the unsure cells: evidence decides", actor="eng")
    assert out["changed"] == 2 and sum(out["to"].values()) == 2
    after = _gc_rows(wb.id)
    assert all(A.run_action(after[c]) in A.WORK_ACTIONS and A.of(after[c])["previous"] == "review"
               for c in ("H16", "E16"))
