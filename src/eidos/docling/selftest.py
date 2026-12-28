"""Synthetic engineering sheet for checking Docling accuracy (no client data): two schematics, a legend, notes,
a line-list table, a small ROTATED (landscape) revision table and a title block. Used by `eidos docling-check
--sheet` to compare the standard pipeline with the VLM pipeline (e.g. granite_docling_v2_500m)."""

from __future__ import annotations

import pymupdf

PROBES = {
    "schematic tags": ["P-8213B", "T-8201", "FA-8201"],
    "legend": ["CENTRIFUGAL PUMP", "PRESSURE SAFETY VALVE"],
    "notes": ["PSV-8202 SET PRESSURE", "DO NOT OPERATE WITHOUT FLAME ARRESTOR"],
    "line-list table": ["8201-P-002", "B2C"],
    "rotated landscape table": ["ISSUED FOR TENDER", "REVISED AS PER COMMENTS"],
    "title block": ["ZZ01-020-81-41-34213", "OILY WASTE TRANSFER"],
}


def sheet_pdf() -> bytes:
    doc = pymupdf.open(); pg = doc.new_page(width=1191, height=842)
    T = lambda x, y, s, fs=7, rot=0: pg.insert_text((x, y), s, fontsize=fs, rotate=rot)
    pg.draw_rect(pymupdf.Rect(15, 15, 1176, 827), width=1.2)
    # schematic 1 (pump train) and schematic 2 (tank + vent)
    for (x0, y0, title, tags) in ((40, 60, "SCHEMATIC-1 PUMP TRAIN", ["P-8213A", "P-8213B", "FV-8201"]),
                                  (40, 420, "SCHEMATIC-2 TANK VENT SYSTEM", ["T-8201", "FA-8201", "PSV-8202"])):
        pg.draw_rect(pymupdf.Rect(x0, y0, x0 + 560, y0 + 320), width=0.8)
        for i, tag in enumerate(tags):
            cx = x0 + 100 + i * 170; pg.draw_circle((cx, y0 + 160), 28); T(cx - 22, y0 + 205, tag, 8)
            if i: pg.draw_line((cx - 142, y0 + 160), (cx - 28, y0 + 160), width=1.2)
        T(x0 + 170, y0 + 300, title, 10)
    # legend (symbols + descriptions)
    lx, ly = 640, 60; T(lx, ly, "LEGEND", 10)
    for i, (sym, desc) in enumerate([("O", "CENTRIFUGAL PUMP"), ("[X]", "CONTROL VALVE"), ("--//--", "INSTRUMENT SIGNAL"),
                                     ("(FA)", "FLAME ARRESTOR"), ("PSV", "PRESSURE SAFETY VALVE")]):
        y = ly + 22 + i * 18; pg.draw_rect(pymupdf.Rect(lx, y - 12, lx + 60, y + 4), width=0.5); T(lx + 6, y, sym, 7); T(lx + 70, y, desc, 7)
    # notes
    nx, ny = 640, 200; T(nx, ny, "NOTES:", 10)
    for i, n in enumerate(["1. ALL DIMENSIONS ARE IN MM UNLESS OTHERWISE NOTED.", "2. PSV-8202 SET PRESSURE 3.5 KG/CM2G.",
                           "3. WARNING: DO NOT OPERATE WITHOUT FLAME ARRESTOR FA-8201."]):
        T(nx, ny + 18 + i * 14, n, 7)
    # normal table (line list)
    tx, ty = 640, 290; T(tx, ty, "LINE LIST", 9)
    rows = [("LINE NO", "SIZE", "SPEC", "SERVICE"), ("8201-P-001", "4\"", "A1A", "OILY WATER"), ("8201-P-002", "3\"", "A1A", "OILY WATER"), ("8202-V-010", "2\"", "B2C", "VENT")]
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            x = tx + c * 120; y = ty + 8 + r * 18
            pg.draw_rect(pymupdf.Rect(x, y, x + 120, y + 18), width=0.5); T(x + 4, y + 13, cell, 7)
    # small ROTATED landscape table (text rotated 90 degrees)
    rx, ry = 1080, 420
    rrows = [("REV", "DATE", "DESCRIPTION"), ("0", "12.01.24", "ISSUED FOR TENDER"), ("1", "05.03.24", "REVISED AS PER COMMENTS")]
    for r, row in enumerate(rrows):
        for c, cell in enumerate(row):
            x0 = rx - r * 18; y0 = ry + c * 110
            pg.draw_rect(pymupdf.Rect(x0 - 18, y0, x0, y0 + 110), width=0.5); T(x0 - 5, y0 + 105, cell, 7, 90)
    # title block
    pg.draw_rect(pymupdf.Rect(640, 700, 1176, 827), width=0.8)
    T(650, 730, "DRAWING NO.: ZZ01-020-81-41-34213   REV: 1", 9); T(650, 760, "TITLE: P&ID OWS-2 OILY WASTE TRANSFER SYSTEM", 9)
    T(650, 790, "PREPARED: AB   CHECKED: CD   APPROVED: EF", 8)
    return doc.tobytes()


def found(doc: dict) -> dict[str, list[tuple[str, bool]]]:
    """Which probe strings appear in the DoclingDocument (texts and table cells)."""
    text = " ".join(t.get("text", "") for t in doc.get("texts", []))
    cells = " ".join(c.get("text", "") for t in doc.get("tables", []) for c in t.get("data", {}).get("table_cells", []))
    blob = (text + " " + cells).upper()
    return {k: [(p, p.upper() in blob) for p in v] for k, v in PROBES.items()}
