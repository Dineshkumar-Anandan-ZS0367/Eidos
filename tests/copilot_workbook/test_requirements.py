"""Normalization: counts, stable ids, idempotency, existing-value preservation, context, attributes."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from eidos.copilot.requirements import list_requirements, normalize, requirement_counts
from eidos.copilot.workbook import schema_agent as sa
from eidos.db.models import EngineeringRequirement
from eidos.db.session import session_scope
from eidos.ids import stable_id


def _approve(wb, edit=None):
    prop = sa.propose_schema(wb.id, use_llm=False)
    if edit:
        prop = edit(prop.model_copy(deep=True))
    sa.approve_schema(wb.id, prop, "test", None)


def _by_cell(reqs, sheet):
    return {r.target["cell"]: r for r in reqs if r.sheet_name == sheet}


def test_civil_location_matrix_requirements(stored):
    wb = stored("civil")
    _approve(wb)
    reqs = normalize(wb.id)
    gc = _by_cell(reqs, "General Civil")
    assert len(gc) == 7 * 5
    g14 = gc["G14"]
    assert g14.status == "skipped_existing" and g14.existing.kind == "formula"
    assert g14.existing.formula == "=94+75+102" and g14.target["writable"] is False
    assert g14.dimension == {"kind": "location", "label": "WARE HOUSE", "column": "G"}
    assert g14.unit_raw == "MT" and g14.unit_normalized == "t"
    assert g14.parent_context == ["Reinforcement HYSD Fe500 TMT bars"] and g14.item_code == "b"
    assert g14.source_cells == {"description": "B14", "unit": "C14", "serial": "A14", "dimension_header": "G4",
                                "target": "G14"}
    assert g14.id == str(stable_id("requirement", str(wb.id), "General Civil", "G14"))
    assert all(r.existing is None and r.status == "pending" and r.target["writable"]
               for c, r in gc.items() if c != "G14")  # a blank is pending, never 0
    # merged two-row items: target on the anchor row; unit from the second merged row
    assert gc["D16"].unit_raw == "Nos." and gc["D18"].unit_raw == "Nos." and gc["D18"].source_cells["unit"] == "C19"
    assert gc["D10"].parent_context == ["EARTHWORK", ("Excavation in all kinds of soil for foundations, complete as "
                                                     "specified")]
    assert gc["D18"].parent_context == ["Doors"]
    gi = _by_cell(reqs, "GI")
    assert len(gi) == 4 * 4 and "G6" not in gi and "H8" not in gi  # unlabelled G and the SUM total are no targets
    assert gi["C6"].unit_raw is None and "no_unit" in gi["C6"].attributes["flags"]
    assert gi["C8"].unit_normalized == "m"


def test_idempotent_upsert_and_progressed_status(stored):
    wb = stored("instrumentation")
    _approve(wb)
    first = normalize(wb.id)
    ids = sorted(r.id for r in first)
    progressed = next(r.id for r in first if r.status == "pending")
    with session_scope() as s:
        s.get(EngineeringRequirement, uuid.UUID(progressed)).status = "answered"
    second = normalize(wb.id)
    assert sorted(r.id for r in second) == ids
    assert next(r for r in second if r.id == progressed).status == "answered"
    with session_scope() as s:
        n = s.scalar(select(func.count()).select_from(EngineeringRequirement).where(
            EngineeringRequirement.workbook_id == wb.id))
        assert n == len(ids) == 8
        assert s.get(EngineeringRequirement, uuid.UUID(progressed)).status == "answered"
    counts = requirement_counts(wb.id)
    assert counts["total"] == 8 and counts["by_status"].get("skipped_existing") == 2


def test_instrumentation_areas_remarks_and_parents(stored):
    wb = stored("instrumentation")
    _approve(wb)
    reqs = _by_cell(normalize(wb.id), "Instrumentation-BOQ_MTO")
    f11, g11 = reqs["F11"], reqs["G11"]
    assert f11.status == g11.status == "skipped_existing" and f11.existing.value == 1
    assert f11.dimension["label"] == "COT Area" and g11.dimension["label"] == "RT Area"
    assert "SKID" in f11.remarks and f11.source_cells["remarks"] == "H11"
    assert "loop-powered" in reqs["F12"].remarks and reqs["F12"].status == "pending"
    # the same item at 1.6 and under 1.14 TFMS: different rows, ids and parent context
    a, b = reqs["F6"], reqs["F8"]
    assert a.description_raw == b.description_raw and a.id != b.id
    assert a.parent_context == [] and b.parent_context == ["Tank Farm Management System"]
    assert a.item_code == "1.6" and b.item_code == "1.14.1"
    assert reqs["F11"].parent_context[:2] == ["ANALYZER CABINETS / SHELTER -", "DENSITY/VISCOSITY METERS"]


def test_electrical_same_description_two_parents_and_float_serials(stored):
    wb = stored("electrical")
    _approve(wb)
    reqs = _by_cell(normalize(wb.id), "Sheet1")
    assert len(reqs) == 8 and all(r.dimension["kind"] == "none" for r in reqs.values())
    out, ind = reqs["D17"], reqs["D19"]
    assert out.description_normalized == ind.description_normalized == "100 X 10 mm GI strip"
    assert out.parent_context[-1] == "Outdoor Area" and ind.parent_context[-1] == "Indoor Area"
    assert out.parent_context[0] == "Earthing"
    assert reqs["D21"].item_code == "2.10" and reqs["D15"].item_code == "2.1"
    assert reqs["D11"].parent_context == ["LCS", ("Supply of following type of Industrial / Flameproof local control "
                                                 "stations"), "Local control stations with start - stop push button"]
    assert reqs["D11"].unit_normalized == "nos" and reqs["D24"].unit_normalized == "m"


def test_piping_attributes_revisions_existing_and_flags(stored):
    wb = stored("piping")
    _approve(wb)
    reqs = _by_cell(normalize(wb.id), "COT")
    assert len(reqs) == 14
    m18 = reqs["M18"]
    assert m18.status == "skipped_existing" and m18.existing.kind == "formula" and m18.existing.formula == "=0+27"
    assert reqs["L17"].existing.value == 33 and reqs["L19"].status == "pending"
    assert reqs["L17"].dimension == {"kind": "revision", "label": "R-0", "column": "L"}
    assert reqs["M17"].dimension["label"] == "R-1"
    attrs = reqs["L17"].attributes
    assert attrs["material"] == "A 105" and attrs["pipe_class"] == "A1A" and attrs["size_inch"] == "3/4"
    assert attrs["size_mm"] == "20" and attrs["rating"] == "150#" and attrs["standard"] == "B 16.5"
    assert attrs["face_finish"] == "RF, 125AARH"
    assert any("size_mismatch" in f for f in reqs["L9"].attributes["flags"])
    assert reqs["L9"].remarks == "HOLD"
    assert not any(r.target["cell"].startswith("Q") for r in reqs.values())  # Delta formulas are never targets
    assert reqs["L17"].item_code == "9.1" and reqs["L17"].description_raw == "BLIND FLANGE"


def test_tank_comparison_and_weight_breakup(stored):
    wb = stored("tank")
    _approve(wb)
    reqs = normalize(wb.id)
    s1 = _by_cell(reqs, "Sheet1")
    assert len(s1) == 12 and sum(r.status == "skipped_existing" for r in s1.values()) == 10
    assert s1["E8"].status == "pending" and s1["C19"].status == "skipped_existing" and s1["E19"].status == "pending"
    assert s1["C5"].unit_raw == "kg" and s1["C5"].dimension["label"] == "BID"
    assert s1["C18"].parent_context == ["Surge Relief storage Tanks 16 M Dia x 11.25 M Height"]
    assert s1["C18"].description_raw == "Shell plates 12 thk x 16000 dia x 2090 ht"
    wt = _by_cell(reqs, "COT tank weight")
    assert sorted(wt) == ["C3", "C4", "C5"]
    assert wt["C3"].attributes["identifiers"] == ["020-T-1001 ~ 1012"]
    assert wt["C5"].attributes["identifiers"] == ["020-T-2001"]
    assert wt["C3"].unit_normalized == "kg" and wt["C3"].status == "pending"


def test_scope_change_marks_not_applicable(stored):
    wb = stored("civil")
    _approve(wb)
    before = normalize(wb.id)

    def drop_gate_house(p):
        for sh in p.sheets:
            sh.columns = [c.model_copy(update={"target": False}) if (sh.sheet_name, c.column) == (
                "General Civil", "H") else c for c in sh.columns]
        return p

    _approve(wb, drop_gate_house)
    after = normalize(wb.id)
    assert len(after) == len(before) - 7
    total, page = list_requirements(wb.id, status="not_applicable", limit=50)
    assert total == 7 and all(r.target["cell"].startswith("H") for r in page)


def test_list_requirements_paging_and_filters(stored):
    wb = stored("civil")
    _approve(wb)
    normalize(wb.id)
    total, page = list_requirements(wb.id, sheet="General Civil", limit=10, offset=0)
    assert total == 35 and len(page) == 10 and page[0].source_row == 7
    total, page = list_requirements(wb.id, status="skipped_existing")
    assert total == 1 and page[0].target["cell"] == "G14"
    total, _ = list_requirements(wb.id, status="pending,skipped_existing")
    assert total == 51


def test_normalize_requires_approved_schema(stored):
    wb = stored("electrical")
    with pytest.raises(LookupError):
        normalize(wb.id)


def test_unit_from_target_header_when_no_unit_column():
    from eidos.copilot import units

    assert units.unit_in_text("WEIGHT(kg)")[0] == "kg"
