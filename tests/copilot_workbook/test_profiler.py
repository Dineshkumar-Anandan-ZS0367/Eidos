"""Deterministic profiler on synthetic workbooks reproducing the real structures."""

from __future__ import annotations

import synth

from eidos.copilot.workbook.parser import parse_workbook
from eidos.copilot.workbook.profiler import build_profile, llm_view


def _profile(kind: str, n: int = 25) -> dict:
    return build_profile(parse_workbook(synth.ALL[kind]("prof")), workbook_name=f"{kind}.xlsx", sample_rows=n)


def _sheet(p: dict, name: str) -> dict:
    return next(s for s in p["sheets"] if s["sheet_name"] == name)


def _col(sp: dict, letter: str) -> dict:
    return next(c for c in sp["columns"] if c["column"] == letter)


def _rows(sp: dict, kind: str) -> list[int]:
    return sp["rows_by_type"].get(kind, [])


def test_civil_location_matrix():
    p = _profile("civil")
    gc = _sheet(p, "General Civil")
    assert gc["table_type"] == "location_matrix"
    assert gc["header_rows"] == [4, 6] and gc["numbering_row"] == 6 and gc["data_start_row"] == 7
    assert gc["unit_source"] == "C"  # the unit column, not the stray "Units" column J
    assert _col(gc, "C")["role"] == "unit" and _col(gc, "J")["role"] == "unit" and not _col(gc, "J")["target"]
    locs = [c for c in gc["columns"] if c["dimension_kind"] == "location"]
    assert [c["column"] for c in locs] == list("DEFGH") and all(c["target"] for c in locs)
    assert _col(gc, "G")["dimension_label"] == "WARE HOUSE" and _col(gc, "G")["header_cells"] == ["G4"]
    assert _col(gc, "I")["role"] == "total" and not _col(gc, "I")["target"]  # Quantity beside the locations
    assert _col(gc, "K")["role"] == "rate" and _col(gc, "L")["role"] == "amount"
    assert sorted(_rows(gc, "item") + _rows(gc, "sub_item")) == [7, 10, 11, 13, 14, 16, 18]
    assert gc["item_rows"] == 7 and gc["unit_rows"] == 7
    assert 8 in _rows(gc, "heading") and 12 in _rows(gc, "heading") and 15 in _rows(gc, "heading")
    assert 17 in _rows(gc, "note") and 19 in _rows(gc, "note")  # merged continuation rows
    assert gc["existing_values"]["cells"] == [{"cell": "G14", "value": None, "formula": "=94+75+102",
                                               "kind": "formula"}]
    assert any("unit" in a for a in gc["ambiguities"])
    assert len(gc["header_signature"]) == 64 and len(p["header_signature"]) == 64


def test_gi_flat_numbering_sum_total_and_unlabelled_location():
    gi = _sheet(_profile("civil"), "GI")
    assert gi["table_type"] == "location_matrix" and gi["header_rows"] == [4, 5]
    assert gi["unit_source"] == "I"
    assert _col(gi, "H")["role"] == "total" and "SUM" in _col(gi, "H")["reason"]
    g = _col(gi, "G")
    assert g["role"] == "dimension" and g["dimension_label"] is None and not g["target"]
    assert gi["item_rows"] == 4  # flat numbering: unnumbered-unit rows 6, 7 are items too
    assert gi["hierarchy"]["include_unitless_items"] is True
    assert any("column G" in a for a in gi["ambiguities"])


def test_notes_sheet():
    notes = _sheet(_profile("civil"), "SOR_Note")
    assert notes["table_type"] == "notes" and notes["item_rows"] == 0


def test_electrical_hierarchy():
    sh = _sheet(_profile("electrical"), "Sheet1")
    assert sh["table_type"] == "hierarchical" and sh["header_rows"] == [5, 6, 7]
    assert _col(sh, "D")["role"] == "quantity" and _col(sh, "D")["target"]
    assert _col(sh, "G")["role"] == "rate" and _col(sh, "G")["header"].startswith("PRICES")
    assert _col(sh, "I")["role"] == "amount" and _col(sh, "J")["role"] == "contingency"
    assert sh["item_rows"] == 8
    assert {8, 9, 10, 13, 14, 16, 18, 22, 23} <= set(_rows(sh, "heading"))


def test_instrumentation_two_areas():
    sh = _sheet(_profile("instrumentation"), "Instrumentation-BOQ_MTO")
    assert sh["table_type"] == "multi_area"
    f, g = _col(sh, "F"), _col(sh, "G")
    assert (f["dimension_kind"], f["dimension_label"], f["target"]) == ("area", "COT Area", True)
    assert (g["dimension_kind"], g["dimension_label"], g["target"]) == ("area", "RT Area", True)
    assert _col(sh, "H")["role"] == "remarks" and sh["description_columns"] == ["B"]
    assert "C" in sh["merged_columns_omitted"]
    assert sh["item_rows"] == 4 and sh["existing_values"]["count"] == 2


def test_piping_repeated_headers_and_revisions():
    sh = _sheet(_profile("piping"), "COT")
    assert sh["table_type"] == "attribute_rich"
    assert sh["header_rows"] == [6] and sh["repeated_header_rows"] == [16]
    assert set(sh["page_furniture_rows"]) == {11, 13, 14, 15}
    assert _rows(sh, "item") == [7, 8, 9, 10, 17, 18, 19]
    l, m = _col(sh, "L"), _col(sh, "M")
    assert (l["role"], l["dimension_label"], l["target"]) == ("revision_quantity", "R-0", True)
    assert (m["role"], m["dimension_label"], m["target"]) == ("revision_quantity", "R-1", True)
    assert _col(sh, "Q")["role"] == "total" and not _col(sh, "Q")["target"]  # Delta formulas kept
    attrs = {c["column"]: c["attribute"] for c in sh["columns"] if c["role"] == "attribute"}
    assert attrs == {"E": "material", "F": "pipe_class", "G": "size_inch", "H": "size_mm", "I": "face_finish",
                     "J": "rating", "K": "standard"}
    assert _col(sh, "N")["role"] == "contingency" and _col(sh, "O")["role"] == "unit"
    assert sh["existing_values"]["count"] == 4
    assert {"cell": "M18", "value": None, "formula": "=0+27", "kind": "formula"} in sh["existing_values"]["cells"]


def test_tank_comparison_and_weight_breakup():
    p = _profile("tank")
    s1 = _sheet(p, "Sheet1")
    assert s1["table_type"] == "comparison"
    assert s1["header_rows"] == [2, 4] and s1["data_start_row"] == 3 and s1["repeated_header_rows"] == [4, 17]
    c, e = _col(s1, "C"), _col(s1, "E")
    assert (c["role"], c["dimension_label"]) == ("revision_quantity", "BID")
    assert (e["role"], e["dimension_label"]) == ("revision_quantity", "POST BID (NOW)")
    assert s1["unit_from_header"]["unit"] == "kg"
    assert set(_rows(s1, "subtotal")) == {10, 11, 12}
    assert _rows(s1, "item") == [5, 6, 7, 8, 18, 19]
    assert s1["error_cells"][0]["cell"] == "K9"
    assert s1["existing_values"]["count"] == 10
    wt = _sheet(p, "COT tank weight")
    assert wt["table_type"] == "weight_breakup" and wt["item_rows"] == 3
    assert _col(wt, "C")["target"] and wt["unit_from_header"]["unit"] == "kg"
    assert _rows(wt, "subtotal") == [6]


def test_llm_view_is_compact():
    p = _profile("piping", n=3)
    v = llm_view(p)
    sh = next(s for s in v["sheets"] if s["sheet_name"] == "COT")
    assert len(sh["sample_rows"]) <= 3
    assert "rows_by_type" not in sh and "cells" not in str(sh.get("existing_values"))
    assert all("deterministic_guess" in c for c in sh["columns"])


def test_header_signature_depends_on_headers_only():
    a = build_profile(parse_workbook(synth.civil("sig-a")))
    b = build_profile(parse_workbook(synth.civil("sig-b")))
    c = build_profile(parse_workbook(synth.electrical("sig-c")))
    assert a["header_signature"] == b["header_signature"] != c["header_signature"]
