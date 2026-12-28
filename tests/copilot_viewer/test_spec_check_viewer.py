"""The specification check in the viewer and the export: row markers in the cell window, the status / findings
endpoints, and the added "Spec check" sheet (approved export keeps every other package part byte-identical)."""

from __future__ import annotations

import io
import zipfile
from urllib.parse import quote

from openpyxl import load_workbook

GC = quote("General Civil")


def _store_result(wid: str) -> None:
    from eidos.copilot import spec_check

    findings = [
        {"sheet": "General Civil", "row": 4, "item": "PCC 1:4:8", "class": "C1", "size": "1", "status": "ok",
         "checks": [{"check": "material", "workbook": "A", "spec": "A", "ok": True}], "spec": {"page": 3, "row": {}},
         "notes": []},
        {"sheet": "General Civil", "row": 5, "item": "RCC", "class": "C1", "size": "2", "status": "mismatch",
         "checks": [{"check": "schedule", "workbook": ["80S"], "spec": ["40S"], "ok": False}],
         "spec": {"page": 9, "row": {"Item": "PIPE"}}, "notes": ["row is on HOLD (attributes still checked)"]},
    ]
    spec_check._store(wid, spec_check.CHECK_KIND, "done",
                      {"summary": {"rows": 2, "status": {"ok": 1, "mismatch": 1}, "mismatch_checks": {"schedule": 1}},
                       "findings": findings})


def test_viewer_rows_status_and_findings(client, workbook):
    wid = workbook()
    r = client.get(f"/api/copilot/workbooks/{wid}/spec-check")
    assert r.status_code == 200 and r.json()["result"] is None and r.json()["mapping"] is None
    assert client.post(f"/api/copilot/workbooks/{wid}/spec-check/run").status_code == 409  # not approved yet
    _store_result(wid)
    j = client.get(f"/api/copilot/workbooks/{wid}/spec-check").json()
    assert j["result"]["summary"]["status"] == {"ok": 1, "mismatch": 1} and j["display"]["mismatch"]["label"]
    bad = client.get(f"/api/copilot/workbooks/{wid}/spec-check/findings", params={"status": "mismatch"}).json()
    assert len(bad) == 1 and bad[0]["finding"] == "schedule: workbook ['80S'] vs spec ['40S']"
    cells = client.get(f"/api/copilot/workbooks/{wid}/sheets/{GC}/cells", params={"r0": 1, "r1": 10}).json()
    rows = {x["row"]: x for x in cells["spec_rows"]}
    assert set(rows) == {4, 5} and rows[5]["status"] == "mismatch" and rows[5]["color"]
    assert rows[5]["spec_page"] == 9 and rows[5]["notes"] and rows[4]["checks_passed"] == ["material"]
    window = client.get(f"/api/copilot/workbooks/{wid}/sheets/{GC}/cells", params={"r0": 5, "r1": 10}).json()
    assert [x["row"] for x in window["spec_rows"]] == [5]


def test_export_adds_the_spec_check_sheet(client, filled, tmp_path):
    from eidos.copilot import viewer
    from eidos.copilot.xlsx_patch import unchanged_entries

    wid = filled.wid
    _store_result(wid)
    assert client.post(f"/api/copilot/workbooks/{wid}/cells/{GC}/E4/review", json={"decision": "approve"}).status_code \
        == 200
    r = client.get(f"/api/copilot/workbooks/{wid}/export", params={"traceability": True})
    assert r.status_code == 200, r.text
    assert r.headers["x-copilot-spec-check"] == "Spec check" and r.headers["x-copilot-traceability"] == "Traceability"
    out, src = tmp_path / "o.xlsx", tmp_path / "s.xlsx"
    out.write_bytes(r.content)
    _sha, read = viewer.source(wid)
    src.write_bytes(read())
    za, zb = zipfile.ZipFile(src), zipfile.ZipFile(out)
    added = sorted(set(zb.namelist()) - set(za.namelist()))
    assert len(added) == 2
    allowed = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml", "docProps/app.xml",
               "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", *added}
    assert unchanged_entries(src, out, allowed) == []
    wb = load_workbook(out)
    assert wb.sheetnames == ["General Civil", "Summary", "Traceability", "Spec check"]
    rows = list(wb["Spec check"].iter_rows(values_only=True))
    assert rows[0][:6] == ("sheet", "row", "item", "class", "size", "status") and len(rows) == 3
    assert rows[2][5] == "mismatch" and rows[2][8] == 9
    off = client.get(f"/api/copilot/workbooks/{wid}/export", params={"spec_check": False, "traceability": False})
    assert off.headers["x-copilot-spec-check"] == ""
    assert load_workbook(io.BytesIO(off.content)).sheetnames == ["General Civil", "Summary"]
    draft = client.post(f"/api/copilot/workbooks/{wid}/export", params={"approved_only": False})
    assert "Spec check" in load_workbook(io.BytesIO(draft.content)).sheetnames


def test_approve_only_the_reviewed_proposal(client, workbook):
    from eidos.copilot import spec_check

    wid = workbook()
    m = {"spec": {"item_field": "Item"}, "attributes": {}, "item_map": {"PIPE": ["PIPE"]}}
    old = spec_check._store(wid, spec_check.MAP_KIND, "proposed", {"mapping": m})
    new = spec_check._store(wid, spec_check.MAP_KIND, "proposed", {"mapping": {**m, "notes": ["v2"]}})
    r = client.post(f"/api/copilot/workbooks/{wid}/spec-check/approve", json={"profile_id": old})
    assert r.status_code == 409 and "no longer the latest" in r.json()["detail"]
    r = client.post(f"/api/copilot/workbooks/{wid}/spec-check/approve", json={"profile_id": new, "note": "ok"})
    assert r.status_code == 200
    st = client.get(f"/api/copilot/workbooks/{wid}/spec-check").json()
    assert st["approved"] is True and st["mapping"]["status"] == "approved" and st["mapping"]["mapping"]["notes"] == ["v2"]
