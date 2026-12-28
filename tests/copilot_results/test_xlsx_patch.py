"""Surgical write-back: every package part except the patched worksheet(s) + workbook.xml is byte-identical
(images, drawings, external links survive); only the target cells change; dependent formulas recalc on open."""

from __future__ import annotations

import io
import zipfile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as XLImage

from eidos.copilot.xlsx_patch import PatchError, patch_cells, unchanged_entries


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (20, 10), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def original(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "General Civil"
    ws["A4"], ws["B4"], ws["D4"], ws["E4"], ws["BM4"] = "Sl.", "Item Description", "ADMIN BLDG", "GATE HOUSE", "Qty"
    ws["B7"], ws["C7"] = "PVC doors", "Nos."
    ws["E7"] = "=94+75+102+82+77"
    ws["BM7"] = "=SUM(D7:E7)"
    ws.merge_cells("B9:B10")
    ws["B9"], ws["C9"] = "Two-row item", "Sq.m"
    img = XLImage(io.BytesIO(_png()))
    ws.add_image(img, "A1")
    ws2 = wb.create_sheet("GI")
    ws2["C5"] = None
    ws2["B5"] = "Stone column"
    p = tmp_path / "orig.xlsx"
    wb.save(p)
    return p


def test_patch_keeps_every_other_part_and_image(original, tmp_path):
    out = tmp_path / "out.xlsx"
    info = patch_cells(original, out, {("General Civil", "D7"): 12, ("General Civil", "D12"): 3.5,
                                       ("GI", "C5"): "approx 40 (see evidence)"})
    assert unchanged_entries(original, out, set(info["patched_parts"])) == []
    names = zipfile.ZipFile(out).namelist()
    assert any(n.startswith("xl/media/") for n in names)  # the image survives
    wb = load_workbook(out)
    gc = wb["General Civil"]
    assert gc["D7"].value == 12 and gc["D12"].value == 3.5 and gc["E7"].value == "=94+75+102+82+77"
    assert gc["BM7"].value == "=SUM(D7:E7)" and "B9:B10" in {str(r) for r in gc.merged_cells.ranges}
    assert wb["GI"]["C5"].value == "approx 40 (see evidence)"
    assert 'fullCalcOnLoad="1"' in zipfile.ZipFile(out).read("xl/workbook.xml").decode()


def test_patch_refuses_formula_and_filled_cells(original, tmp_path):
    with pytest.raises(PatchError):
        patch_cells(original, tmp_path / "x.xlsx", {("General Civil", "E7"): 1})
    with pytest.raises(PatchError):
        patch_cells(original, tmp_path / "y.xlsx", {("General Civil", "B7"): 1})


def test_zero_writes_is_byte_identical(original, tmp_path):
    out = tmp_path / "same.xlsx"
    patch_cells(original, out, {})
    assert unchanged_entries(original, out, set()) == []
