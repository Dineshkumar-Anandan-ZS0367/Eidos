"""Export with the Traceability sheet (reviewed values written, the edit wins; package integrity: image kept and
every other part byte-identical; openpyxl reopens it), xlsx_patch.add_sheet on its own, formula reference parsing
and the reverse dependency index."""

from __future__ import annotations

import io
import re
import zipfile
from urllib.parse import quote

from openpyxl import load_workbook

GC = quote("General Civil")


def _original_bytes(wid: str) -> bytes:
    from eidos.copilot import viewer

    _sha, read = viewer.source(wid)
    return read()


def test_export_with_traceability_sheet(client, filled, tmp_path):
    from eidos.copilot.xlsx_patch import unchanged_entries

    wid = filled.wid
    base = f"/api/copilot/workbooks/{wid}/cells"
    assert client.post(f"{base}/{GC}/D4/review", json={"decision": "edit", "value": 12, "unit": "Cum",
                                                        "comment": "site count"}).status_code == 200
    assert client.post(f"{base}/{GC}/E4/review", json={"decision": "approve"}).status_code == 200
    assert client.post(f"{base}/{GC}/D5/review", json={"decision": "flag", "comment": "check"}).status_code == 200
    assert client.post(f"{base}/Summary/C2/review", json={"decision": "approve"}).status_code == 200
    r = client.get(f"/api/copilot/workbooks/{wid}/export", params={"approved_only": True, "traceability": True})
    assert r.status_code == 200, r.text
    assert r.headers["x-copilot-traceability"] == "Traceability" and r.headers["x-copilot-written"] == "3"
    out = tmp_path / "out.xlsx"
    out.write_bytes(r.content)
    src = tmp_path / "src.xlsx"
    src.write_bytes(_original_bytes(wid))
    # package integrity: only the patched sheets + the add-sheet parts differ, the image survives unchanged
    za, zb = zipfile.ZipFile(src), zipfile.ZipFile(out)
    added = sorted(set(zb.namelist()) - set(za.namelist()))
    assert len(added) == 1 and re.fullmatch(r"xl/worksheets/sheet\d+\.xml", added[0])
    allowed = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml", "docProps/app.xml",
               "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", added[0]}
    assert unchanged_entries(src, out, allowed) == []
    media = [n for n in za.namelist() if n.startswith("xl/media/")]
    assert media and all(za.read(n) == zb.read(n) for n in media)
    assert any(n.startswith("xl/drawings/") for n in zb.namelist())
    assert f'PartName="/{added[0]}"' in zb.read("[Content_Types].xml").decode()
    assert zb.read("docProps/app.xml") == za.read("docProps/app.xml")  # openpyxl's app.xml has no titles: tolerated
    # reviewed values: the edit wins, approved ones written, flagged / not approved ones not
    wb = load_workbook(out)
    assert wb.sheetnames == ["General Civil", "Summary", "Traceability"]
    gc = wb["General Civil"]
    assert gc["D4"].value == 12 and gc["E4"].value == 7 and gc["D5"].value is None and gc["E5"].value is None
    assert gc["F4"].value == "=SUM(D4:E4)" and wb["Summary"]["C2"].value == 2
    assert {str(m) for m in gc.merged_cells.ranges} == {"A1:F1", "B7:B8"}
    tr = list(wb["Traceability"].iter_rows(values_only=True))
    assert tr[0][:14] == ("Sheet", "Cell", "Field", "Value", "Unit", "Fill method", "Status", "Sources",
                          "Calculation", "Validation", "Reviewer", "Decision", "Comment", "Version")
    assert tr[0][14:] == ("Answer status", "Confidence factors")  # ruleset copilot_status (Phase 6), appended
    rows = {(x[0], x[1]): x for x in tr[1:]}
    assert len(rows) == 6
    d4 = rows[("General Civil", "D4")]
    assert d4[3] == 12 and d4[4] == "Cum" and d4[5] == "Manual" and d4[6] == "Approved" and d4[11] == "edit"
    assert d4[12] == "site count" and d4[13] == 2 and "TANK-GA.pdf p.3" in d4[7]
    e4 = rows[("General Civil", "E4")]
    assert e4[5] == "Aggregated" and e4[8] == "3 Cum + 4 Cum = 7 Cum" and "Arithmetic" in e4[9]
    assert rows[("General Civil", "E5")][3] is None and rows[("General Civil", "E5")][5] == "Not found"
    # the companion evidence file stays
    r2 = client.post(f"/api/copilot/workbooks/{wid}/export", params={"traceability": False})
    assert r2.status_code == 200 and r2.headers["x-copilot-traceability"] == ""
    assert load_workbook(io.BytesIO(r2.content)).sheetnames == ["General Civil", "Summary"]
    r3 = client.get(f"/api/copilot/workbooks/{wid}/export")  # ruleset default: on
    assert "Traceability" in load_workbook(io.BytesIO(r3.content)).sheetnames


def test_export_without_answers_is_identical(client, workbook, tmp_path):
    from eidos.copilot.xlsx_patch import unchanged_entries

    wid = workbook()
    r = client.get(f"/api/copilot/workbooks/{wid}/export")
    assert r.status_code == 200 and r.headers["x-copilot-traceability"] == ""
    out, src = tmp_path / "o.xlsx", tmp_path / "s.xlsx"
    out.write_bytes(r.content)
    src.write_bytes(_original_bytes(wid))
    assert unchanged_entries(src, out, set()) == []


EXCEL_APP = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Properties xmlns="http://schemas.openxml'
             'formats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/'
             'officeDocument/2006/docPropsVTypes"><Application>Microsoft Excel</Application><HeadingPairs>'
             '<vt:vector size="4" baseType="variant"><vt:variant><vt:lpstr>Worksheets</vt:lpstr></vt:variant>'
             '<vt:variant><vt:i4>2</vt:i4></vt:variant><vt:variant><vt:lpstr>Named Ranges</vt:lpstr></vt:variant>'
             '<vt:variant><vt:i4>1</vt:i4></vt:variant></vt:vector></HeadingPairs><TitlesOfParts><vt:vector '
             'size="3" baseType="lpstr"><vt:lpstr>General Civil</vt:lpstr><vt:lpstr>Summary</vt:lpstr>'
             '<vt:lpstr>Summary!Print_Area</vt:lpstr></vt:vector></TitlesOfParts></Properties>')


def _with_excel_app_xml(path):
    """Rewrite docProps/app.xml the way Excel writes it (HeadingPairs + TitlesOfParts incl. a named range)."""
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = EXCEL_APP.encode() if info.filename == "docProps/app.xml" else zin.read(info.filename)
            zout.writestr(info, data)
    tmp.replace(path)


def test_add_sheet_unit(tmp_path):
    from cop_p_synth import build_workbook
    from openpyxl.styles import Font

    from eidos.copilot.xlsx_patch import add_sheet, unchanged_entries

    src = build_workbook(tmp_path / "a.xlsx")
    wb = load_workbook(src)  # give the package a bold, unfilled, unbordered style to reuse for the header
    wb["Summary"]["A9"].font = Font(bold=True)
    wb.save(src)
    _with_excel_app_xml(src)
    out = tmp_path / "b.xlsx"
    info = add_sheet(src, out, "Summary", [["Name", "Value", "Note"], ["x & y <z>", 3.5, "  padded "], ["n", True, None]])
    assert info["added_sheets"] == ["Summary (2)"]  # unique (case-insensitive) name
    assert unchanged_entries(src, out, set(info["patched_parts"])) == []
    assert set(info["patched_parts"]) - set(info["added_parts"]) == {
        "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml", "docProps/app.xml"}
    z = zipfile.ZipFile(out)
    app = z.read("docProps/app.xml").decode()
    assert "<vt:i4>3</vt:i4>" in app and 'size="4" baseType="lpstr"' in app
    assert ("<vt:lpstr>Summary</vt:lpstr><vt:lpstr>Summary (2)</vt:lpstr><vt:lpstr>Summary!Print_Area</vt:lpstr>"
            in app)  # worksheet titles before the named ranges
    wbx = z.read("xl/workbook.xml").decode()
    ids = re.findall(r'sheetId="(\d+)"', wbx)
    assert len(ids) == len(set(ids)) == 3
    rels = z.read("xl/_rels/workbook.xml.rels").decode()
    rids = re.findall(r'Id="([^"]+)"', rels)
    assert len(rids) == len(set(rids))
    wb2 = load_workbook(out)
    ws = wb2["Summary (2)"]
    assert [c.value for c in ws[1]] == ["Name", "Value", "Note"] and ws["A1"].font.b is True
    assert ws["A2"].value == "x & y <z>" and ws["B2"].value == 3.5 and ws["C2"].value == "  padded "
    assert ws["B3"].value is True and ws["C3"].value is None and ws.freeze_panes == "A2"
    assert wb2["General Civil"]["F9"].value == "=SUM(F4:F8)"


def test_parse_refs():
    from eidos.copilot.dependents import parse_refs

    names = ["General Civil", "GI", "Bill's Qty", "Summary"]
    assert parse_refs("=SUM(D5:F5)", "GI", names) == [("GI", 5, 4, 5, 6)]
    assert parse_refs("=$A$1+B$2+$C3", "GI", names) == [("GI", 1, 1, 1, 1), ("GI", 2, 2, 2, 2), ("GI", 3, 3, 3, 3)]
    assert parse_refs("='General Civil'!D4*2", "Summary", names) == [("General Civil", 4, 4, 4, 4)]
    assert parse_refs("=SUM('general civil'!$D$4:$D$8)", "Summary", names) == [("General Civil", 4, 4, 8, 4)]
    assert parse_refs("='Bill''s Qty'!B2", "GI", names) == [("Bill's Qty", 2, 2, 2, 2)]
    assert parse_refs("=GI!C5+Summary!A1", "General Civil", names) == [("GI", 5, 3, 5, 3), ("Summary", 1, 1, 1, 1)]
    assert parse_refs("=[1]Sheet1!A1+'[2]Other'!B2+C3", "GI", names) == [("GI", 3, 3, 3, 3)]  # external skipped
    assert parse_refs('=IF(A1="D4","B2",LOG10(10)+ATAN2(1,1))', "GI", names) == [("GI", 1, 1, 1, 1)]
    assert parse_refs("=SUM(A:A)+SUM(1:1)", "GI", names) == []  # whole columns / rows: out of scope
    assert parse_refs("=Missing!A1", "GI", names) == []
    assert parse_refs("=1E5+A2", "GI", names) == [("GI", 2, 1, 2, 1)]
    assert parse_refs("=SUM(B9:A1)", "GI", names) == [("GI", 1, 1, 9, 2)]  # corners normalized


def test_dependents_index(tmp_path):
    from cop_p_synth import build_workbook

    from eidos.copilot.dependents import dependents_of

    data = build_workbook(tmp_path / "d.xlsx").read_bytes()
    deps = dependents_of(data, "General Civil", "$D$4")
    assert [(d["sheet"], d["cell"], d["depth"]) for d in deps] == [
        ("General Civil", "F4", 1), ("Summary", "B3", 1), ("General Civil", "F9", 2), ("Summary", "B2", 3),
        ("Summary", "B4", 4)]
    assert deps[0]["formula"] == "=SUM(D4:E4)" and deps[3]["via"] == "General Civil!F9"
    direct = dependents_of(data, "General Civil", "D4", transitive=False)
    assert {(d["sheet"], d["cell"]) for d in direct} == {("General Civil", "F4"), ("Summary", "B3")}
    assert dependents_of(data, "General Civil", "H4") == []
    assert dependents_of(data, "General Civil", "not a cell") == []
