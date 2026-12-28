"""Parser fidelity (values, formulas, display text, merges, styles), storage immutability, units and aliases."""

from __future__ import annotations

import hashlib

import pytest
import synth

from eidos.copilot import aliases, units
from eidos.copilot.workbook.parser import format_display, parse_workbook, store_workbook


@pytest.mark.parametrize(("value", "fmt", "text"), [
    (2.1, "0.00", "2.10"), (2.1, "General", "2.1"), (5.18000000000001, "0.00", "5.18"), (3, "0.00", "3.00"),
    (0.75, "# ?/?", "3/4"), (1.5, "# ?/?", "1 1/2"), (2.0, "# ?/?", "2"), (1234.5, "#,##0.00", "1,234.50"),
    (148365, '_ * #,##0_ ;_ * \\-#,##0_ ;_ * "-"??_ ;_ @_ ', "148,365"), (0.256, "0.0%", "25.6%"),
    (-5, "0", "-5"), ("1.9.1", "@", "1.9.1"), (None, "0.00", ""), (True, "General", "TRUE"),
])
def test_format_display(value, fmt, text):
    assert format_display(value, fmt) == text


def test_parse_fidelity_civil():
    snap = parse_workbook(synth.civil("p1"))
    assert snap.sheet_names == ["SOR_Note", "General Civil", "GI"]
    gc = snap.sheet("General Civil")
    g14 = gc.cell(14, 7)
    assert g14.formula == "=94+75+102" and g14.value is None and g14.coord == "G14"  # never calculated: no value
    assert gc.cell(8, 2).bold and not gc.cell(7, 2).bold
    assert gc.cell(6, 1).text == "1"  # numbering row
    # merged two-row item: B17 is covered by B16, D17 by D16
    assert gc.is_merge_child(17, 2) and gc.anchor(17, 2) == (16, 2) and gc.resolved(17, 2).coord == "B16"
    assert list(gc.merge_rows(16, 2)) == [16, 17]
    assert gc.cell(17, 2) is None
    assert gc.summary()["merged"] == 7 and gc.summary()["formulas"] == 2
    gi = snap.sheet("GI")
    assert gi.cell(8, 8).formula == "=+SUM(C8:G8)"


def test_float_serials_read_as_displayed():
    sh = parse_workbook(synth.electrical("p2")).sheet("Sheet1")
    assert sh.cell(21, 1).value == 2.1 and sh.cell(21, 1).text == "2.10"
    assert sh.cell(15, 1).text == "2.1"  # same float, General format


def test_error_cells_are_kept():
    sh = parse_workbook(synth.tank("p3")).sheet("Sheet1")
    errs = sh.error_cells()
    assert errs == [{"cell": "K9", "error": "#REF!", "formula": "=#REF!/1000"}]


def test_store_workbook_copies_and_dedupes(tmp_path):
    from eidos.storage import get_storage

    data = synth.piping("store1")
    src = tmp_path / "piping.xlsx"
    src.write_bytes(data)
    before = src.stat().st_mtime_ns
    wb = store_workbook(src, "piping.xlsx")
    assert wb.sha256 == hashlib.sha256(data).hexdigest() and wb.size_bytes == len(data)
    assert get_storage().get_bytes(wb.storage_uri) == data
    assert [s["name"] for s in wb.sheets] == ["Cover Page", "COT"]
    assert {"dims", "max_row", "max_col", "merged", "formulas", "errors"} <= set(wb.sheets[1])
    assert src.read_bytes() == data and src.stat().st_mtime_ns == before  # original untouched
    again = store_workbook(data, "renamed.xlsx")
    assert again.id == wb.id  # same bytes -> same immutable workbook
    with pytest.raises(ValueError):
        store_workbook(b"not a workbook", "x.xlsx")
    with pytest.raises(ValueError):
        store_workbook(data, "x.csv")


@pytest.mark.parametrize(("raw", "code", "dim"), [
    ("MT", "t", "mass"), ("Kg", "kg", "mass"), ("MTR", "m", "length"), ("Mtr", "m", "length"),
    ("Mtrs.", "m", "length"), ("m", "m", "length"), ("RM", "m", "length"), ("Rm", "m", "length"),
    ("Sq.m", "m2", "area"), ("Sq.m.", "m2", "area"), ("Cub.m", "m3", "volume"), ("Nos.", "nos", "count"),
    ("No", "nos", "count"), ("NOS", "nos", "count"), ("Set", "set", "count"), ("Lot", "lot", "lump_sum"),
    ("LS", "ls", "lump_sum"), ("Ltr", "l", "volume"), ("Meters", "m", "length"),
    ("Date : 02-09-2023", None, None), ("EARTHING", None, None), ("", None, None), (None, None, None),
])
def test_normalize_unit(raw, code, dim):
    assert units.normalize_unit(raw) == (code, dim)


def test_convert_never_across_dimensions():
    assert units.convert(2.5, "MT", "Kg") == 2500.0
    assert units.convert(1500, "mm", "MTR") == 1.5
    assert units.convert(10, "Ltr", "Cub.m") == pytest.approx(0.01)
    with pytest.raises(units.UnitError):
        units.convert(1, "MT", "Nos")
    with pytest.raises(units.UnitError):
        units.convert(1, "furlongs", "m")
    assert units.unit_in_text("WEIGHT(kg)") == ("kg", "mass")
    assert units.unit_in_text("Wt in kg") == ("kg", "mass")


def test_location_aliases():
    a = aliases.location_aliases("ADMIN BLDG")
    assert a[0] == "ADMIN BLDG" and "ADMINISTRATION BUILDING" in a and "ADMIN BUILDING" in a
    assert "WAREHOUSE" in aliases.location_aliases("WARE HOUSE")
    assert "COT" in aliases.location_aliases("COT Area")
    assert "SUB STATION" in aliases.location_aliases("Substation")
    assert aliases.location_aliases("") == []
    assert aliases.location_aliases("TFA1", extra=["TANK FARM AREA 1"])[:2] == ["TFA1", "TANK FARM AREA 1"]
