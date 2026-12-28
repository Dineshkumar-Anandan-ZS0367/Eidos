"""Workbook viewer API: sheet list with Copilot counts, cell windows (layout, merges, widths, styles, hidden rows /
columns, freeze, number-formatted text, overlay, display text of a filled cell), layout probes, clamping."""

from __future__ import annotations

from urllib.parse import quote

GC = quote("General Civil")


def _cells(client, wid, sheet="General Civil", **q):
    r = client.get(f"/api/copilot/workbooks/{wid}/sheets/{quote(sheet)}/cells", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_sheets_list(client, filled):
    r = client.get(f"/api/copilot/workbooks/{filled.wid}/sheets")
    assert r.status_code == 200, r.text
    sheets = {s["name"]: s for s in r.json()}
    assert list(sheets) == ["General Civil", "Summary"]
    gc = sheets["General Civil"]
    assert gc["index"] == 0 and gc["hidden"] is False and gc["max_row"] == 9 and gc["max_col"] >= 6
    assert gc["filled_cells"] == 4 and gc["needs_review"] == 0  # D4 E4 D5 F4 have values, E5 not_found
    assert gc["by_status"] == {"supported": 3, "calculated": 1, "not_found": 1}
    assert sheets["Summary"]["filled_cells"] == 1 and sheets["Summary"]["index"] == 1


def test_cell_window_layout_styles_overlay(client, filled):
    from eidos.copilot.viewer import width_px

    w = _cells(client, filled.wid, r0=1, r1=200, c0=1, c1=80)
    assert w["sheet"] == "General Civil" and w["freeze"] == "A4"
    assert w["window"]["r1"] == w["max_row"] == 9 and w["window"]["c1"] == w["max_col"]  # clamped to the sheet
    cols = {c["letter"]: c for c in w["columns"]}
    assert cols["B"]["width_px"] == width_px(40) == 280 and cols["A"]["width_px"] == 64
    assert cols["G"]["hidden"] is True and cols["F"]["hidden"] is False and w["max_col"] == 8
    rows = {r["row"]: r for r in w["rows"]}
    assert rows[6]["hidden"] is True and rows[3]["height_px"] == 40 and rows[4]["height_px"] == 20
    merges = {m["ref"]: m for m in w["merges"]}
    assert merges["A1:F1"] == {"ref": "A1:F1", "r0": 1, "c0": 1, "r1": 1, "c1": 6}
    assert merges["B7:B8"]["r1"] == 8
    cells = {c["a"]: c for c in w["cells"]}
    a1 = cells["A1"]
    assert a1["t"] == "CSA BOQ - viewer synthetic" and a1["k"] == "s"
    assert a1["st"]["b"] is True and a1["st"]["bg"] == "#FFC000" and a1["st"]["fg"] == "#1F3864"
    assert a1["st"]["ha"] == "center" and a1["st"]["va"] == "center" and a1["st"]["sz"] == 14.0
    assert "B1" not in cells  # merge-covered
    hdr = cells["B3"]["st"]
    assert hdr["b"] and hdr["i"] and hdr["wrap"] and hdr["bg"].startswith("#") and hdr["bg"] != "#4472C4"
    assert hdr["bd"] == {"t": "1px solid #000000", "r": "1px solid #000000", "b": "1px solid #000000",
                         "l": "1px solid #000000"}
    assert cells["C3"]["st"]["u"] is True and cells["B4"]["st"]["indent"] == 1
    assert cells["A4"]["t"] == "1.0" and cells["A4"]["v"] == 1 and cells["A4"]["k"] == "n"
    assert cells["A5"]["t"] == "2.1"
    f9 = cells["F9"]
    assert f9["f"] == "=SUM(F4:F8)" and f9["k"] == "f" and f9["t"] == ""  # never calculated -> no cached value
    # Copilot cells: overlay + displayed current value formatted with the cell's number format
    ov = {o["a"]: o for o in w["overlay"]}
    assert set(ov) == {"D4", "E4", "D5", "E5", "F4"}
    assert ov["D4"] == {"a": "D4", "status": "supported", "fill_method": "extracted",
                        "value": {"value": 4, "unit": "Cum"}, "original_ai_value": {"value": 4, "unit": "Cum"},
                        "edited": False, "needs_recheck": False, "provenance_id": ov["D4"]["provenance_id"],
                        "version": 1}
    assert cells["D5"]["t"] == "5.00" and cells["D5"]["v"] == 5 and cells["D5"]["k"] == "n"  # "#,##0.00"
    assert cells["D4"]["t"] == "4" and cells["E4"]["t"] == "7"
    assert "E5" not in cells and ov["E5"]["value"] is None  # not_found: nothing displayed, still overlaid
    assert cells["F4"]["t"] == "4" and "f" not in cells["F4"]  # a Copilot cell shows its current value


def test_window_after_edit_marks_edited_and_recheck(client, filled):
    r = client.post(f"/api/copilot/workbooks/{filled.wid}/cells/{GC}/D4/review",
                    json={"decision": "edit", "value": 1234.5, "unit": "Cum"})
    assert r.status_code == 200, r.text
    w = _cells(client, filled.wid, r0=1, r1=20, c0=1, c1=10)
    ov = {o["a"]: o for o in w["overlay"]}
    assert ov["D4"]["edited"] is True and ov["D4"]["value"]["value"] == 1234.5 and ov["D4"]["version"] == 2
    assert ov["D4"]["original_ai_value"] == {"value": 4, "unit": "Cum"} and ov["D4"]["fill_method"] == "manual"
    assert ov["F4"]["needs_recheck"] is True
    assert w["recheck"] == ["F9"]  # formula dependent without its own provenance
    s = _cells(client, filled.wid, sheet="Summary", r0=1, r1=10, c0=1, c1=5)
    assert s["recheck"] == ["B2", "B3", "B4"]
    cells = {c["a"]: c for c in w["cells"]}
    assert cells["D4"]["t"] == "1234.5"


def test_layout_probes_and_cell_limit(client, filled, monkeypatch):
    sheets = {s["name"]: s for s in client.get(f"/api/copilot/workbooks/{filled.wid}/sheets").json()}
    mr, mc = sheets["General Civil"]["max_row"], sheets["General Civil"]["max_col"]
    tall = _cells(client, filled.wid, r0=1, r1=mr, c0=1, c1=1)  # all row heights, one column
    assert [r["row"] for r in tall["rows"]] == list(range(1, mr + 1)) and len(tall["columns"]) == 1
    assert tall["window"]["truncated"] is False and {c["c"] for c in tall["cells"]} == {1}
    wide = _cells(client, filled.wid, r0=1, r1=1, c0=1, c1=mc)  # all column widths
    assert [c["col"] for c in wide["columns"]] == list(range(1, mc + 1)) and len(wide["rows"]) == 1
    # the limit is a cell count: rows / columns still cover the requested range, the cells are cut
    from eidos.copilot import provenance

    cfg = {**provenance.viewer_config(), "max_window_cells": 12}
    monkeypatch.setattr(provenance, "viewer_config", lambda: cfg)
    cut = _cells(client, filled.wid, r0=1, r1=9, c0=1, c1=6)
    assert len(cut["rows"]) == 9 and len(cut["columns"]) == 6
    assert cut["window"] == {"r0": 1, "r1": 2, "c0": 1, "c1": 6, "truncated": True}
    assert all(c["r"] <= 2 for c in cut["cells"])
    tall = _cells(client, filled.wid, r0=1, r1=9, c0=1, c1=1)
    assert tall["window"]["truncated"] is False  # 9 cells <= 12


def test_window_errors(client, filled):
    assert client.get(f"/api/copilot/workbooks/{filled.wid}/sheets/Nope/cells").status_code == 404
    assert client.get("/api/copilot/workbooks/00000000-0000-0000-0000-000000000000/sheets").status_code == 404
    w = _cells(client, filled.wid, r0=500, r1=600, c0=1, c1=5)  # beyond the sheet: empty, still well-formed
    assert w["cells"] == [] and w["rows"][0]["row"] == 500
