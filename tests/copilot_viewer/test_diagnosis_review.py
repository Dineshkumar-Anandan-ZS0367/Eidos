"""Diagnosis + review API: shapes, no_usable_evidence, 404 shape, approve / edit / flag / reject, 409 for a
disallowed decision, history / version, original AI value kept, dependents flagged (cross-sheet, transitive)."""

from __future__ import annotations

import uuid
from urllib.parse import quote

from sqlalchemy import select

GC = quote("General Civil")


def _diag(client, wid, sheet, cell):
    return client.get(f"/api/copilot/workbooks/{wid}/cells/{quote(sheet)}/{cell}/diagnosis")


def _review(client, wid, sheet, cell, **body):
    return client.post(f"/api/copilot/workbooks/{wid}/cells/{quote(sheet)}/{cell}/review", json=body)


def test_viewer_config_endpoint(client):
    from eidos.copilot.provenance import VIEWER_DEFAULTS

    cfg = client.get("/api/copilot/viewer/config").json()
    for k in ("status_groups", "status_styles", "fill_methods", "review_decisions", "dependent_style",
              "traceability_default", "page_size"):
        assert cfg[k] == VIEWER_DEFAULTS[k]
    assert cfg["status_styles"]["supported"]["bg"].startswith("#") and cfg["version"] >= 1


def test_diagnosis_shape(client, filled):
    r = _diag(client, filled.wid, "General Civil", "D4")
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) >= {"cell", "value", "original_ai_value", "fill_method", "fill_method_label", "status",
                      "status_label", "edited", "confidence", "reasoning", "evidence", "rejected_evidence",
                      "no_usable_evidence", "calculation", "validation", "model", "review", "allowed_decisions",
                      "history", "dependents", "precedents_changed", "provenance_id", "version"}
    c = d["cell"]
    assert c["sheet"] == "General Civil" and c["address"] == "D4" and c["field_name"] == "location_quantity"
    assert c["header"] == "ADMIN BLDG" and c["row_label"] == "PCC 1:4:8" and c["item_code"] == "4"
    assert c["unit_expected"] == "Cum" and c["parent_context"] == ["Civil works"]
    assert c["original_cell_value"] is None and c["original_formula"] is None
    assert d["value"] == {"value": 4, "unit": "Cum"} and d["fill_method"] == "extracted"
    assert d["fill_method_label"] == "Extracted" and d["status_label"] == "Evidence supported"
    assert d["edited"] is False and d["no_usable_evidence"] is False and d["calculation"] is None
    ev = d["evidence"][0]
    assert set(ev) >= {"evidence_id", "role", "document", "revision", "page_number", "printed_label", "region_id",
                       "bbox", "source_type", "excerpt", "retrieval_method", "score", "page_url", "crop_url",
                       "extracted"}
    assert ev["document"]["filename"] == "TANK-GA.pdf" and ev["printed_label"] == "Sheet 3 of 9"
    assert ev["crop_url"] and ev["page_url"] and "PCC 1:4:8" in ev["excerpt"]
    assert d["validation"]["checks"]["source_support"] == "passed" and isinstance(d["validation"]["issues"], list)
    assert d["model"]["model_name"] == "fake" and d["review"]["decision"] is None
    assert d["allowed_decisions"] == ["approve", "edit", "flag", "reject"]
    assert d["history"][0]["action"] == "ai_fill" and d["version"] == 1
    deps = {(x["sheet"], x["cell"]) for x in d["dependents"]}
    assert {("General Civil", "F4"), ("General Civil", "F9"), ("Summary", "B2"), ("Summary", "B3"),
            ("Summary", "B4")} == deps
    assert all(x["needs_recheck"] is False for x in d["dependents"])
    # cached by (provenance_id, version): a second call returns the same
    assert _diag(client, filled.wid, "General Civil", "D4").json() == d


def test_diagnosis_calculation_rejected_and_no_evidence(client, filled):
    e4 = _diag(client, filled.wid, "General Civil", "E4").json()
    assert e4["fill_method"] == "aggregated" and e4["calculation"]["operation"] == "sum"
    ids = {x["evidence_id"] for x in e4["evidence"]}
    assert all(i["evidence_id"] in ids for i in e4["calculation"]["inputs"])
    assert e4["validation"]["checks"]["arithmetic_check"] == "passed"
    d5 = _diag(client, filled.wid, "General Civil", "D5").json()
    assert len(d5["rejected_evidence"]) == 1 and d5["rejected_evidence"][0]["rejection_reasons"] == ["location_mismatch"]
    assert d5["rejected_evidence"][0]["role"] == "rejected"
    e5 = _diag(client, filled.wid, "General Civil", "E5").json()
    assert e5["value"] is None and e5["no_usable_evidence"] is True and e5["status"] == "not_found"
    assert e5["fill_method"] == "not_found" and e5["allowed_decisions"] == ["edit", "reject"]


def test_diagnosis_404_shape(client, filled):
    r = _diag(client, filled.wid, "General Civil", "B4")
    assert r.status_code == 404
    body = r.json()
    assert body["cell"]["sheet"] == "General Civil" and body["cell"]["address"] == "B4"
    assert body["original_cell_value"] == "PCC 1:4:8" and body["cell"]["original_cell_value"] == "PCC 1:4:8"
    f = _diag(client, filled.wid, "General Civil", "F9").json()
    assert f["cell"]["original_formula"] == "=SUM(F4:F8)"
    assert _diag(client, filled.wid, "Nope", "A1").status_code == 404
    assert _diag(client, str(uuid.uuid4()), "General Civil", "A1").status_code == 404
    assert _diag(client, "not-a-uuid", "General Civil", "A1").status_code == 422


def test_review_approve_flag_reject_and_409(client, filled):
    from eidos.db.models import AuditLog, HitlApproval
    from eidos.db.session import session_scope

    r = _review(client, filled.wid, "General Civil", "D4", decision="approve", comment="checked", actor="asha")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "approved" and d["version"] == 2 and d["review"]["decision"] == "approve"
    assert d["review"]["reviewer"] == "asha" and d["review"]["comment"] == "checked"
    assert [h["action"] for h in d["history"]] == ["ai_fill", "approve"] and d["history"][1]["version"] == 2
    assert d["allowed_decisions"] == ["edit", "flag", "reject"]
    r = _review(client, filled.wid, "General Civil", "D4", decision="flag", comment="check drawing rev")
    d = r.json()
    assert d["status"] == "needs_review" and d["version"] == 3 and d["review"]["decision"] == "flag"
    assert d["status_label"] == "Needs review"
    r = _review(client, filled.wid, "General Civil", "D4", decision="flag")
    assert r.status_code == 409 and r.json()["allowed_decisions"] == ["approve", "edit", "reject"]
    r = _review(client, filled.wid, "General Civil", "D4", decision="reject", comment="wrong area")
    assert r.json()["status"] == "rejected" and r.json()["version"] == 4
    # not_found: approve is not allowed (no value); edit without a value is invalid
    r = _review(client, filled.wid, "General Civil", "E5", decision="approve")
    assert r.status_code == 409 and "approve" not in r.json()["allowed_decisions"]
    assert _review(client, filled.wid, "General Civil", "E5", decision="edit").status_code == 422
    assert _review(client, filled.wid, "General Civil", "E5", decision="bogus").status_code == 422
    assert _review(client, filled.wid, "General Civil", "B4", decision="approve").status_code == 404
    with session_scope() as s:
        acts = [a.action for a in s.scalars(select(HitlApproval).where(HitlApproval.workbook_id == uuid.UUID(filled.wid))
                                            .order_by(HitlApproval.created_at))]
        assert acts == ["approve", "flag", "reject"]
        audit = [a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("copilot.answer_%"))
                                             .order_by(AuditLog.at.desc()).limit(3))]
        assert set(audit) == {"copilot.answer_approve", "copilot.answer_flag", "copilot.answer_reject"}


def test_review_edit_keeps_ai_value_and_flags_dependents(client, filled):
    r = _review(client, filled.wid, "General Civil", "D4", decision="edit", value="12", unit="Cum",
                comment="site measurement")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["value"] == {"value": 12, "unit": "Cum"} and d["original_ai_value"] == {"value": 4, "unit": "Cum"}
    assert d["edited"] is True and d["fill_method"] == "manual" and d["ai_fill_method"] == "extracted"
    assert d["status"] == "approved" and d["version"] == 2 and d["history"][-1]["action"] == "edit"
    flagged = {(x["sheet"], x["cell"]) for x in d["dependents_flagged"]}
    assert flagged == {("General Civil", "F4"), ("General Civil", "F9"), ("Summary", "B2"), ("Summary", "B3"),
                       ("Summary", "B4")}  # same sheet, transitive (F9 via F4) and cross-sheet (B4 via B2)
    by = {(x["sheet"], x["cell"]): x for x in d["dependents"]}
    assert by[("General Civil", "F4")]["provenance_id"] and by[("Summary", "B4")]["provenance_id"] is None
    f4 = _diag(client, filled.wid, "General Civil", "F4").json()
    assert f4["precedents_changed"] is True and f4["version"] == 2
    assert f4["history"][-1]["action"] == "precedent_changed" and "D4" in f4["history"][-1]["comment"]
    # the summary cell C2 is not a dependent of D4
    c2 = _diag(client, filled.wid, "Summary", "C2").json()
    assert c2["precedents_changed"] is False
    # approving the dependent clears its recheck flag
    r = _review(client, filled.wid, "General Civil", "F4", decision="approve")
    assert r.json()["precedents_changed"] is False
    # the legacy answer endpoints stay in sync with the provenance row
    aid = d["answer_id"]
    client.post(f"/api/copilot/answers/{aid}/reject", json={"note": "via answers api"})
    d2 = _diag(client, filled.wid, "General Civil", "D4").json()
    assert d2["status"] == "rejected" and d2["version"] == 3 and d2["review"]["comment"] == "via answers api"
    assert d2["original_ai_value"] == {"value": 4, "unit": "Cum"}


def test_bulk_approve_syncs_provenance(client, filled):
    r = client.post(f"/api/copilot/workbooks/{filled.wid}/answers/approve-bulk", json={"statuses": ["supported"]})
    assert r.status_code == 200 and r.json()["approved"] >= 2
    d = _diag(client, filled.wid, "Summary", "C2").json()
    assert d["status"] == "approved" and d["review"]["decision"] == "approve" and d["version"] == 2
