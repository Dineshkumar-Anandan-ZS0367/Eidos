"""Synthetic workbook + helpers for package P tests (imported by conftest and the tests; unique module name so
it does not collide with other suites' conftest modules in a combined run)."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"


# ------------------------------------------------------------------------------------------ synthetic workbook
def png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (24, 12), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def build_workbook(path: Path) -> Path:
    """'General Civil' (name with a space, so references to it are quoted) + 'Summary' with cross-sheet formulas.

    General Civil: A1:F1 merged bold title on an RGB fill; header row 3 bold on a theme fill with thin borders;
    items rows 4..8 (serial "0.0" format, D5 "#,##0.00"), D/E location quantities, F = SUM(Dn:En), F9 = SUM(F4:F8);
    B7:B8 merged; row 6 hidden; column G hidden; column B 40 wide; freeze panes A4; an image at H2.
    Summary: B2 = 'General Civil'!F9*2, B3 = SUM('General Civil'!D4:D8), B4 = B2+1, B5 = text literal "D4",
    B6 = LOG10(10)."""
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Border, Color, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "General Civil"
    ws["A1"] = "CSA BOQ - viewer synthetic"
    ws["A1"].font = Font(bold=True, color="FF1F3864", size=14)
    ws["A1"].fill = PatternFill("solid", start_color="FFFFC000", end_color="FFFFC000")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.merge_cells("A1:F1")
    thin = Side(style="thin", color="FF000000")
    theme_fill = PatternFill("solid", fgColor=Color(theme=4, tint=0.3999755851924192))
    for col, h in zip("ABCDEF", ("Sl", "Description", "Unit", "ADMIN BLDG", "WARE HOUSE", "Total"), strict=True):
        c = ws[f"{col}3"]
        c.value = h
        c.font = Font(bold=True, italic=col == "B", underline="single" if col == "C" else None)
        c.fill = theme_fill
        c.border = Border(top=thin, bottom=thin, left=thin, right=thin)
        c.alignment = Alignment(wrap_text=True)
    items = [(4, 1.0, "PCC 1:4:8", "Cum"), (5, 2.1, "RCC M25", "Cum"), (6, 2.2, "Hidden row item", "MT"),
             (7, 3.0, "Two-row merged item", "Nos"), (8, None, None, None)]
    for r, serial, desc, unit in items:
        if serial is not None:
            ws[f"A{r}"] = serial
            ws[f"A{r}"].number_format = "0.0"
        if desc:
            ws[f"B{r}"] = desc
            ws[f"B{r}"].alignment = Alignment(indent=1)
        if unit:
            ws[f"C{r}"] = unit
        ws[f"F{r}"] = f"=SUM(D{r}:E{r})"
    ws["D5"].number_format = "#,##0.00"
    ws["F9"] = "=SUM(F4:F8)"
    ws["B9"] = "Total"
    ws.merge_cells("B7:B8")
    ws.row_dimensions[6].hidden = True
    ws.row_dimensions[3].height = 30
    ws.column_dimensions["B"].width = 40
    ws.column_dimensions["G"].hidden = True
    ws["H4"] = "remark"
    ws.freeze_panes = "A4"
    ws.add_image(XLImage(io.BytesIO(png_bytes())), "H2")
    sm = wb.create_sheet("Summary")
    sm["A1"] = "Summary"
    sm["B2"] = "='General Civil'!F9*2"
    sm["B3"] = "=SUM('General Civil'!$D$4:$D$8)"
    sm["B4"] = "=B2+1"
    sm["B5"] = '=IF(A1="x","D4","")'
    sm["B6"] = "=LOG10(10)"
    wb.save(path)
    return path



def run_req(req_id: str, **options):
    from eidos.copilot import graph

    return graph.run_requirement(req_id, [str(uuid.uuid4())], options=options or None)
