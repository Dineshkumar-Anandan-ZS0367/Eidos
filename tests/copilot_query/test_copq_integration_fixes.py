"""Regressions found in the end-to-end run: workbook metadata is not a constraint, area co-location, components
from one evidence item, unit from the target header."""

from __future__ import annotations

from eidos.copilot import adjudication, planner
from eidos.copilot.contracts import EngineeringRequirementModel, EvidenceItem, QueryPlan


def _req(**kw):
    base = {"id": "r1", "workbook_id": "00000000-0000-0000-0000-000000000001", "sheet_name": "S", "source_row": 3,
            "source_cells": {}, "discipline": None, "item_code": None, "description_raw": "PRESSURE TRANSMITTERS - x",
            "description_normalized": None, "unit_raw": "Nos.", "unit_normalized": "nos",
            "target": {"field": "q", "cell": "G3", "writable": True}}
    return EngineeringRequirementModel(**{**base, **kw})


def _plan(**kw):
    base = {"requirement_id": "r1", "plan_key": "k", "intent": "count", "normalized_description": "x",
            "sub_questions": [], "expected_fields": ["count"], "strategy": ["lexical"]}
    return QueryPlan(**{**base, **kw})


def test_metadata_attributes_are_not_constraints():
    req = _req(attributes={"identifiers": ["020-T-2001"], "flags": ["no_unit"], "material": "A 105"})
    cons = planner.attribute_constraints(req, {})
    assert "identifiers" not in cons and "flags" not in cons and cons["material"]["value"] == "A 105"


def test_area_colocation_rejects_sibling_area(monkeypatch):
    monkeypatch.setattr(adjudication, "_sibling_labels", lambda req: ["COT Area"])
    text = ("LT-2101 RECEIPT TANK LEVEL RADAR LEVEL INSTRUMENT RT AREA "
            "PT-1201 PUMP DISCHARGE PRESSURE PRESSURE TRANSMITTER COT AREA")
    ev = EvidenceItem(ref_kind="object", ref_id="o1", document_version_id="v", page_id="p", page_number=3,
                      source_text=text)
    cand = {"value": 1, "unit": "Nos", "evidence": [ev.model_dump()], "basis": "direct_extraction"}
    rt = _req(dimension={"kind": "area", "label": "RT Area", "column": "G"})
    keep, moved = adjudication.colocation_filter([cand], rt, _plan(location_constraints={"label": "RT Area"}), {})
    assert keep == [] and "location_mismatch" in moved[0]["reason"]
    cot = _req(dimension={"kind": "area", "label": "COT Area", "column": "F"})
    monkeypatch.setattr(adjudication, "_sibling_labels", lambda req: ["RT Area"])
    keep, moved = adjudication.colocation_filter([cand], cot, _plan(location_constraints={"label": "COT Area"}), {})
    assert len(keep) == 1 and moved == []


def test_components_from_one_evidence_item_by_printed_occurrence():
    text = "COURSE 1 WEIGHT 16368.51 KG COURSE 2 WEIGHT 12336.86 KG COURSE 3 WEIGHT 12336.86 KG"
    ev = EvidenceItem(ref_kind="object", ref_id="o1", document_version_id="v", page_id="p", page_number=1,
                      source_text=text)
    handles = {"E1": ev}
    req = _req(description_raw="SHELL PLATES", unit_raw="kg", unit_normalized="kg")
    plan = _plan(intent="weight", unit_constraints={"expected_unit": "kg"})
    ok = {"value": 41042.23, "unit": "kg", "basis": "aggregated", "evidence_handles": ["E1"],
          "components": [{"value": 16368.51, "handle": "E1"}, {"value": 12336.86, "handle": "E1"},
                         {"value": 12336.86, "handle": "E1"}]}
    valid, bad = adjudication.validate_candidates([ok], handles, req, plan, adjudication.adjudication_settings())
    assert len(valid) == 1 and not bad
    triple = {**ok, "value": 53379.09, "components": ok["components"] + [{"value": 12336.86, "handle": "E1"}]}
    valid, bad = adjudication.validate_candidates([triple], handles, req, plan, adjudication.adjudication_settings())
    assert not valid and "double_counted_handle" in bad[0]["reason"]


# ----------------------------------------------------------------------- Civil run: specification echo, unit, location
def _ev(text, **meta):
    return EvidenceItem(ref_kind="object", ref_id="o1", document_version_id="v", page_id="p", page_number=1,
                        source_text=text, extracted={"meta": meta} if meta else {})


def test_a_number_from_the_row_description_is_never_its_quantity():
    """"Providing and laying M 40 grade concrete" answered 40 m3 from a table of concrete grades."""
    cfg = adjudication.adjudication_settings()
    req = _req(description_raw="Providing and laying M 40 grade concrete with min cement content", unit_raw="Cub.m",
               unit_normalized="m3")
    plan = _plan(intent="volume", unit_constraints={"expected_unit": "m3"})
    handles = {"E1": _ev("TABLE 1 GRADES OF CONCRETE M 20 M 25 M 30 M 35 M 40 CEMENT 360 KG/M3")}
    valid, bad = adjudication.validate_candidates([{"value": 40, "evidence_handles": ["E1"]}], handles, req, plan, cfg)
    assert not valid and "row_specification" in bad[0]["reason"]
    # a quantity that is not a number of the description, stated with its unit, is kept
    handles = {"E1": _ev("RCC M 40 FOUNDATION QUANTITY 126.5 CUM")}
    valid, bad = adjudication.validate_candidates([{"value": 126.5, "evidence_handles": ["E1"]}], handles, req,
                                                  plan, cfg)
    assert len(valid) == 1 and not bad


def test_a_physical_quantity_needs_a_unit_in_its_evidence():
    cfg = adjudication.adjudication_settings()
    req = _req(description_raw="Hand railing with GI pipes", unit_raw="Rm", unit_normalized="m")
    plan = _plan(intent="length", unit_constraints={"expected_unit": "m"})
    no_unit = {"E1": _ev("HAND RAILING DETAIL SHEET 1161 REV 0")}
    valid, bad = adjudication.validate_candidates([{"value": 1161, "evidence_handles": ["E1"]}], no_unit, req, plan,
                                                  cfg)
    assert not valid and "no_unit_in_evidence" in bad[0]["reason"]
    stated = {"E1": _ev("TOTAL HAND RAILING LENGTH 1161 m")}
    valid, _ = adjudication.validate_candidates([{"value": 1161, "evidence_handles": ["E1"]}], stated, req, plan, cfg)
    assert len(valid) == 1
    # counts are not physical quantities: no unit needed
    cnt = _req(description_raw="Workstation chairs", unit_raw="Nos.", unit_normalized="nos")
    valid, _ = adjudication.validate_candidates([{"value": 3, "evidence_handles": ["E1"]}],
                                                {"E1": _ev("CHAIRS 3")}, cnt, _plan(), cfg)
    assert len(valid) == 1


def test_location_matrix_value_must_come_from_evidence_naming_the_location():
    cfg = adjudication.adjudication_settings()
    req = _req(dimension={"kind": "location", "label": "GATE HOUSE", "column": "O"})
    plan = _plan(location_constraints={"label": "GATE HOUSE", "aliases": ["SECURITY CABIN"]})
    general = {"value": 4, "evidence": [_ev("PVC DOORS SHALL BE OF SINTEX MAKE 4 NOS PER TOILET").model_dump()]}
    keep, moved = adjudication.location_mention_filter([general], req, plan, cfg)
    assert keep == [] and "location_not_named" in moved[0]["reason"]
    by_title = {"value": 4, "evidence": [_ev("PD PD PD PD", document_title="GROUND FLOOR PLAN OF GATE HOUSE")
                                         .model_dump()]}
    by_alias = {"value": 2, "evidence": [_ev("SECURITY CABIN TOILET: 2 WC").model_dump()]}
    keep, moved = adjudication.location_mention_filter([by_title, by_alias], req, plan, cfg)
    assert len(keep) == 2 and moved == []
    area = _req(dimension={"kind": "area", "label": "COT Area", "column": "F"})  # areas are not location matrices
    keep, _ = adjudication.location_mention_filter([general], area, _plan(), cfg)
    assert len(keep) == 1


def test_a_computed_result_that_echoes_the_description_is_withdrawn():
    from eidos.copilot import compute
    from eidos.copilot.contracts import EngineeringAnswerModel

    req = _req(description_raw="Pile Dia-750 with 25m to 28 m long pile below cutoff level", unit_raw="m",
               unit_normalized="m")
    echo = EngineeringAnswerModel(requirement_id="r1", value={"value": 25, "unit": "m"}, status="calculated",
                                  basis="calculated", calculation={"inputs": [{"value": 25}]})
    out = compute.reject_echo(echo, req)
    assert out.value is None and out.status == "not_found" and out.validation["withdrawn_value"]["value"] == 25
    real = echo.model_copy(update={"value": {"value": 1350.0, "unit": "m"}})
    assert compute.reject_echo(real, req).value == {"value": 1350.0, "unit": "m"}


def test_a_standard_hook_up_drawing_gives_no_project_quantity():
    """Gasket 3/4 in = 7 came from an EIL standard hook-up drawing: 7 per flow meter installation."""
    cfg = adjudication.adjudication_settings()
    req = _req(description_raw="GASKET", unit_raw="Nos.", unit_normalized="nos",
               attributes={"size_inch": "3/4", "pipe_class": "A1A"})
    std = {"E1": _ev("Page 8446. ENGINEERS INDIA LIMITED FLOW INSTRUMENT DP TYPE GAS SERVICE METER STANDARD No. "
                     "LIST OF ITEMS CODE DESCRIPTION SIZE QTY 62 GASKET FOR 3/4 FL 7 No")}
    valid, bad = adjudication.validate_candidates([{"value": 7, "evidence_handles": ["E1"]}], std, req, _plan(), cfg)
    assert not valid and "per_installation_document" in bad[0]["reason"]
    typ = {"E1": _ev("GASKET LIST 7 Nos", document_title="TYPICAL INSTALLATION OF PRESSURE GAUGE")}
    valid, bad = adjudication.validate_candidates([{"value": 7, "evidence_handles": ["E1"]}], typ, req, _plan(), cfg)
    assert not valid
    # a project BOM that only mentions a standard further down its body is not a standard drawing
    bom = {"E1": _ev("PROJECT MATERIAL TAKE-OFF COT AREA ISOMETRIC BOM ITEM 62 GASKET 3/4 IN 7 No " + "X " * 200
                     + "BOLTING AS PER STANDARD No. 7-44-0012")}
    valid, _ = adjudication.validate_candidates([{"value": 7, "evidence_handles": ["E1"]}], bom, req, _plan(), cfg)
    assert len(valid) == 1
