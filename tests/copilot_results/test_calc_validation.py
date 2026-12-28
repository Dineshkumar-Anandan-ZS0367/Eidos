"""calc.compute + validation.validate: direct, corroborated, aggregated with dedupe, calculated with units, not_found
never 0, conflicts, unit / location / revision / quantity / evidence checks, inch-mm consistency, confidence."""

from __future__ import annotations

import uuid

import pytest

from eidos.copilot import calc, validation
from eidos.copilot.contracts import AdjudicationResult, EngineeringRequirementModel, EvidenceItem, QueryPlan


def R(desc="PVC Door", unit="Nos", label="ADMIN BLDG", kind="location", attrs=None) -> EngineeringRequirementModel:
    return EngineeringRequirementModel(
        id=str(uuid.uuid4()), workbook_id=str(uuid.uuid4()), sheet_name="S", source_row=8,
        source_cells={"target": "D8"}, discipline="civil", item_code="3", description_raw=desc,
        description_normalized=desc.lower(), unit_raw=unit, unit_normalized=None,
        dimension={"kind": kind, "label": label, "column": "D"} if label else {}, attributes=attrs or {},
        target={"field": "quantity", "cell": "D8", "writable": True})


def E(value=None, unit=None, *, loc=None, key=None, method="lexical", page=True, revision=None, doc="D-1",
      score=0.8) -> EvidenceItem:
    key = key or uuid.uuid4().hex
    return EvidenceItem(ref_kind="object", ref_id=str(uuid.uuid5(uuid.NAMESPACE_URL, key)) if page else None,
                        document_version_id=str(uuid.uuid5(uuid.NAMESPACE_URL, "doc" + doc)) if page else None,
                        doc_number=doc, revision=revision, page_id=str(uuid.uuid4()) if page else None,
                        page_number=1, source_text=f"{value} {unit}", retrieval_method=method, score=score,
                        extracted={"value": value, "unit": unit, **({"location": loc} if loc else {})})


def A(req, cands, **kw) -> AdjudicationResult:
    return AdjudicationResult(requirement_id=req.id, candidates=cands, **kw)


def run(req, cands, plan=None, **kw):
    ans = calc.compute(req, A(req, cands, **kw))
    return ans, validation.validate(req, ans, plan)


# ---------------------------------------------------------------------------------------------- calc
def test_direct_single_value_supported():
    req = R()
    ev = E(12, "Nos", loc="ADMIN BLDG")
    ans, v = run(req, [{"value": 12, "unit": "Nos", "evidence": [ev], "basis": "direct_extraction"}])
    assert ans.basis == "direct_extraction" and ans.value == {"value": 12, "unit": "Nos"}
    assert v.status == "supported"
    assert v.validation["unit_valid"] is True and v.validation["location_valid"] is True
    assert v.validation["evidence_sufficient"] is True and v.validation["quantity_valid"] is True
    assert 0 < v.confidence <= 1 and round(v.confidence, 2) == v.confidence


def test_direct_corroborated_merges_and_converts_units():
    req = R("Cable", unit="m", label=None)
    e1, e2 = E(2500, "mm", doc="A"), E(2.5, "m", doc="B")
    ans, v = run(req, [{"value": "2,500", "unit": "mm", "evidence": [e1]},
                       {"value": 2.5, "unit": "m", "evidence": [e2]}])
    assert ans.value == {"value": 2.5, "unit": "m"}
    assert len(ans.evidence) == 2 and ans.validation["calc"]["corroborating_sources"] == 2
    assert v.status == "supported"
    one = validation.validate(req, calc.compute(req, A(req, [{"value": 2.5, "unit": "m", "evidence": [e2]}])))
    assert v.confidence > one.confidence  # an independent second document adds a (bounded) bonus


def test_direct_different_values_is_conflict_never_silently_picked():
    req = R()
    ans, v = run(req, [{"value": 10, "unit": "Nos", "evidence": [E(10, "Nos")]},
                       {"value": 14, "unit": "Nos", "evidence": [E(14, "Nos")]}])
    assert ans.value is None
    assert {a["value"] for a in ans.validation["calc"]["alternatives"]} == {10, 14}
    assert v.status == "conflict" and v.confidence <= 0.3


def test_aggregated_sums_distinct_records_and_drops_duplicates():
    req = R("Radar level transmitter", unit="Nos", label=None)
    a, b = E(3, "Nos", key="t1"), E(2, "Nos", key="t2")
    dup = E(3, "Nos", key="t1-again", method="visual")
    cands = [{"value": 3, "unit": "Nos", "tag": "LT-101", "evidence": [a], "basis": "aggregated"},
             {"value": 2, "unit": "Nos", "tag": "LT-102", "evidence": [b], "basis": "aggregated"},
             {"value": 3, "unit": "Nos", "tag": "lt-101", "evidence": [dup], "basis": "aggregated"}]
    ans, v = run(req, cands)
    assert ans.basis == "aggregated" and ans.value == {"value": 5, "unit": "Nos"}
    calc_ = ans.calculation
    assert calc_["operation"] == "sum" and len(calc_["inputs"]) == 2 and calc_["duplicates_dropped"] == 1
    for inp in calc_["inputs"]:
        assert ans.evidence[inp["evidence_index"]].role == "calc_input"
    assert len(ans.evidence) == 3  # the duplicate's evidence is kept, never thrown away
    assert v.status == "calculated" and v.validation["evidence_sufficient"] is True


def test_aggregated_dedupe_by_evidence_reference_when_no_key():
    req = R("Gasket", unit="Nos", label=None)
    same = E(4, "Nos", key="row-9")
    ans, _ = run(req, [{"value": 4, "unit": "Nos", "evidence": [same], "basis": "aggregated"},
                       {"value": 4, "unit": "Nos", "evidence": [same], "basis": "aggregated"},
                       {"value": 6, "unit": "Nos", "evidence": [E(6, "Nos")], "basis": "aggregated"}])
    assert ans.value["value"] == 10 and ans.calculation["duplicates_dropped"] == 1


def test_aggregated_duplicate_with_different_value_is_conflict():
    req = R("Flange", unit="Nos", label=None)
    _ans, v = run(req, [{"value": 4, "unit": "Nos", "row": 9, "evidence": [E(4, "Nos")], "basis": "aggregated"},
                       {"value": 5, "unit": "Nos", "row": 9, "evidence": [E(5, "Nos")], "basis": "aggregated"}])
    assert v.status == "conflict"


def test_calculated_count_times_unit_weight_with_unit_conversion():
    req = R("Shell plate weight", unit="MT", label=None)
    n, w = E(12, "Nos", key="n"), E(250, "kg/nos", key="w")
    cand = {"basis": "calculated", "operation": "product", "unit": "kg", "value": 3000,
            "inputs": [{"value": 12, "unit": "Nos", "label": "plates", "evidence": [n]},
                       {"value": 250, "unit": "kg/nos", "label": "unit weight", "evidence": [w]}]}
    ans, v = run(req, [cand])
    assert ans.basis == "calculated"
    assert ans.value["value"] == 3 and ans.value["unit"] in ("MT", "t")
    assert ans.calculation["formula"] == "x1 x x2"
    assert [i["evidence_index"] is not None for i in ans.calculation["inputs"]] == [True, True]
    assert v.status == "calculated" and v.validation["evidence_sufficient"] is True


def test_calculated_length_conversion_and_area_product():
    req = R("Cable length", unit="m", label=None)
    ans, _ = run(req, [{"basis": "calculated", "operation": "convert",
                        "inputs": [{"value": 2500, "unit": "mm", "evidence": [E(2500, "mm")]}]}])
    assert ans.value == {"value": 2.5, "unit": "m"}
    req2 = R("Slab area", unit="Sq.m", label=None)
    ans2, _ = run(req2, [{"basis": "calculated", "operation": "product", "unit": "m2",
                          "inputs": [{"value": 4, "unit": "m", "evidence": [E(4, "m")]},
                                     {"value": 2500, "unit": "mm", "evidence": [E(2500, "mm")]}]}])
    assert ans2.value["value"] == pytest.approx(10) and ans2.value["unit"] in ("Sq.m", "m2")


def test_calculated_never_across_incompatible_dimensions():
    req = R("Steel", unit="MT", label=None)
    ans, v = run(req, [{"basis": "calculated", "operation": "sum", "unit": "MT",
                        "inputs": [{"value": 2, "unit": "MT", "evidence": [E(2, "MT")]},
                                   {"value": 3, "unit": "Nos", "evidence": [E(3, "Nos")]}]}])
    assert ans.value is None and ans.basis == "not_found"
    assert v.status == "needs_review"
    assert any("cannot convert" in e["message"] for e in ans.validation["calc"]["errors"])


def test_unevidenced_calc_input_needs_review():
    req = R("Plates", unit="Nos", label=None)
    ans, v = run(req, [{"basis": "calculated", "operation": "sum",
                        "inputs": [{"value": 2, "unit": "Nos", "evidence": [E(2, "Nos")]},
                                   {"value": 3, "unit": "Nos"}]}])
    assert ans.value["value"] == 5
    assert v.status == "needs_review" and v.validation["evidence_sufficient"] is False


@pytest.mark.parametrize("cands", [[], [{"value": None, "evidence": []}], [{"value": "", "unit": "Nos"}]])
def test_not_found_is_never_zero(cands):
    req = R()
    ans, v = run(req, cands, insufficient=True)
    assert ans.value is None and ans.basis == "not_found"
    assert v.status == "not_found" and v.confidence is None
    assert calc.parse_number("") is None and calc.parse_number(None) is None and calc.parse_number(0) == 0


def test_explicit_zero_is_a_result():
    req = R()
    _, v = run(req, [{"value": 0, "unit": "Nos", "evidence": [E(0, "Nos", loc="ADMIN BLDG")]}])
    assert v.value == {"value": 0, "unit": "Nos"} and v.status == "supported"


# ---------------------------------------------------------------------------------------------- validation
def test_unit_mismatch_needs_review():
    req = R("Reinforcement steel", unit="MT")
    _, v = run(req, [{"value": 12, "unit": "Nos", "evidence": [E(12, "Nos", loc="ADMIN BLDG")]}])
    assert v.validation["unit_valid"] is False and v.status == "needs_review"


def test_location_mismatch_and_alias_match():
    req = R()
    _, v = run(req, [{"value": 4, "unit": "Nos", "evidence": [E(4, "Nos", loc="GATE HOUSE")]}])
    assert v.validation["location_valid"] is False and v.status == "needs_review"
    plan = QueryPlan(requirement_id=req.id, plan_key="k", intent="count", normalized_description="d",
                     sub_questions=[], expected_fields=[], strategy=["lexical"],
                     location_constraints={"label": "ADMIN BLDG", "aliases": ["Administration Building"]})
    _, v2 = run(req, [{"value": 4, "unit": "Nos", "evidence": [E(4, "Nos", loc="Administration Building")]}], plan)
    assert v2.validation["location_valid"] is True and v2.status == "supported"
    _, v3 = run(req, [{"value": 4, "unit": "Nos", "evidence": [E(4, "Nos")]}])  # no location on the source
    assert v3.validation["location_valid"] is None
    assert v3.confidence < v2.confidence  # an unverified check lowers confidence


def test_revision_match():
    req = R("Stud bolt", unit="Nos", label="R-1", kind="revision")
    _, ok = run(req, [{"value": 59, "unit": "Nos", "evidence": [E(59, "Nos", revision="Rev 1")]}])
    _, bad = run(req, [{"value": 59, "unit": "Nos", "evidence": [E(59, "Nos", revision="R0")]}])
    assert ok.validation["revision_valid"] is True and ok.status == "supported"
    assert bad.validation["revision_valid"] is False and bad.status == "needs_review"


@pytest.mark.parametrize("value,ok", [(2.5, False), (-1, False), (5_000_000, False), (3, True)])
def test_quantity_sanity_for_counts(value, ok):
    req = R()
    _, v = run(req, [{"value": value, "unit": "Nos", "evidence": [E(value, "Nos", loc="ADMIN BLDG")]}])
    assert v.validation["quantity_valid"] is ok
    assert (v.status == "supported") is ok


def test_evidence_without_usable_source_needs_review():
    req = R()
    _, v = run(req, [{"value": 3, "unit": "Nos", "evidence": [E(3, "Nos", page=False)]}])
    assert v.validation["evidence_sufficient"] is False and v.status == "needs_review"


def test_inch_mm_inconsistency_flagged():
    bad = R("WN flange", unit="Nos", label=None, attrs={"size_inch": '20"', "size_mm": "450"})
    good = R("WN flange", unit="Nos", label=None, attrs={"size_inch": '1 1/2"', "size_mm": "40"})
    _, v = run(bad, [{"value": 4, "unit": "Nos", "evidence": [E(4, "Nos")]}])
    assert v.validation["attributes_consistent"] is False and v.status == "needs_review"
    assert any("450" in i["message"] for i in v.validation["issues"])
    _, v2 = run(good, [{"value": 4, "unit": "Nos", "evidence": [E(4, "Nos")]}])
    assert v2.validation["attributes_consistent"] is True and v2.status == "supported"
    _, nf = run(bad, [])
    assert nf.status == "not_found" and nf.validation["attributes_consistent"] is False


def test_adjudication_conflicts_mark_conflict():
    req = R()
    ev = E(3, "Nos", loc="ADMIN BLDG")
    ans, v = run(req, [{"value": 3, "unit": "Nos", "evidence": [ev]}],
                 conflicts=[{"kind": "tag", "message": "two schedules disagree", "evidence": [E(5, "Nos")]}])
    assert v.status == "conflict"
    assert any(e.role == "conflict" for e in ans.evidence)


def test_policy_from_db_overrides_defaults():
    from eidos.copilot.calc import load_policy

    p = load_policy("copilot_validation_policy")
    assert p["_version"] >= 1 and p["integer_dimensions"] == ["count"] and len(p["_hash"]) == 16


def test_components_from_one_bom_chunk_sum_by_printed_line():
    """Three courses printed in one evidence chunk (12336.86 printed twice) sum to the stated total."""
    from eidos.copilot import calc
    from eidos.copilot.contracts import AdjudicationResult, EngineeringRequirementModel, EvidenceItem

    text = "COURSE 1 WEIGHT 16368.51 KG COURSE 2 WEIGHT 12336.86 KG COURSE 3 WEIGHT 12336.86 KG"
    ev = EvidenceItem(ref_kind="object", ref_id="11111111-1111-1111-1111-111111111111", document_version_id="v",
                      page_id="p", page_number=1, source_text=text).model_dump()
    req = EngineeringRequirementModel(id="r", workbook_id="w", sheet_name="S", source_row=3, source_cells={},
                                      discipline=None, item_code=None, description_raw="SHELL PLATES",
                                      description_normalized=None, unit_raw="kg", unit_normalized="kg",
                                      target={"field": "q", "cell": "C3", "writable": True})
    cand = {"value": 41042.23, "unit": "kg", "basis": "aggregated", "evidence": [ev], "notes": "",
            "components": [{"value": 16368.51, "unit": "kg", "handle": "E1", "evidence_index": 0},
                           {"value": 12336.86, "unit": "kg", "handle": "E1", "evidence_index": 0},
                           {"value": 12336.86, "unit": "kg", "handle": "E1", "evidence_index": 0}]}
    a = calc.compute(req, AdjudicationResult(requirement_id="r", candidates=[cand]))
    assert a.value["value"] == 41042.23 and a.calculation["duplicates_dropped"] == 0
