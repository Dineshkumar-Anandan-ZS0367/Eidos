"""Fill-time provenance: one CellProvenance row per persisted answer (incl. not_found), AnswerEvidence.details,
normalized calculation / validation / model, deterministic arithmetic check, re-run versioning, ruleset defaults."""

from __future__ import annotations

import uuid

import yaml
from sqlalchemy import select


def _prov(wid, sheet, cell):
    from eidos.copilot import provenance
    from eidos.db.session import session_scope

    with session_scope() as s:
        row = provenance.get_row(s, wid, sheet, cell)
        assert row is not None, f"no provenance for {sheet}!{cell}"
        s.expunge(row)
        return row


def test_ruleset_seed_equals_code_defaults(cop_p_db):
    from cop_p_synth import SEED_ROOT

    from eidos.copilot import provenance

    doc = yaml.safe_load((SEED_ROOT / "copilot" / "viewer.yaml").read_text())
    rs = next(r for r in doc["rulesets"] if r["ruleset_key"] == "copilot_viewer")
    assert rs["rules"][0]["then"] == provenance.VIEWER_DEFAULTS
    cfg = provenance.viewer_config()
    assert cfg["_version"] >= 1  # read from the seeded DB ruleset
    assert {k: v for k, v in cfg.items() if not k.startswith("_")} == provenance.VIEWER_DEFAULTS


def test_provenance_for_every_persisted_answer(filled):
    from eidos.db.models import AnswerEvidence, CellProvenance
    from eidos.db.session import session_scope
    from eidos.ids import stable_id

    with session_scope() as s:
        rows = list(s.scalars(select(CellProvenance).where(CellProvenance.workbook_id == uuid.UUID(filled.wid))))
        assert {(r.sheet_name, r.cell_address) for r in rows} == {
            ("General Civil", c) for c in ("D4", "E4", "D5", "E5", "F4")} | {("Summary", "C2")}
        for r in rows:
            assert r.id == stable_id("cell_provenance", filled.wid, r.sheet_name, r.cell_address)
            assert r.version == 1 and r.history[0]["action"] == "ai_fill" and r.history[0]["version"] == 1
            assert r.review == {} and r.needs_recheck is False and r.answer_id is not None
            assert set(r.validation) >= {"unit_check", "source_support", "arithmetic_check", "location_check",
                                         "revision_check", "quantity_check", "conflict_check", "issues"}
            assert all(r.validation[k] in ("passed", "failed", "not_applicable")
                       for k in r.validation if k != "issues")
            ev = {str(e.id): e for e in s.scalars(select(AnswerEvidence)
                                                  .where(AnswerEvidence.answer_id == r.answer_id))}
            assert set(r.evidence_ids) <= set(ev)
            assert all(ev[i].role != "rejected" for i in r.evidence_ids)
    d4 = _prov(filled.wid, "General Civil", "D4")
    assert d4.value == {"value": 4, "unit": "Cum"} and d4.original_ai_value == d4.value
    assert d4.fill_method == "extracted" and d4.status == "supported" and d4.field_name == "location_quantity"
    assert d4.validation["source_support"] == "passed" and d4.validation["location_check"] == "passed"
    assert d4.validation["arithmetic_check"] == "not_applicable" and d4.validation["conflict_check"] == "passed"
    assert d4.model["model_name"] == "fake" and "run_id" in d4.model
    e5 = _prov(filled.wid, "General Civil", "E5")
    assert e5.value is None and e5.original_ai_value is None  # never 0
    assert e5.fill_method == "not_found" and e5.status == "not_found" and e5.evidence_ids == []
    e4 = _prov(filled.wid, "General Civil", "E4")
    assert e4.fill_method == "aggregated" and e4.status == "calculated" and e4.value["value"] == 7
    calc = e4.calculation
    assert calc["operation"] == "sum" and calc["expression"] == "x1 + x2"
    assert [x["name"] for x in calc["inputs"]] == ["x1", "x2"] and [x["value"] for x in calc["inputs"]] == [3, 4]
    assert all(x["evidence_id"] in e4.evidence_ids for x in calc["inputs"])
    assert calc["result"]["value"] == 7 and calc["display"].endswith("= 7 Cum")
    assert e4.validation["arithmetic_check"] == "passed"


def test_evidence_details_filled(filled):
    from eidos.db.models import AnswerEvidence
    from eidos.db.session import session_scope

    d4 = _prov(filled.wid, "General Civil", "D4")
    with session_scope() as s:
        e = s.get(AnswerEvidence, uuid.UUID(d4.evidence_ids[0]))
        d = e.details
        assert d["document"]["filename"] == "TANK-GA.pdf" and d["document"]["title"] == "Tank GA"
        assert d["document"]["doc_number"] == "020-T-1001" and d["document"]["version_id"] == str(e.document_version_id)
        assert d["page_url"] == f"/api/pages/{e.page_id}/image"
        assert d["crop_url"].startswith(f"/api/pages/{e.page_id}/crop?x0=0.1")
        assert d["locator"]["printed_label"] == "Sheet 3 of 9" and d["locator"]["page_number"] == 3
        assert d["locator"]["region_id"] == str(e.region_id) and d["locator"]["bbox"] == e.bbox
        assert d["extracted"]["value"] == 4 and d["rejection_reasons"] == [] and d["raw_ids"] == {}
        d5 = _prov(filled.wid, "General Civil", "D5")
        rej = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == d5.answer_id,
                                                          AnswerEvidence.role == "rejected")))
        assert len(rej) == 1 and rej[0].details["rejection_reasons"] == ["location_mismatch"]
        assert str(rej[0].id) not in d5.evidence_ids


def test_rerun_bumps_version_and_keeps_history(filled):
    from cop_p_synth import run_req

    run_req(filled.reqs["D4"], force=True, investigate=False)
    d4 = _prov(filled.wid, "General Civil", "D4")
    assert d4.version == 2 and [h["action"] for h in d4.history] == ["ai_fill", "ai_fill"]
    assert [h["version"] for h in d4.history] == [1, 2]
    assert d4.original_ai_value == {"value": 4, "unit": "Cum"} and d4.history[1]["answer_id"] == str(d4.answer_id)


def test_arithmetic_check_recomputes():
    from eidos.copilot.calc import arithmetic_check

    agg = {"operation": "sum", "formula": "x1 + x2",
           "inputs": [{"value": 3, "unit": "Nos", "converted_value": 3}, {"value": 4, "unit": "Nos",
                                                                         "converted_value": 4}],
           "result": {"value": 7, "unit": "Nos"}}
    assert arithmetic_check(agg)["status"] == "passed"
    bad = {**agg, "result": {"value": 8, "unit": "Nos"}}
    out = arithmetic_check(bad)
    assert out["status"] == "failed" and out["recomputed"] == 7
    mixed = {"operation": "sum", "inputs": [{"value": 1500, "unit": "mm", "converted_value": 1.5},
                                            {"value": 2, "unit": "m", "converted_value": 2}],
             "result": {"value": 3.5, "unit": "m"}}
    assert arithmetic_check(mixed)["status"] == "passed"
    prod = {"operation": "product", "formula": "x1 x x2", "output_unit": "m2",
            "inputs": [{"value": 4, "unit": "m"}, {"value": 2500, "unit": "mm"}], "result": {"value": 10, "unit": "m2"}}
    assert arithmetic_check(prod)["status"] == "passed"
    assert arithmetic_check({**prod, "result": {"value": 11, "unit": "m2"}})["status"] == "failed"
    assert arithmetic_check(None)["status"] == "not_applicable"
    assert arithmetic_check({"operation": "sum", "inputs": []})["status"] == "not_applicable"


def test_calc_compute_and_validate_set_arithmetic(cop_p_db):
    from eidos.copilot import calc, validation
    from eidos.copilot.contracts import AdjudicationResult, EngineeringRequirementModel, EvidenceItem

    req = EngineeringRequirementModel(id=str(uuid.uuid4()), workbook_id=str(uuid.uuid4()), sheet_name="S",
                                      source_row=4, source_cells={}, discipline="civil", item_code="1",
                                      description_raw="slab area", description_normalized=None, unit_raw="m2",
                                      unit_normalized=None, target={"field": "quantity", "cell": "D4"})
    ev = [EvidenceItem(ref_kind="object", ref_id=str(uuid.uuid4()), document_version_id=str(uuid.uuid4()),
                       page_id=str(uuid.uuid4()), page_number=1, source_text=t, retrieval_method="lexical")
          for t in ("length 4 m", "width 2500 mm")]
    adj = AdjudicationResult(requirement_id=req.id, candidates=[{
        "basis": "calculated", "operation": "product", "unit": "m2",
        "inputs": [{"value": 4, "unit": "m", "evidence": [ev[0]]}, {"value": 2500, "unit": "mm", "evidence": [ev[1]]}]}])
    ans = calc.compute(req, adj)
    assert ans.value == {"value": 10, "unit": "m2"} and ans.validation["arithmetic_check"] == "passed"
    tampered = ans.model_copy(update={"calculation": {**ans.calculation, "result": {"value": 12, "unit": "m2"}},
                                      "value": {"value": 12, "unit": "m2"}})
    out = validation.validate(req, tampered)
    assert out.validation["arithmetic_check"] == "failed" and out.status == "needs_review"
    assert any(i["check"] == "arithmetic_check" for i in out.validation["issues"])
    ok = validation.validate(req, ans)
    assert ok.validation["arithmetic_check"] == "passed" and ok.status == "calculated"


def test_fill_method_mapping_from_ruleset(cop_p_db):
    from eidos.copilot.provenance import fill_method

    assert fill_method(basis="direct_extraction", status="supported", has_value=True) == "extracted"
    assert fill_method(basis="aggregated", status="calculated", has_value=True) == "aggregated"
    assert fill_method(basis="calculated", status="calculated", has_value=True) == "calculated"
    assert fill_method(basis="direct_extraction", status="needs_review", has_value=True, inferred=True) == "inferred"
    # the VLM step merely running does not make a text-stated value inferred; vision evidence does
    assert fill_method(basis="direct_extraction", status="supported", has_value=True, investigated=True) == "extracted"
    assert fill_method(basis="direct_extraction", status="supported", has_value=True, investigated=True,
                       vision_evidence=True) == "inferred"
    assert fill_method(basis="not_found", status="not_found", has_value=False) == "not_found"
    assert fill_method(basis="direct_extraction", status="conflict", has_value=False) == "not_found"
    assert fill_method(basis=None, status="needs_review", has_value=False) == "not_found"


def test_evidence_details_spreadsheet_locator_and_raw_ids(cop_p_db):
    from eidos.copilot.contracts import EvidenceItem
    from eidos.copilot.provenance import evidence_details
    from eidos.db.session import session_scope

    e = EvidenceItem(ref_kind="cell", ref_id="xlsx:MTO!B12", document_version_id=None, page_id=None,
                     page_number=None, source_type="spreadsheet", source_text="B12 = 40",
                     extracted={"value": 40, "unit": "Nos", "sheet": "MTO", "row": 12,
                                "rejection_reasons": ["unit_mismatch"]})
    with session_scope() as s:
        (d,) = evidence_details(s, [e])
    assert d["locator"]["sheet"] == "MTO" and d["locator"]["row"] == 12
    assert d["raw_ids"] == {"ref_id": "xlsx:MTO!B12"} and d["page_url"] is None and d["crop_url"] is None
    assert d["rejection_reasons"] == ["unit_mismatch"] and d["document"]["filename"] is None
