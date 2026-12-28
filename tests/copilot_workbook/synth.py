"""Synthetic workbooks (openpyxl) reproducing the structures of the real BOQ / MTO templates, small enough to
reason about in assertions. Every builder returns the .xlsx bytes; `salt` changes the document properties only
(distinct sha256, identical sheet content and header signature)."""

from __future__ import annotations

import io
import uuid

from openpyxl import Workbook
from openpyxl.styles import Font

BOLD = Font(bold=True)


def _save(wb: Workbook, salt: str | None) -> bytes:
    wb.properties.title = salt or uuid.uuid4().hex
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _put(ws, cell: str, value, *, bold: bool = False, fmt: str | None = None):
    ws[cell] = value
    if bold:
        ws[cell].font = BOLD
    if fmt:
        ws[cell].number_format = fmt


def civil(salt: str | None = None) -> bytes:
    """Location matrix (unit in C, location run D..H, Quantity/Units/Rate/Amount after it, numbering row 6),
    a merged two-row item, an item whose unit sits on the second merged row, an existing formula (G14), stray
    units in the Units column; plus a GI-like sheet (flat numbering, SUM total, unit in I, unlabelled location
    column) and a notes sheet."""
    wb = Workbook()
    notes = wb.active
    notes.title = "SOR_Note"
    _put(notes, "A1", "Project Name:", bold=True)
    _put(notes, "A4", "Note:", bold=True)
    _put(notes, "B4", "1. The description need to be changed according to the requirement of the project.", bold=True)
    _put(notes, "B5", "2. DCE can add or delete columns & rows as per the requirement of the BOQ.", bold=True)

    ws = wb.create_sheet("General Civil")
    _put(ws, "A1", "Project Name:", bold=True)
    _put(ws, "A2", "Client Name:", bold=True)
    _put(ws, "A4", "Sl.\nNo.")
    _put(ws, "B4", "Item Description", bold=True)
    for col, name in zip("DEFGH", ["ADMIN BLDG", "SUBSTATION", "CONTROL BLDG", "WARE HOUSE", "GATE HOUSE"],
                         strict=True):
        _put(ws, f"{col}4", name, bold=True)
    for col, name in zip("IJKL", ["Quantity", "Units", "Rate", "Amount"], strict=True):
        _put(ws, f"{col}4", name, bold=True)
    for i, col in enumerate("ABCDEFGHIJKL", start=1):
        _put(ws, f"{col}6", "Unit" if col == "C" else (i if col < "C" else i - 1), bold=True, fmt="0")
    rows = [
        (7, 1, "SITE GRADING - Clearing of vegetation and removal of top soil", "Sq.m", False),
        (8, 2, "EARTHWORK", None, True),
        (9, None, "Excavation in all kinds of soil for foundations, complete as specified", None, False),
        (10, "a", "0 m to 1.5 m", "Cub.m", False),
        (11, "b", "1.5 m to 3.0 m", "Cub.m", False),
        (12, 3, "Reinforcement HYSD Fe500 TMT bars", None, False),
        (13, "a", "Mild steel rod conforming to IS 432", "MT", False),
        (14, "b", "For TMT - Fusion bond epoxy coated of Grade Fe500", "MT", False),
        (15, None, "Doors", None, True),
        (16, 4, "Providing and fixing pressed steel door with vision panel", "Nos.", False),
        (18, None, "Providing and fixing pressed steel hollow metal flush doors", None, False),
    ]
    for r, serial, desc, unit, bold in rows:
        if serial is not None:
            _put(ws, f"A{r}", serial, fmt="0")
        _put(ws, f"B{r}", desc, bold=bold)
        if unit:
            _put(ws, f"C{r}", unit, bold=True)
    _put(ws, "J7", "MTR")  # stray unit in the Units column
    _put(ws, "G14", "=94+75+102")  # existing hand-entered aggregation under WARE HOUSE
    ws.merge_cells("B16:B17")
    for col in "DEFGH":
        ws.merge_cells(f"{col}16:{col}17")
    ws.merge_cells("B18:B19")
    _put(ws, "C19", "Nos.", bold=True)  # unit on the second row of the merged item
    _put(ws, "L7", "=+I7*K7")

    gi = wb.create_sheet("GI")
    _put(gi, "A1", "Project Name:", bold=True)
    for col, name in zip("ABCDEFHIJK", ["Sl.\nNo.", "Item Description", "TFA1", "TFA2", "Pump House", "Jetty",
                                        "Quantity", "Units", "Rate", "Amount"], strict=True):
        _put(gi, f"{col}4", name, bold=True)
    for i, col in enumerate("ABCDEFGHIJK", start=1):
        _put(gi, f"{col}5", i, bold=True, fmt="0")
    for k, r in enumerate(range(6, 10), start=1):
        _put(gi, f"A{r}", k)
        _put(gi, f"B{r}", f"Ground improvement activity number {k} including mobilisation")
        if r >= 8:
            _put(gi, f"H{r}", f"=+SUM(C{r}:G{r})", fmt="0")
            _put(gi, f"I{r}", "MTR")
    return _save(wb, salt)


def electrical(salt: str | None = None) -> bytes:
    """Hierarchical: 3-row merged header band with group headers, description-only section rows, 1 / 1.1 / A-G
    numbering, the same description under two parents, float serials formatted "0.00" (2.1 -> "2.10")."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    _put(ws, "A1", "Client", bold=True)
    _put(ws, "B1", "CRUDE OIL TERMINAL - EPCC PACKAGE", bold=True)
    ws.merge_cells("B1:H2")
    for col, name in zip("ABCD", ["Sr No", "DESCRIPTION ", "UNIT ", "Qty"], strict=True):
        _put(ws, f"{col}5", name, bold=True)
        ws.merge_cells(f"{col}5:{col}7")
    _put(ws, "E5", "SCOPE OF SUPPLY", bold=True)
    ws.merge_cells("E5:F6")
    _put(ws, "G5", "PRICES ( IN INR) ", bold=True)
    ws.merge_cells("G5:I5")
    _put(ws, "G6", "SUPPLY", bold=True)
    ws.merge_cells("G6:I6")
    for col, name in zip("GHI", ["UNIT RATE ", "UNIT RATE IN WORDS ", "TOTAL \nAMOUNT "], strict=True):
        _put(ws, f"{col}7", name, bold=True)
    for col, name in zip("JK", ["CONTINGENCY", "REMARKS "], strict=True):
        _put(ws, f"{col}5", name, bold=True)
        ws.merge_cells(f"{col}5:{col}7")
    rows = [
        (8, None, "LCS", None, True, None),
        (9, 1, "Supply of following type of Industrial / Flameproof local control stations", None, False, None),
        (10, 1.1, "Local control stations with start - stop push button", None, False, None),
        (11, "A", "Type -E2 (LCS for HT Motor)", "No", False, None),
        (12, "B", "Type -E2 (LCS for LT Motor)", "No", False, None),
        (13, None, "Earthing", None, True, None),
        (14, 2, "Supply of earth pit along with earth electrode", None, False, None),
        (15, 2.1, "Safety Earth Pits", "No", False, None),
        (16, None, "Outdoor Area ", None, True, None),
        (17, 2.6, "100 X 10 mm GI strip ", "Mtr", False, None),
        (18, None, "Indoor Area ", None, True, None),
        (19, 2.7, "100 X 10 mm GI strip", "Mtr", False, None),
        (20, 2.9, "50 X 6 mm GI strip ", "Mtr", False, None),
        (21, 2.1, "40 X 5 mm GI strip", "Mtr", False, "0.00"),  # serial 2.10 stored as the float 2.1
        (22, None, "HV POWER CABLE", None, True, None),
        (23, 3, "Supply of XLPE insulated 33 kV cables", None, False, None),
        (24, 3.1, "1C X 630 sq.mm., 33 kV (E), A2XFY ", "Mtrs.", False, None),
    ]
    for r, serial, desc, unit, bold, fmt in rows:
        if serial is not None:
            _put(ws, f"A{r}", serial, fmt=fmt)
        _put(ws, f"B{r}", desc, bold=bold)
        if unit:
            _put(ws, f"C{r}", unit)
    return _save(wb, salt)


def instrumentation(salt: str | None = None) -> bytes:
    """Two area quantities (F COT Area, G RT Area), description merged B:D, dotted hierarchy, the same item
    under two parents, remarks as constraints and existing values (F/G = 1) on skid items."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Instrumentation-BOQ_MTO"
    _put(ws, "A2", "Client", bold=True)
    _put(ws, "C4", "Instrumentation Bill of Material", bold=True)
    ws.merge_cells("C4:G4")
    _put(ws, "A5", "Sr No.", bold=True)
    _put(ws, "B5", "Description", bold=True)
    ws.merge_cells("B5:D5")
    for col, name in zip("EFGH", ["Units of Measurements", "Quantity - COT Area", "Quantity- RT Area", "Remarks"],
                         strict=True):
        _put(ws, f"{col}5", name, bold=True)
    rows = [
        (6, 1.6, "RADAR LEVEL INSTRUMENTS - Installation of Radar Sensor and antenna", "Nos.", "0.0"),
        (7, 1.14, "Tank Farm Management System", None, "0.00"),
        (8, "1.14.1", "RADAR LEVEL INSTRUMENTS - Installation of Radar Sensor and antenna", "Nos.", None),
        (9, 2, " ANALYZER CABINETS / SHELTER   -", None, "0.00"),
        (10, 2.1, "DENSITY/VISCOSITY METERS", None, "0.00"),
        (11, "2.1.1", "The Density meter", "Nos.", None),
        (12, "2.1.2", "Viscocity Meter with Flow through Chamber", "Nos.", None),
    ]
    for r, serial, desc, unit, fmt in rows:
        _put(ws, f"A{r}", serial, fmt=fmt, bold=unit is None)
        _put(ws, f"B{r}", desc, bold=unit is None)
        ws.merge_cells(f"B{r}:D{r}")
        if unit:
            _put(ws, f"E{r}", unit)
    _put(ws, "F11", 1, fmt="0.00")
    _put(ws, "G11", 1, fmt="0.00")
    _put(ws, "H11", "All instrument and equipments are mounted on SKID and is in scope of vendor.")
    _put(ws, "H12", "Count excludes loop-powered indicators of the tank gauging system.")
    return _save(wb, salt)


PIPING_HEADER = [("A", "SR. NO.", "A{r}:B{r}"), ("C", "ITEM", "C{r}:D{r}"), ("E", "MATERIAL DESCRIPTION", None),
                 ("F", "PIPE CLASS", None), ("G", "SIZE (INCH)", None), ("H", "SIZE (MM)", None),
                 ("I", "FACE/FINISH", None), ("J", "RATING /SCHDULE", None), ("K", "DIM STD", None),
                 ("L", "QUANTITY (R-0)", None), ("M", "QUANTITY (R-1)", None), ("N", "CONT.", None),
                 ("O", "UNIT", None), ("P", "REMARK", None), ("Q", "Delta", None)]


def piping(salt: str | None = None) -> bytes:
    """Attribute-rich MTO: printed-page title blocks, the header repeated on each page, merged item cells,
    revision quantities R-0 / R-1, a Delta formula on every row, an R-1 formula, a 20" vs 450 mm row."""
    wb = Workbook()
    cover = wb.active
    cover.title = "Cover Page"
    _put(cover, "A3", "PIPING BULK MATERIAL TAKE OFF", bold=True)
    ws = wb.create_sheet("COT")

    def title_block(r0: int, page: int):
        _put(ws, f"A{r0}", "CLIENT : -", bold=True)
        _put(ws, f"F{r0}", "Project Title: - Crude Oil Terminal", bold=True)
        _put(ws, f"A{r0 + 2}", "EPC :-", bold=True)
        _put(ws, f"F{r0 + 2}", "DOCUMENT TITLE : PIPING BULK MATERIAL TAKE OFF (COT)", bold=True)
        _put(ws, f"O{r0 + 2}", "Date : 02-09-2023")
        _put(ws, f"O{r0 + 3}", "Rev :  1")
        _put(ws, f"O{r0 + 4}", f"Page : {page} of 2")

    def header(r: int):
        for col, name, merge in PIPING_HEADER:
            _put(ws, f"{col}{r}", name, bold=True)
            if merge:
                ws.merge_cells(merge.format(r=r))

    def item(r: int, serial, it, mat, cls, inch, mm, face, rating, std, unit, r0=None, r1=None, remark=None):
        _put(ws, f"A{r}", serial, fmt="@")
        ws.merge_cells(f"A{r}:B{r}")
        _put(ws, f"C{r}", it)
        ws.merge_cells(f"C{r}:D{r}")
        for col, v in zip("EFGHIJKO", [mat, cls, inch, mm, face, rating, std, unit], strict=True):
            _put(ws, f"{col}{r}", v, fmt="# ?/?" if col == "G" and isinstance(v, float) else None)
        _put(ws, f"N{r}", 0)
        if r0 is not None:
            _put(ws, f"L{r}", r0)
        if r1 is not None:
            _put(ws, f"M{r}", r1)
        if remark:
            _put(ws, f"P{r}", remark)

    title_block(1, 1)
    header(6)
    item(7, "1.1", "PIPE", "A 106 GR. B, SMLS", "A1A", 0.5, 15, "PE", "SCH 160", "B 36.10", "MTR")
    item(8, "1.2", "PIPE", "A 106 GR. B, SMLS", "A1A", 0.75, 20, "PE", "SCH 160", "B 36.10", "MTR")
    item(9, "1.3", "PIPE", "A 672 GR. B60 CL 12, EFSW", "A1A", "20 (H)", 450, "BE", "SCH STD", "B 36.10", "MTR",
         remark="HOLD")
    item(10, "2.1", "WN FLANGE", "A 105", "A1A", 2.0, 50, "RF, 125AARH", "150#", "B 16.5", "NOS")
    title_block(11, 2)
    header(16)
    item(17, "9.1", "BLIND FLANGE", "A 105", "A1A", 0.75, 20, "RF, 125AARH", "150#", "B 16.5", "NOS", 33, 56)
    item(18, "9.2", "BLIND FLANGE", "A 105", "A1A", 6.0, 150, "RF, 125AARH", "150#", "B 16.5", "NOS", 27, "=0+27",
         remark="HOLD")
    item(19, "9.3", "BLIND FLANGE", "A 105", "A93A", 8.0, 200, "RF, 125AARH", "150#", "B 16.5", "NOS")
    for r in range(7, 20):
        _put(ws, f"Q{r}", f"=M{r}-L{r}")
    return _save(wb, salt)


def tank(salt: str | None = None) -> bytes:
    """BID vs POST-BID comparison in per-tank blocks (group header row 2, block title between it and the column
    header, a repeated sub-header per block, SUM / quantity / total-weight rows, a #REF! formula) plus a
    weight-breakup sheet with drawing numbers in the titles and an empty WEIGHT(kg) column."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    _put(ws, "C2", "BID", bold=True)
    ws.merge_cells("C2:D2")
    _put(ws, "E2", "POST BID ( NOW)", bold=True)
    ws.merge_cells("E2:F2")
    _put(ws, "A3", "Crude oil 66 M Dia x 20 M Height", bold=True)
    ws.merge_cells("A3:C3")

    def sub_header(r: int, full: bool = True):
        _put(ws, f"C{r}", "Wt in kg")
        _put(ws, f"D{r}", "Material")
        if full:
            _put(ws, f"E{r}", "Wt in kg")
            _put(ws, f"F{r}", "Material")
        _put(ws, f"G{r}", "REMARKS")

    sub_header(4)
    block1 = [(5, "Shell plates 36 thk x 66000 dia x 2500 ht", 148365, 141107.84),
              (6, "Shell plates 30 thk x 66000 dia x 2500 ht", 123795, 122129.7),
              (7, "Curb angle 100 x100 x 10 Thk", 3100, 3133.9),
              (8, "Lug supports with anchor bolts", 3500, None)]
    for r, desc, bid, post in block1:
        _put(ws, f"A{r}", desc)
        ws.merge_cells(f"A{r}:B{r}")
        _put(ws, f"C{r}", bid, fmt="#,##0")
        _put(ws, f"D{r}", "SA 537 CL 1")
        if post is not None:
            _put(ws, f"E{r}", post, fmt="#,##0.00")
    _put(ws, "G6", "Shell plate width changed as per latest GAD.")
    _put(ws, "I9", "=E10/1000")
    _put(ws, "K9", "=#REF!/1000")
    _put(ws, "A10", "Weight for one tank")
    ws.merge_cells("A10:B10")
    _put(ws, "C10", "=SUM(C5:C9)")
    _put(ws, "E10", "=SUM(E5:E9)")
    _put(ws, "A11", "Quantity")
    _put(ws, "C11", 12)
    _put(ws, "E11", 12)
    _put(ws, "A12", "Total weight")
    _put(ws, "C12", "=C10*C11")
    _put(ws, "E12", "=E10*E11")
    _put(ws, "A15", "Surge Relief storage Tanks 16 M Dia x 11.25 M Height", bold=True)
    ws.merge_cells("A15:C15")
    sub_header(17, full=False)
    _put(ws, "B18", "Shell plates 12 thk x 16000 dia x 2090 ht")
    _put(ws, "C18", 9478)
    _put(ws, "E18", 9253.86)
    _put(ws, "B19", "Cone Roof 6 thk")
    _put(ws, "C19", 9840)

    wt = wb.create_sheet("COT tank weight")
    _put(wt, "A1", "Weight Beakup- COT", bold=True)
    wt.merge_cells("A1:C1")
    for col, name in zip("ABC", ["Sl No.", "TITTLE", "WEIGHT(kg)"], strict=True):
        _put(wt, f"{col}2", name, bold=True)
    titles = ["BOTTOM PLATE LAYOUT AND DETAILS(020-T-1001 ~ 1012 )",
              " SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1012 ) ",
              "ROOF PLATE LAYOUT AND DETAILS (020-T-2001)"]
    for k, t in enumerate(titles, start=1):
        _put(wt, f"A{k + 2}", k)
        _put(wt, f"B{k + 2}", t)
    _put(wt, "B6", "Total Weight", bold=True)
    return _save(wb, salt)


ALL = {"civil": civil, "electrical": electrical, "instrumentation": instrumentation, "piping": piping, "tank": tank}
