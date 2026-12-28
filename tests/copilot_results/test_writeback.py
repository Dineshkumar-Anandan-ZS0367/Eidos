"""Write-back integrity on a synthetic workbook with merged cells, formulas, #REF!, existing values and dates:
zero-answer round trip is identical; only approved empty target cells change; Evidence sheet + comments; draft
export; integrity check catches a change; evidence report."""

from __future__ import annotations

import json
import uuid

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from eidos.copilot import answers, graph, report, writeback
from eidos.db.models import EngineeringAnswer, EngineeringRequirement, Workbook
from eidos.db.session import session_scope


def _original(wid: str):
    with session_scope() as s:
        return writeback.original_path(s.get(Workbook, uuid.UUID(wid)))


def _cells(path) -> dict:
    wb = load_workbook(path, data_only=False)
    out = {}
    for ws in wb.worksheets:
        for cell in ws._cells.values():
            out[(ws.title, cell.coordinate)] = writeback._cell_norm(cell.value)
        out[(ws.title, "__merged__")] = sorted(str(m) for m in ws.merged_cells.ranges)
    return out


def _answer_id(rid: str) -> str:
    with session_scope() as s:
        return str(s.scalar(select(EngineeringAnswer.id).where(EngineeringAnswer.requirement_id == uuid.UUID(rid),
                                                               EngineeringAnswer.superseded.is_(False))))


def _persist(rid: str, value=3, unit="Cum") -> str:
    from eidos.copilot.contracts import EngineeringAnswerModel, EvidenceItem

    ev = EvidenceItem(ref_kind="object", ref_id=str(uuid.uuid4()), document_version_id=str(uuid.uuid4()),
                      doc_number="DOC-9", revision="2", page_id=str(uuid.uuid4()), page_number=4,
                      region_id=str(uuid.uuid4()), bbox={"x0": 0.1, "y0": 0.1, "x1": 0.2, "y1": 0.2},
                      retrieval_method="lexical", source_text="x")
    return answers.persist(EngineeringAnswerModel(requirement_id=rid, value={"value": value, "unit": unit},
                                                  status="supported", basis="direct_extraction", evidence=[ev],
                                                  validation={"computed_status": "supported"}))


def test_round_trip_with_zero_answers_is_identical(workbook, h):
    wid = workbook()
    h.standard_reqs(wid)
    res = writeback.export_detail(wid, approved_only=True)
    assert res["written"] == [] and res["mismatches"] == []
    orig, out = _cells(_original(wid)), _cells(res["path"])
    out_wo_ev = {k: v for k, v in out.items() if k[0] != res["evidence_sheet"]}
    assert out_wo_ev == orig
    wb = load_workbook(res["path"])
    assert wb.sheetnames == ["General Civil", "GI", "Sheet1"]  # evidence goes to the companion file
    assert load_workbook(res["evidence_file"]).sheetnames == ["Copilot Evidence"]
    assert wb["General Civil"]["E7"].value == "=94+75+102+82+77" and wb["Sheet1"]["K23"].value == "=J23*#REF!"
    assert wb["General Civil"]["F9"].value == "#REF!"


def test_only_approved_empty_targets_change(workbook, h):
    wid = workbook()
    reqs = h.standard_reqs(wid)
    for cell in ("D5", "E5", "F5", "D6", "E8", "D10", "GI!C5"):
        graph.run_requirement(reqs[cell], [])
    # protected targets with (wrongly) approved answers: existing formula, existing value, #REF!, merged child,
    # formula total column
    protected = {
        "E7": reqs["E7"], "D8": reqs["D8"],
        "F9": h.make_req(wid, "General Civil", 9, "F9", "Earth work", "Cum", "GATE HOUSE"),
        "D11": h.make_req(wid, "General Civil", 11, "D11", "Flooring two-row item", "Sqm", "ADMIN BLDG"),
        "G5": h.make_req(wid, "General Civil", 5, "G5", "PCC total", "Cum", None),
    }
    for rid in protected.values():
        _persist(rid)
        answers.approve(_answer_id(rid), actor="eng")
    for cell in ("D5", "D6", "D10", "GI!C5"):
        answers.approve(_answer_id(reqs[cell]), actor="eng")
    answers.correct(_answer_id(reqs["E8"]), {"value": 9, "unit": "Nos"}, actor="eng", note="site count")
    answers.reject(_answer_id(reqs["F5"]), actor="eng")  # E5 stays supported (not approved)

    res = writeback.export_detail(wid, approved_only=True)
    written = {(w["sheet"], w["cell"]): w["value"] for w in res["written"]}
    assert written == {("General Civil", "D5"): 5, ("General Civil", "D6"): 6, ("General Civil", "D10"): 10,
                       ("GI", "C5"): 5, ("General Civil", "E8"): 9}
    reasons = {s["cell"]: s["reason"] for s in res["skipped"]}
    assert reasons == {"E7": "existing value kept", "D8": "existing value kept", "F9": "error value kept",
                       "D11": "covered cell of a merged range", "G5": "formula kept"}

    orig, out = _cells(_original(wid)), _cells(res["path"])
    changed = {k for k in set(orig) | set(out)
               if k[0] not in (res["evidence_sheet"], res["traceability_sheet"]) and orig.get(k) != out.get(k)}
    assert changed == set(written)
    wb = load_workbook(res["path"])
    gc = wb["General Civil"]
    assert gc["E7"].value == "=94+75+102+82+77" and gc["D8"].value == 12 and gc["G5"].value == "=SUM(D5:F5)"
    assert gc["E5"].value is None and gc["F5"].value is None
    assert gc["D5"].comment is None  # approved export = surgical patch: no comments / colours added to the original
    assert gc["D5"].fill.fill_type in (None, "none")

    ev = load_workbook(res["evidence_file"])["Copilot Evidence"]
    header = [c.value for c in ev[1]]
    assert header == writeback.EVIDENCE_COLUMNS
    rows = [dict(zip(header, [c.value for c in r], strict=True)) for r in ev.iter_rows(min_row=2)]
    by_cell = {(r["Sheet"], r["Cell"]): r for r in rows}
    d5 = by_cell[("General Civil", "D5")]
    assert d5["Written"] == "yes" and d5["Value"] == 5 and d5["Status"] == "approved"
    assert "020-T-1001" in d5["Sources"] and "p.3" in d5["Sources"] and "lexical" in d5["Retrieval methods"]
    assert d5["Approval"].startswith("approve by eng")
    assert by_cell[("General Civil", "E5")]["Written"] == "no" and by_cell[("General Civil", "E5")]["Note"] == \
        "not approved"
    assert by_cell[("General Civil", "F9")]["Note"] == "error value kept"

    with session_scope() as s:
        assert s.get(Workbook, uuid.UUID(wid)).status == "exported"
    # the original file is untouched
    assert _cells(_original(wid)) == orig


def test_draft_export_writes_unapproved_with_status_fill(workbook, h):
    wid = workbook()
    reqs = h.standard_reqs(wid)
    for cell in ("D5", "E5", "D6"):
        graph.run_requirement(reqs[cell], [])
    answers.approve(_answer_id(reqs["D5"]))
    answers.reject(_answer_id(reqs["D6"]))
    res = writeback.export_detail(wid, approved_only=False)
    assert res["filename"].endswith("_copilot_draft.xlsx")
    written = {w["cell"]: w["status"] for w in res["written"]}
    assert written == {"D5": "approved", "E5": "supported"}  # rejected never written
    gc = load_workbook(res["path"])["General Civil"]
    assert gc["E5"].value == 5 and gc["E5"].fill.fill_type == "solid"
    assert gc["E5"].fill.start_color.rgb.endswith("DDEBF7")
    approved = writeback.export_detail(wid, approved_only=True)
    assert approved["filename"].endswith("_copilot.xlsx") and approved["path"] != res["path"]


def test_integrity_check_detects_changes(workbook, h, tmp_path):
    wid = workbook()
    src = _original(wid)
    bad = tmp_path / "bad.xlsx"
    wb = load_workbook(src)
    wb["General Civil"]["E7"] = 430  # a formula replaced by its value
    wb["General Civil"]["H20"] = "stray"
    wb["General Civil"].unmerge_cells("D10:D11")
    wb.save(bad)
    mism = writeback.integrity_check(src, bad, set(), [])
    kinds = {(m["kind"], m.get("cell")) for m in mism}
    assert ("cell", "E7") in kinds and ("cell", "H20") in kinds and ("merged", None) in kinds
    assert writeback.integrity_check(src, src, set(), []) == []


def test_export_fails_when_integrity_breaks(workbook, h, monkeypatch):
    wid = workbook()
    reqs = h.standard_reqs(wid)
    graph.run_requirement(reqs["D5"], [])
    answers.approve(_answer_id(reqs["D5"]))
    monkeypatch.setattr(writeback, "integrity_check",
                        lambda *a, **k: [{"kind": "cell", "sheet": "General Civil", "cell": "A1"}])
    with pytest.raises(writeback.ExportIntegrityError) as ei:
        writeback.export_detail(wid)
    assert ei.value.mismatches


def test_evidence_report(workbook, h):
    wid = workbook()
    reqs = h.standard_reqs(wid)
    for cell in ("D5", "E5", "D6"):
        graph.run_requirement(reqs[cell], [])
    p = report.evidence_report(wid)
    data = json.loads(p.read_text())
    assert data["summary"]["by_sheet"]["General Civil"]["supported"] == 3
    assert data["summary"]["by_sheet"]["General Civil"]["skipped_existing"] == 2
    c = next(x for x in data["cells"] if x["cell"] == "D5")
    assert c["evidence"][0]["crop_url"].startswith("/api/pages/") and "/crop?" in c["evidence"][0]["crop_url"]
    assert c["evidence"][0]["image_url"].endswith("/image")
    md, html = p.with_suffix(".md").read_text(), p.with_suffix(".html").read_text()
    assert "| General Civil |" in md and "/api/pages/" in md
    assert "<table>" in html and "/api/pages/" in html
    with session_scope() as s:
        n = s.query(EngineeringRequirement).filter(EngineeringRequirement.workbook_id == uuid.UUID(wid)).count()
    assert data["summary"]["total"] == n
