"""Planner: identifier expansion, deterministic pre-extraction, plan cache (hit / miss / key sensitivity), LLM
merge guards and the deterministic fallback."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from eidos.copilot import adjudication, caches, investigate, location, planner, retrieval

SEED = Path(__file__).resolve().parents[2] / "config" / "seed" / "copilot" / "query.yaml"


def _llm_plan(**over):
    d = {"intent": "weight", "normalized_description": "shell plate weight", "sub_questions": ["find weight table"],
         "expected_fields": ["weight", "unit"], "identifiers": [], "strategy": ["identifier", "lexical", "text"],
         "validation_rules": ["unit_dimension_match"]}
    d.update(over)
    return d


# ---------------------------------------------------------------------------------------------- seed == code
def test_seed_yaml_matches_code_defaults():
    doc = yaml.safe_load(SEED.read_text())
    rs = {}
    for r in sorted(doc["rulesets"], key=lambda r: r["version"]):  # the latest version of each ruleset
        rs[r["ruleset_key"]] = r
    assert rs["copilot_planner_defaults"]["rules"][0]["then"] == planner.DEFAULTS
    rules = rs["copilot_retrieval_policy"]["rules"]
    settings = dict(rules[0]["then"])
    assert settings.pop("adjudication") == adjudication.DEFAULTS
    assert settings.pop("investigation") == investigate.DEFAULTS
    assert settings.pop("location") == location.DEFAULTS
    code = {k: v for k, v in retrieval.DEFAULT_RULES[0]["then"].items() if k != "location"}  # location.DEFAULTS
    assert settings == code
    assert rules[1:] == retrieval.DEFAULT_RULES[1:]
    keys = {p["prompt_key"] for p in doc["prompts"]}
    assert keys == {"copilot_query_planner", "copilot_evidence_adjudication", "copilot_vlm_investigation"}


# ---------------------------------------------------------------------------------------------- identifiers
def test_identifier_range_expansion():
    ids, notes, _ = planner.expand_ranges("SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1012)", planner.DEFAULTS)
    assert ids == [f"020-T-{n}" for n in range(1001, 1013)]
    assert notes[0]["expanded"] and notes[0]["count"] == 12
    ids, _, _ = planner.expand_ranges("TANK 020-T-0998 ~ 020-T-1001", planner.DEFAULTS)
    assert ids == ["020-T-0998", "020-T-0999", "020-T-1000", "020-T-1001"]
    ids, _, _ = planner.expand_ranges("020-T-1001 ~ 05", planner.DEFAULTS)  # short end replaces trailing digits
    assert ids == [f"020-T-{n}" for n in range(1001, 1006)]
    ids, notes, _ = planner.expand_ranges("020-T-1001 ~ 1999", planner.DEFAULTS)  # unbounded: end points only
    assert ids == ["020-T-1001", "020-T-1999"] and notes[0]["expanded"] is False


def test_deterministic_extraction(db, req_factory):
    req = req_factory(description_raw="SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1003) ref 81-PT-2001",
                      unit_raw="kg", dimension={"kind": "tank", "label": "COT"},
                      attributes={"pipe_class": "A1A", "rating": None})
    p = planner.deterministic_plan(req, planner.DEFAULTS)
    assert p.identifiers[:3] == ["020-T-1001", "020-T-1002", "020-T-1003"]
    assert "81-PT-2001" in p.identifiers
    assert p.intent == "weight" and p.unit_constraints["dimension"] == "mass"
    assert p.attribute_constraints == {"pipe_class": {"value": "A1A", "source": "schema", "strict": True}}
    assert p.strategy[0] == "identifier" and "structured" in p.strategy
    assert p.location_constraints["label"] == "COT"
    pipe = req_factory(description_raw='ELBOW 90 LR 2" 150# BW', unit_raw="Nos")
    attrs = planner.deterministic_plan(pipe, planner.DEFAULTS).attribute_constraints
    assert attrs["size_inch"]["value"] == "2" and attrs["rating"]["value"] == "150"
    assert attrs["size_inch"]["strict"] is False  # description-derived constraints are soft by default


# ---------------------------------------------------------------------------------------------- cache
def test_plan_cache_hit_miss_and_reuse_across_requirements(db, req_factory, fake_chat):
    client = fake_chat(default=_llm_plan())
    r1 = req_factory(description_raw="Shell plates weight copq-cache-1", unit_raw="kg",
                     dimension={"kind": "tank", "label": "COT"}, existing={"value": 430, "kind": "value"})
    p1 = planner.plan(r1, client=client)
    assert len(client.calls) == 1 and p1.versions["cache"] == "miss" and p1.versions["planner"] == "llm"
    p1b = planner.plan(r1, client=client)
    assert len(client.calls) == 1 and p1b.versions["cache"] == "hit" and p1b.plan_key == p1.plan_key
    # another workbook's row with the same normalized inputs reuses the decomposition, under its own id
    r2 = req_factory(description_raw="  SHELL plates weight   copq-cache-1 ", unit_raw="KG",
                     dimension={"kind": "tank", "label": "cot"})
    p2 = planner.plan(r2, client=client)
    assert len(client.calls) == 1 and p2.plan_key == p1.plan_key and p2.requirement_id == r2.id
    # the cached plan never carries a quantity (the requirement's existing 430 is not in it)
    row = caches.plan_row(p1.plan_key)
    body = json.dumps(row["plan"])
    assert "430" not in body and "requirement_id" not in row["plan"] and row["hits"] >= 2


def test_plan_key_sensitivity(db, req_factory, fake_chat):
    client = fake_chat(default=_llm_plan())
    base = {"description_raw": "PVC doors copq-key", "unit_raw": "Nos", "dimension": {"kind": "location",
                                                                                   "label": "ADMIN BLDG"}}
    k0 = planner.plan(req_factory(**base), client=client).plan_key
    variants = [
        {"dimension": {"kind": "location", "label": "WARE HOUSE"}},  # same description, other location
        {"attributes": {"material": "PVC", "size": "900x2100"}},
        {"unit_raw": "Sq.m"},
        {"parent_context": ["Doors", "Outdoor"]},
        {"discipline": "civil"},
        {"remarks": "excluding fire doors"},
    ]
    keys = {k0}
    for v in variants:
        k = planner.plan(req_factory(**{**base, **v}), client=client).plan_key
        assert k not in keys, v
        keys.add(k)
    for vers in ({"model": "other-model"}, {"prompt": 99}, {"ontology": "2/1"}, {"schema": 2}):
        k = planner.plan(req_factory(**base), client=client, versions=vers).plan_key
        assert k not in keys, vers
        keys.add(k)
    # every new key is a fresh plan (no quantity reuse) - except another location of the same description: its plan
    # key differs, but the model decomposition is shared (location slot, Phase 4), so it costs no model call
    assert len(client.calls) == 1 + (len(variants) - 1) + 4


def test_llm_output_is_guarded(db, req_factory, fake_chat):
    client = fake_chat([_llm_plan(identifiers=["020-T-1001", "999-X-0001"], intent="count",
                                  attribute_constraints={"material": "SS316", "rating": "150"},
                                  location_aliases=["ADMINISTRATION BUILDING"], doc_hints=["schedule"],
                                  strategy=["visual", "bogus"])])
    req = req_factory(description_raw="Weight of tank 020-T-1001 copq-guard 150# ", unit_raw="MT",
                      dimension={"kind": "location", "label": "ADMIN BLDG"})
    p = planner.plan(req, client=client, use_cache=False)
    assert "999-X-0001" not in p.identifiers and "020-T-1001" in p.identifiers  # invented ids dropped
    assert p.intent == "weight"  # the unit dimension decides
    assert "material" not in p.attribute_constraints  # not stated in the requirement
    assert p.attribute_constraints["rating"]["value"] == "150"
    assert "ADMINISTRATION BUILDING" in p.location_constraints["aliases"]
    assert p.location_constraints["doc_hints"] == ["schedule"]
    assert p.strategy[0] == "identifier" and "bogus" not in p.strategy and "lexical" in p.strategy
    # the model saw only the requirement fields
    sent = client.calls[0]["messages"][1]["content"]
    assert "workbook_id" not in sent and req.workbook_id not in sent and "D10" not in sent


def test_planner_fallback_when_llm_fails(db, req_factory, fake_chat):
    req = req_factory(description_raw="Earthing strip copq-fallback 020-T-1001 ~ 1002", unit_raw="Mtr")
    for bad in (RuntimeError("model down"), "not json at all"):
        p = planner.plan(req, client=fake_chat([bad]))
        assert p.versions["planner"] == "deterministic_fallback"
        assert p.identifiers == ["020-T-1001", "020-T-1002"] and p.intent == "length"
        assert caches.plan_row(p.plan_key) is None  # fallback plans are not cached
