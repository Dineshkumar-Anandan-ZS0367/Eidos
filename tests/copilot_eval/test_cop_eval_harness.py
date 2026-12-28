"""Phase 7: evaluation harness (eidos.copilot.evaluation) on synthetic answers + keys, key formats, the DB loader
and the `eidos copilot-eval` CLI."""

from __future__ import annotations

import json
import uuid

import pytest


def _cell(row, col, *, value=None, unit="Nos", status="not_found", spec=None, basis=None, ev=None, sheet="S",
          domain="civil", req_status="answered", app=None, calculated=False, answered=True):
    from eidos.copilot.status import spec_status

    ans = {"status": status, "value": {"value": value, "unit": unit} if value is not None else None,
           "validation": {}} if answered else None
    req = {"status": req_status, "attributes": {"_applicability": app} if app else {}}
    return {"requirement_id": str(uuid.uuid4()), "sheet": sheet, "cell": f"{col}{row}", "row": row,
            "columns": [f"LOC-{col}", col], "discipline": domain, "domain": domain, "req_status": req_status,
            "unit_expected": unit, "existing": None, "applicability": app,
            "answer_id": str(uuid.uuid4()) if answered else None, "status": status if answered else None,
            "spec_status": spec or spec_status(ans, req), "value": value, "unit": unit if value is not None else None,
            "basis": basis, "confidence": None, "calculated": calculated, "cited_only": False,
            "evidence": ev if ev is not None else ({"support": 1} if value is not None else {}),
            "arithmetic_check": None}


def _key(status, row, col, expected=None, tolerance=None, unit=None, sheet="S", domain=None, cell=None):
    from eidos.copilot.evaluation import KeyCell

    return KeyCell(status=status, sheet=sheet, cell=cell, row=row, column=col, expected=expected,
                   tolerance=tolerance, unit=unit, domain=domain)


def test_metrics_on_synthetic_answers():
    from eidos.copilot.evaluation import evaluate

    cells = [
        _cell(1, "D", value=4, status="supported"),                                  # value exact
        _cell(2, "D", value=10.3, status="calculated", basis="calculated", calculated=True),  # within 5 %
        _cell(3, "D", value=7, status="supported"),                                  # wrong
        _cell(4, "D"),                                                               # missed (NOT_FOUND)
        _cell(5, "D", value=2, status="needs_review"),                               # unsupported
        _cell(6, "D"),                                                               # correct abstention
        _cell(7, "D"),                                                               # correct abstention
        _cell(8, "D", status="conflict"),                                            # abstained (no value)
        _cell(9, "D", value=0, status="supported"),                                  # NA filled with 0: ok
        _cell(10, "D", value=3, status="supported"),                                 # NA filled
        _cell(11, "D", req_status="skipped_existing", answered=False),               # existing preserved
        _cell(12, "D", value=5, status="supported"),                                 # existing overwritten
        _cell(13, "D", value=1, status="supported", ev={"rejected": 2}),             # outside the key, untraced
    ]
    key = [_key("value", 1, "LOC-D", 4), _key("value", 2, "LOC-D", 10, "5%"), _key("value", 3, "LOC-D", 9),
           _key("value", 4, "LOC-D", 6), _key("not_in_evidence", 5, "LOC-D"), _key("not_in_evidence", 6, "LOC-D"),
           _key("not_in_evidence", 7, "LOC-D"), _key("not_in_evidence", 8, "D"), _key("not_applicable", 9, "D"),
           _key("not_applicable", 10, "D"), _key("existing", 11, "D", 6), _key("existing", 12, "D", 6),
           _key("value", 99, "D", 1, domain="civil")]  # unmatched: its domain comes from the key
    res = evaluate(key, cells)
    m = res["domains"]["civil"]
    assert m["key_cells"] == 13 and m["matched"] == 12 and m["unmatched"] == 1
    assert m["value"] == {"cells": 4, "exact": 1, "within_tolerance": 1, "wrong": 1, "missed": 1,
                          "recall": 0.5, "precision": 0.6667}
    # correct (tolerance): rows 1, 2, 6, 7, 8, 9, 11 = 7 of 12; exact drops row 2
    assert m["cell_accuracy_tolerance"] == round(7 / 12, 4) and m["cell_accuracy_exact"] == round(6 / 12, 4)
    assert m["unsupported_answers"] == 1 and m["unsupported_answer_rate"] == 0.25
    # NOT_FOUND: rows 4, 6, 7 (row 8 is CONFLICTING_EVIDENCE) -> precision 2/3, recall 2/4
    assert m["not_found"] == {"predicted": 3, "true_positive": 2, "precision": 0.6667, "recall": 0.5}
    assert m["existing_preservation"] == 0.5 and m["not_applicable_filled"] == 1
    assert m["calculation_accuracy"] == 1.0 and m["calculation_cells"] == 1
    assert m["applicability"] is None
    assert m["traceability_completeness"] == round(7 / 8, 4)  # 8 cells with a value (0 included), row 13 untraced
    assert m["human_review_rate"] == round(2 / 12, 4)  # row 5 needs_review + row 8 conflict, of 12 answered
    out = {r["key"]["row"]: r["outcome"] for r in res["cells"]}
    assert out[3] == "wrong" and out[5] == "unsupported" and out[12] == "overwritten" and out[99] == "unmatched"


def test_units_tolerance_and_per_domain_split():
    from eidos.copilot.evaluation import evaluate

    cells = [_cell(1, "C", value=77, unit="t", status="supported", domain="tank"),
             _cell(2, "C", value=123000, unit="kg", status="supported", domain="tank"),
             _cell(1, "F", value=31, status="calculated", basis="aggregated", domain="instrumentation", sheet="I")]
    key = [_key("value", 1, "C", 77000, unit="kg"), _key("not_in_evidence", 2, "C", unit="kg"),
           _key("value", 1, "F", 31, sheet="I")]
    res = evaluate(key, cells)
    assert set(res["domains"]) == {"tank", "instrumentation"}  # never one overall number
    t = res["domains"]["tank"]
    assert t["value"]["exact"] == 1 and t["unit_accuracy"] == 1.0 and t["unsupported_answer_rate"] == 1.0
    i = res["domains"]["instrumentation"]
    assert i["value"]["exact"] == 1 and i["calculation_accuracy"] == 1.0
    # --domain puts every key cell into one domain
    assert set(evaluate(key, cells, domain="mixed")["domains"]) == {"mixed"}
    # a value in an incompatible unit is not a match and fails the unit check
    bad = [_cell(1, "C", value=77, unit="m", status="supported", domain="tank")]
    r = evaluate([_key("value", 1, "C", 77000, unit="kg")], bad)["domains"]["tank"]
    assert r["value"]["wrong"] == 1 and r["unit_accuracy"] == 0.0


def test_applicability_precision_recall():
    from eidos.copilot.evaluation import evaluate

    na = {"action": "not_applicable", "reason": "no doors"}
    ex = {"action": "extract", "reason": "building"}
    cells = [_cell(1, "D", app=na, req_status="not_applicable", answered=False),
             _cell(2, "D", app=na, req_status="not_applicable", answered=False),
             _cell(3, "D", app=ex), _cell(4, "D", app=ex)]
    key = [_key("not_applicable", 1, "D"), _key("not_in_evidence", 2, "D"), _key("not_applicable", 3, "D"),
           _key("not_in_evidence", 4, "D")]
    m = evaluate(key, cells)["domains"]["civil"]
    assert m["applicability"] == {"evaluated": 4, "predicted_not_applicable": 2, "precision": 0.5, "recall": 0.5}
    assert m["workbook"]["spec_status"]["NOT_APPLICABLE"] == 2


def test_key_formats(tmp_path):
    from openpyxl import Workbook

    from eidos.copilot.evaluation import KeyError_, load_key

    csv_p = tmp_path / "k.csv"
    csv_p.write_text("sheet,cell,row,column,description,expected,status,tolerance,unit,pages,basis\n"
                     "General Civil,O103,,,,4,value,,Nos.,3259,4 PD doors\n"
                     ",,10,GATE HOUSE,,,not in evidence,,Cub.m,,no structural drawings\n"
                     "General Civil,,92,GATE HOUSE,,,not_applicable,,Sq.m,,no cavity floor\n")
    k = load_key(csv_p, domain="civil")
    assert [x.status for x in k] == ["value", "not_in_evidence", "not_applicable"]
    assert k[0].expected == 4 and k[0].cell == "O103" and k[1].row == 10 and k[1].sheet is None
    assert all(x.domain == "civil" for x in k)
    y = tmp_path / "k.yaml"
    y.write_text("domain: tank\ncells:\n  - {sheet: T, cell: C4, expected: 685500, status: value, tolerance: 2%,"
                 " unit: kg}\n")
    ky = load_key(y)
    assert ky[0].domain == "tank" and ky[0].tolerance == "2%" and ky[0].expected == 685500
    wb = Workbook()
    ws = wb.active
    ws.title = "Answer key"
    ws.append(["Row", "SR", "Item", "Class", "Size (in)", "Size (mm)", "Rating/Sch", "Unit", "Remark", "R-0 in sheet",
               "R-1 in sheet", "Key R-0", "Key R-1", "Key status", "Basis", "Evidence pages", "Confidence"])
    ws.append([9, "1.1", "PIPE", "A1A", 0.5, 15, "SCH 160", "MTR", None, None, None, None, None, "not in evidence"])
    ws.append([272, "9.1", "BLIND FLANGE", "A1A", 0.75, 20, "150#", "NOS", None, 33, 56, 33, 56, "existing kept",
               "contractor value"])
    ws.append([301, "10.1", "SB (FIG 8) FLANGE", "A3K", 2, 50, "150#", "NOS", None, None, None, 13, 13,
               "value from evidence", "P&ID take-off", "7387 (3)", "high"])
    xp = tmp_path / "key.xlsx"
    wb.save(xp)
    kx = load_key(xp)
    assert len(kx) == 6 and {x.column for x in kx} == {"R-0", "R-1"} and all(x.domain == "piping" for x in kx)
    v = [x for x in kx if x.status == "value"]
    assert [x.expected for x in v] == [13, 13] and v[0].pages == "7387 (3)" and v[0].confidence == "high"
    assert [x.expected for x in kx if x.status == "existing"] == [33, 56]
    bad = tmp_path / "bad.csv"
    bad.write_text("cell,status\nA1,maybe\n")
    with pytest.raises(KeyError_):
        load_key(bad)
    bad.write_text("cell,status,expected\n,value,3\n")
    with pytest.raises(KeyError_):
        load_key(bad)


def test_repo_keys_parse():
    from pathlib import Path

    from eidos.copilot.evaluation import load_key

    keys = Path(__file__).resolve().parents[2] / "docs" / "Accuracy-Enrich" / "keys"
    for name, dom in (("instrumentation_key.csv", "instrumentation"), ("tank_key.csv", "tank"),
                      ("civil_key.csv", "civil")):
        k = load_key(keys / name, domain=None if dom != "civil" else "civil")
        assert k and all(x.status in ("value", "not_in_evidence", "not_applicable", "existing") for x in k)
        assert all(x.expected is not None for x in k if x.status == "value")
        assert {x.domain for x in k} == {dom}


# ---------------------------------------------------------------------------------------------- DB + CLI
@pytest.fixture
def stored_workbook():
    from eidos.db.models import AnswerEvidence, EngineeringAnswer, EngineeringRequirement, Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        wb = Workbook(filename=f"eval-{uuid.uuid4().hex[:6]}.xlsx", sha256="0" * 64, storage_uri="file://none",
                      sheets=[], status="answered")
        s.add(wb)
        s.flush()

        def req(row, col, status="answered", attrs=None):
            r = EngineeringRequirement(workbook_id=wb.id, sheet_name="General Civil", source_row=row,
                                       source_cells={}, discipline="civil", description_raw=f"item {row}",
                                       unit_raw="Nos.", unit_normalized="nos",
                                       dimension={"kind": "location", "label": "GATE HOUSE", "column": col},
                                       target={"cell": f"{col}{row}", "field": "location_quantity"},
                                       attributes=attrs or {}, status=status)
            s.add(r)
            s.flush()
            return r

        def ans(r, status, value=None, run=None, superseded=False, validation=None, evidence=True):
            a = EngineeringAnswer(requirement_id=r.id, status=status,
                                  value={"value": value, "unit": "nos"} if value is not None else None,
                                  basis="direct_extraction" if value is not None else "not_found",
                                  validation={**(validation or {}), **({"run_id": run} if run else {})},
                                  superseded=superseded)
            s.add(a)
            s.flush()
            if evidence and value is not None:
                s.add(AnswerEvidence(answer_id=a.id, page_number=3259, role="support", details={}))
            return a

        r1 = req(103, "O")
        ans(r1, "not_found", run="run-1", superseded=True)
        ans(r1, "supported", 4, run="run-2")
        r2 = req(10, "O")
        ans(r2, "needs_review", 12, run="run-2", evidence=False)
        req(92, "O", status="not_applicable",
                 attrs={"_applicability": {"action": "not_applicable", "reason": "no cavity floor"}})
        r4 = req(141, "O")
        ans(r4, "needs_review", run="run-2",
            validation={"calc": {"errors": [{"kind": "compute", "message": "dimension mismatch"}]}})
        wid = str(wb.id)
    yield wid
    from eidos.db.models import CellProvenance

    with session_scope() as s:
        s.query(CellProvenance).filter(CellProvenance.workbook_id == uuid.UUID(wid)).delete()
        for a in s.query(EngineeringAnswer).join(EngineeringRequirement).filter(
                EngineeringRequirement.workbook_id == uuid.UUID(wid)).all():
            s.query(AnswerEvidence).filter(AnswerEvidence.answer_id == a.id).delete()
            s.delete(a)
        s.query(EngineeringRequirement).filter(EngineeringRequirement.workbook_id == uuid.UUID(wid)).delete()
        s.query(Workbook).filter(Workbook.id == uuid.UUID(wid)).delete()


KEY_CSV = ("sheet,cell,row,column,description,expected,status,tolerance,unit,pages,basis\n"
           "General Civil,O103,103,GATE HOUSE,PVC doors,4,value,,Nos.,3259,4 PD\n"
           "General Civil,,10,GATE HOUSE,excavation,,not_in_evidence,,Cub.m,,no drawings\n"
           "General Civil,,92,GATE HOUSE,cavity floor,,not_applicable,,Sq.m,,none\n"
           "General Civil,O141,141,GATE HOUSE,roof sheets,,not_applicable,,Sq.m,,RCC roof\n")


def test_load_cells_and_evaluate_workbook(stored_workbook, tmp_path):
    from eidos.copilot.evaluation import evaluate_workbook, load_cells, report_markdown

    cells = {c["cell"]: c for c in load_cells(stored_workbook)}
    assert cells["O103"]["value"] == 4 and cells["O103"]["spec_status"] == "ANSWERED"
    assert cells["O103"]["evidence"] == {"support": 1}
    assert cells["O92"]["spec_status"] == "NOT_APPLICABLE" and cells["O92"]["answer_id"] is None
    assert cells["O141"]["spec_status"] == "CALCULATION_ERROR"
    assert "GATE HOUSE" in cells["O10"]["columns"] and cells["O10"]["domain"] == "civil"
    run1 = {c["cell"]: c for c in load_cells(stored_workbook, run_id="run-1")}
    assert run1["O103"]["value"] is None and run1["O103"]["spec_status"] == "NOT_FOUND"
    kp = tmp_path / "key.csv"
    kp.write_text(KEY_CSV)
    res = evaluate_workbook(stored_workbook, kp, domain="civil")
    m = res["domains"]["civil"]
    assert m["matched"] == 4 and m["value"]["exact"] == 1 and m["unsupported_answer_rate"] == 1.0
    assert m["applicability"]["precision"] == 1.0 and m["applicability"]["recall"] == 0.5
    assert m["traceability_completeness"] == 0.5  # O10's value has no evidence row
    assert m["human_review_rate"] == round(2 / 3, 4)  # O10 needs review, O141 calculation error
    md = report_markdown(res)
    assert "## civil" in md and "Unsupported-answer rate" in md and "unsupported" in md


def test_cli_copilot_eval(stored_workbook, tmp_path):
    from typer.testing import CliRunner

    from eidos.cli import app

    kp = tmp_path / "key.csv"
    kp.write_text(KEY_CSV)
    out, js = tmp_path / "r.md", tmp_path / "r.json"
    r = CliRunner().invoke(app, ["copilot-eval", stored_workbook, "--key", str(kp), "--domain", "civil",
                                 "--out", str(out), "--json", str(js)])
    assert r.exit_code == 0, r.output
    body = json.loads(r.output)
    assert body["key_cells"] == 4 and body["domains"]["civil"]["value"]["exact"] == 1
    assert out.read_text().startswith("# Copilot evaluation") and json.loads(js.read_text())["cells"]
    r = CliRunner().invoke(app, ["copilot-eval", stored_workbook, "--key", str(tmp_path / "missing.csv")])
    assert r.exit_code != 0


def test_spec_status_in_provenance_viewer_and_traceability(stored_workbook):
    from sqlalchemy import select

    from eidos.copilot import answers, provenance, viewer
    from eidos.copilot.contracts import EngineeringAnswerModel, EvidenceItem
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    with session_scope() as s:
        rid = s.scalar(select(EngineeringRequirement.id).where(
            EngineeringRequirement.workbook_id == uuid.UUID(stored_workbook), EngineeringRequirement.source_row == 141))
    ev = EvidenceItem(ref_kind="page", ref_id=None, document_version_id=None, page_id=None, page_number=3259,
                      role="calc_input")
    a = EngineeringAnswerModel(
        requirement_id=str(rid), value={"value": 9, "unit": "nos"}, status="needs_review", basis="calculated",
        evidence=[ev], validation={"arithmetic_check": "failed", "confidence_factors": {"evidence_completeness": 1.0,
                                                                                       "ambiguity": 0.5}})
    answers.persist(a)
    stats = viewer.spec_status_stats(stored_workbook)
    assert stats == {"General Civil": {"CALCULATION_ERROR": 1}}
    d = provenance.diagnosis(stored_workbook, "General Civil", "O141")
    assert d["spec_status"] == "CALCULATION_ERROR" and d["spec_status_label"] == "Calculation error"
    assert d["confidence_factors"]["evidence_completeness"] == 1.0 and "arithmetic_check failed" in \
        d["calculation_errors"]
    rows = provenance.traceability_rows(stored_workbook)
    assert len(rows) == 1 and rows[0][14] == "Calculation error" and rows[0][15] == "completeness 1.0; ambiguity 0.5"
