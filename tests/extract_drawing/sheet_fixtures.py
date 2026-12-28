"""Synthetic multi-drawing sheets (pymupdf) for the sheet segmentation tests. No real documents.

draw_multiview_sheet  A1 sheet: GROUND FLOOR PLAN / TERRACE PLAN (+ nested DETAIL 2) / FRONT ELEVATION /
                      SECTION A-A (framed), DETAIL 1 (no frame, ink only), one unlabelled framed panel,
                      FINISHES SCHEDULE (grid), KEY PLAN, NOTES, LEGEND, revision table, title block,
                      section-cut markers "A" / "A" on the plan, a detail bubble "1" + "SEE DETAIL 1",
                      "NOTE 3" inside the plan and one stray text line (residual).
draw_xref_sheet       A3 sheets for cross-sheet references (A/7-31-0021 -> DETAIL A on the other sheet).
"""

from __future__ import annotations

import pymupdf as fitz

A1 = (2384.0, 1684.0)
A3 = (1191.0, 842.0)
STRAY_TEXT = "ALL LEVELS ARE IN METRES"


def _t(page, x, y, text, size=10.0):
    page.insert_text((x, y), text, fontsize=size, fontname="helv")


def _rect(page, x0, y0, x1, y1, width=1.0):
    page.draw_rect(fitz.Rect(x0, y0, x1, y1), width=width)


def _centered(page, cx, y, text, size):
    w = fitz.get_text_length(text, fontname="helv", fontsize=size)
    _t(page, cx - w / 2, y, text, size)


def _label(page, x0, x1, y, text, scale=None, size=14):
    cx = (x0 + x1) / 2
    _centered(page, cx, y, text, size)
    w = fitz.get_text_length(text, fontname="helv", fontsize=size)
    page.draw_line((cx - w / 2, y + 3), (cx + w / 2, y + 3), width=0.8)  # underline
    if scale:
        _centered(page, cx, y + 18, scale, 10)


def draw_multiview_sheet(page):
    W, H = A1
    _rect(page, 20, 20, W - 20, H - 20, 2.0)  # sheet border
    # ---- GROUND FLOOR PLAN (framed): rooms, section cut A-A, detail bubble 1, NOTE 3 reference, a tag
    _rect(page, 60, 60, 700, 620)
    _rect(page, 120, 120, 640, 560, 2.0)
    page.draw_line((380, 120), (380, 560), width=1.5)
    page.draw_line((120, 340), (380, 340), width=1.5)
    page.draw_line((92, 300), (668, 300), width=0.6, dashes="[6 3] 0")
    _t(page, 76, 304, "A", 12)
    _t(page, 674, 304, "A", 12)
    page.draw_circle((520, 200), 14)
    _t(page, 516.5, 204, "1", 11)
    _t(page, 540, 204, "SEE DETAIL 1", 9)
    _t(page, 140, 590, "WATERPROOFING AS PER NOTE 3", 9)
    _t(page, 420, 450, "FCU-101", 9)
    _label(page, 60, 700, 650, "GROUND FLOOR PLAN", "SCALE 1:100")
    # ---- TERRACE PLAN (framed) with a nested, labelled inset
    _rect(page, 760, 60, 1400, 620)
    page.draw_polyline([(820, 120), (1100, 120), (1100, 360), (820, 360), (820, 120)], width=1.5)
    page.draw_line((820, 240), (1100, 240), width=0.8)
    _t(page, 840, 180, "FCU-102", 9)
    _rect(page, 1150, 380, 1350, 540)
    page.draw_circle((1250, 460), 40)
    page.draw_line((1170, 400), (1330, 520), width=0.8)
    _label(page, 1150, 1350, 568, "DETAIL 2", size=11)
    _label(page, 760, 1400, 650, "TERRACE PLAN", "SCALE 1:100")
    # ---- FRONT ELEVATION (framed)
    _rect(page, 1460, 60, 1920, 620)
    _rect(page, 1520, 260, 1860, 560, 1.5)
    page.draw_polyline([(1500, 260), (1690, 120), (1880, 260)], width=1.5)
    for x in (1570, 1700, 1800):
        _rect(page, x, 330, x + 40, 400, 0.8)
    _label(page, 1460, 1920, 650, "FRONT ELEVATION", "SCALE 1:100")
    # ---- SECTION A-A (framed)
    _rect(page, 60, 720, 700, 1180)
    page.draw_polyline([(120, 1100), (640, 1100), (640, 820), (380, 780), (120, 820), (120, 1100)], width=1.5)
    page.draw_line((120, 960), (640, 960), width=1.0)
    _t(page, 400, 1000, "+3.000", 9)
    _label(page, 60, 700, 1210, "SECTION A-A", "SCALE 1:50")
    # ---- DETAIL 1: drawn WITHOUT a frame (ink clusters only)
    page.draw_polyline([(820, 760), (1080, 760), (1080, 980), (820, 980), (820, 760)], width=1.5)
    for k in range(8):
        page.draw_line((820 + 30 * k, 980), (850 + 30 * k, 760), width=0.4)
    page.draw_circle((950, 1060), 40)
    page.draw_line((820, 1120), (1080, 1120), width=0.8)
    _t(page, 900, 1140, "150 THK", 9)
    _label(page, 820, 1080, 1180, "DETAIL 1", "SCALE 1:20")
    # ---- one unlabelled framed panel
    _rect(page, 1160, 720, 1440, 1100)
    page.draw_line((1180, 740), (1420, 1080), width=0.8)
    page.draw_line((1420, 740), (1180, 1080), width=0.8)
    page.draw_circle((1300, 910), 60)
    # ---- FINISHES SCHEDULE (grid, label above)
    _centered(page, 1730, 738, "FINISHES SCHEDULE", 14)
    x0, y0, x1, y1 = 1540, 750, 1920, 960
    _rect(page, x0, y0, x1, y1, 0.8)
    for x in (1660, 1790):
        page.draw_line((x, y0), (x, y1), width=0.5)
    for y in (792, 834, 876, 918):
        page.draw_line((x0, y), (x1, y), width=0.5)
    rows = [("ROOM", "FLOOR", "WALL"), ("LIVING", "VITRIFIED", "EMULSION"), ("KITCHEN", "ANTI-SKID", "GLAZED"),
            ("TOILET", "ANTI-SKID", "GLAZED"), ("TERRACE", "IPS", "TEXTURED")]
    for i, r in enumerate(rows):
        for x, t in zip((1548, 1668, 1798), r, strict=True):
            _t(page, x, y0 + 26 + 42 * i, t, 10)
    # ---- stray annotation outside every view (residual)
    _t(page, 80, 1420, STRAY_TEXT, 9)
    # ---- right column: NOTES, LEGEND, KEY PLAN, revision table, title block
    _t(page, 1980, 70, "NOTES:", 12)
    notes = ["1. ALL DIMENSIONS ARE IN MM UNLESS NOTED OTHERWISE.", "2. DO NOT SCALE THE DRAWING.",
             "3. WATERPROOFING SHALL BE APPLIED TO ALL WET AREAS.", "4. REFER STRUCTURAL DRAWINGS FOR RCC WORK."]
    for i, n in enumerate(notes):
        _t(page, 1980, 92 + 16 * i, n, 9)
    _t(page, 1980, 260, "LEGEND", 12)
    for i, t in enumerate(["FT FLOOR TRAP", "WC WATER CLOSET", "WB WASH BASIN"]):
        y = 282 + 18 * i
        page.draw_circle((1987, y - 3), 4)
        _t(page, 2000, y, t, 9)
    _rect(page, 1980, 420, 2340, 640)
    _rect(page, 2040, 470, 2200, 600, 0.6)
    page.draw_rect(fitz.Rect(2100, 500, 2160, 560), width=0.6, fill=(0.3, 0.3, 0.3))
    _label(page, 1980, 2340, 668, "KEY PLAN", size=12)
    # revision table (rows grow upwards from the header)
    gx0, gx1 = 1960, 2364
    _rect(page, gx0, 1180, gx1, 1252, 0.6)
    for x in (1990, 2060, 2240, 2280, 2320):
        page.draw_line((x, 1180), (x, 1252), width=0.4)
    for y in (1204, 1228):
        page.draw_line((gx0, y), (gx1, y), width=0.4)
    for x, t in ((1964, "REV"), (1994, "DATE"), (2064, "DESCRIPTION"), (2244, "BY"), (2284, "CHKD"),
                 (2324, "APPD")):
        _t(page, x, 1246, t, 9)
    for y, rev, date, desc in ((1222, "A", "01.02.2024", "ISSUED FOR APPROVAL"),
                               (1198, "0", "15.03.2024", "ISSUED FOR CONSTRUCTION")):
        _t(page, 1968, y, rev, 9)
        _t(page, 1994, y, date, 9)
        _t(page, 2064, y, desc, 9)
        for x, s in ((2244, "AB"), (2284, "CD"), (2324, "EF")):
            _t(page, x, y, s, 9)
    # title block
    _rect(page, 1960, 1280, 2364, 1664, 1.0)
    for y in (1340, 1400, 1480, 1560, 1610):
        page.draw_line((1960, y), (2364, y), width=0.5)
    page.draw_line((2060, 1280), (2060, 1664), width=0.5)
    page.draw_line((2250, 1560), (2250, 1664), width=0.5)
    _t(page, 1966, 1315, "CLIENT", 9)
    _t(page, 2066, 1315, "CITY HOUSING BOARD", 10)
    _t(page, 1966, 1375, "PROJECT", 9)
    _t(page, 2066, 1375, "RESIDENTIAL BLOCK B", 10)
    _t(page, 1966, 1445, "TITLE", 9)
    _t(page, 2066, 1435, "ARCHITECTURAL GENERAL", 10)
    _t(page, 2066, 1450, "ARRANGEMENT DRAWINGS", 10)
    _t(page, 1966, 1525, "DRAWING NO.", 9)
    _t(page, 2066, 1525, "AR-B-101-0001", 10)
    _t(page, 1966, 1590, "SCALE", 9)
    _t(page, 2066, 1590, "AS SHOWN", 10)
    _t(page, 2256, 1590, "REV", 9)
    _t(page, 2300, 1590, "0", 10)
    _t(page, 1966, 1640, "SHEET", 9)
    _t(page, 2066, 1640, "1 OF 1", 10)


def draw_raster_copy(dst_page, src_page, dpi: int = 110):
    """Image-only copy of a page: no text layer, no vector paths (what a scan looks like to the pipeline)."""
    pix = src_page.get_pixmap(dpi=dpi)
    dst_page.insert_image(dst_page.rect, stream=pix.tobytes("png"))


def draw_xref_sheet(page, which: int):
    """1: PLAN with callouts A/7-31-0021 (-> sheet 2), SEE DETAIL B (same sheet), SEE DETAIL Z (missing),
    C/7-31-0021 (two candidates) and CONT. ON SHEET 7-31-0021; plus DETAIL B.
    2: DETAIL A and DETAIL C.   3: another DETAIL C (same document 7-31-0021)."""
    W, H = A3
    _rect(page, 20, 20, W - 20, H - 20, 1.5)
    if which == 1:
        _rect(page, 80, 80, 640, 560)
        page.draw_polyline([(140, 140), (580, 140), (580, 500), (140, 500), (140, 140)], width=1.2)
        _t(page, 200, 220, "A/7-31-0021", 9)
        _t(page, 200, 260, "SEE DETAIL B", 9)
        _t(page, 200, 300, "SEE DETAIL Z", 9)
        _t(page, 200, 340, "C/7-31-0021", 9)
        _t(page, 200, 380, "CONT. ON SHEET 7-31-0021", 9)
        _label(page, 80, 640, 590, "PLAN", size=12)
        _rect(page, 720, 80, 1080, 420)
        page.draw_circle((900, 250), 80)
        _label(page, 720, 1080, 450, "DETAIL B", size=12)
    elif which == 2:
        _rect(page, 80, 80, 520, 460)
        page.draw_circle((300, 270), 90)
        _label(page, 80, 520, 490, "DETAIL A", size=12)
        _rect(page, 640, 80, 1080, 460)
        page.draw_line((660, 100), (1060, 440), width=1.0)
        _label(page, 640, 1080, 490, "DETAIL C", size=12)
    else:
        _rect(page, 80, 80, 520, 460)
        page.draw_line((100, 100), (500, 440), width=1.0)
        _label(page, 80, 520, 490, "DETAIL C", size=12)


SLD_VIEW = (60, 60, 2060, 1460)


def draw_sld_sheet(page):
    """A1 sheet with one large framed SINGLE LINE DIAGRAM view (tiled by the VLM stage) + a LEGEND column."""
    W, H = A1
    _rect(page, 20, 20, W - 20, H - 20, 2.0)
    x0, y0, x1, y1 = SLD_VIEW
    _rect(page, x0, y0, x1, y1)
    page.draw_line((200, 300), (1900, 300), width=2.0)  # bus bar
    for x in (400, 1000, 1600):
        page.draw_line((x, 300), (x, 900), width=1.0)
        page.draw_circle((x, 950), 50)
    _label(page, x0, x1, 1490, "SINGLE LINE DIAGRAM")
    _t(page, 2120, 80, "LEGEND", 12)
    for i, t in enumerate(["CENTRIFUGAL PUMP", "LT LEVEL TRANSMITTER"]):
        _t(page, 2120, 102 + 18 * i, t, 9)


def page_input(page, rules: dict, reader: str = "drawing", raster: bool = True, context: dict | None = None):
    """pymupdf page -> PageInput exactly as the drawing stage builds it (words, vectors, raster)."""
    from eidos.extract.readers._layout import PageInput, params, words_from_json
    from eidos.extract.readers._persist import vector_inputs
    from eidos.extract.segment.raster import render_pdf_page

    seg = {**params(rules.get("view_labels")), **params(rules.get("sheet_segmentation"))}
    wj = {"words": [list(w[:8]) for w in page.get_text("words")]}
    segments, shapes = vector_inputs(page, params(rules.get("drawing_zones")).get("vector_lines", {}), seg)
    pi = PageInput(1, page.rect.width, page.rect.height, words_from_json(wj), [], segments,
                   context or {"reader": reader}, rects=shapes["rects"], circles=shapes["circles"])
    if raster:
        pi.raster = render_pdf_page(page, seg.get("raster_dpi", 100), seg.get("max_raster_px", 7000))
    return pi


# Views of a civil/structural sheet separated only by whitespace (no frames), titles underlined below each
# view, dimension lines that bridge neighbouring views, a NOTES column and a title block. In a drawing set the
# same titles ("PLAN", "SECTION A-A", "NOTES:") repeat on most sheets, so triage lists them as boilerplate.
UNFRAMED_VIEWS = {
    "PILE CAP PLAN": (120, 110, 700, 520),
    "SECTION A-A": (820, 140, 1560, 300),
    "SECTION B-B": (820, 420, 1560, 560),
    "SECTION C-C": (120, 700, 520, 1000),
    "VIEW D-D": (620, 780, 820, 1000),
    "VIEW E-E": (920, 780, 1120, 1000),
    "DETAIL-B": (1220, 800, 1360, 1000),
    "SECTION X-X (TYP)": (1440, 700, 1720, 1000),
    "R/F DETAIL FOR PILE CAP": (120, 1150, 640, 1440),
    "PILE LAYOUT FOR CRUDE OIL TANKS": (760, 1130, 1500, 1440),
}
UNFRAMED_BOILERPLATE = ["PILE CAP PLAN", "SECTION A-A", "SECTION B-B", "SECTION C-C", "VIEW D-D", "VIEW E-E",
                        "DETAIL-B", "NOTES:"]


def draw_unframed_views_sheet(page):
    W, H = A1
    _rect(page, 20, 20, W - 20, H - 20, 2.0)  # sheet border
    for i, (name, (x0, y0, x1, y1)) in enumerate(UNFRAMED_VIEWS.items()):
        w, h = x1 - x0, y1 - y0
        if i % 3 == 0:  # plan-like: outline + inner members + hatching
            _rect(page, x0, y0, x1, y1, 1.5)
            _rect(page, x0 + w * 0.2, y0 + h * 0.2, x1 - w * 0.2, y1 - h * 0.2, 0.8)
            for k in range(1, 6):
                page.draw_line((x0 + w * k / 6, y0), (x0 + w * k / 6, y1), width=0.4)
            page.draw_circle(((x0 + x1) / 2, (y0 + y1) / 2), min(w, h) * 0.15)
        elif i % 3 == 1:  # section profile: ground line, slopes, levels
            page.draw_polyline([(x0, y0 + h * 0.3), (x0 + w * 0.3, y1), (x1 - w * 0.3, y1), (x1, y0 + h * 0.3)],
                               width=1.5)
            page.draw_line((x0, y0 + h * 0.3), (x1, y0 + h * 0.3), width=0.6)
            for k in range(5):
                page.draw_line((x0 + w * (k + 1) / 6, y0), (x0 + w * (k + 1) / 6, y0 + h * 0.25), width=0.5)
                _t(page, x0 + w * (k + 1) / 6 + 3, y0 + 10, f"+{k + 7}.{k}0", 6)
        else:  # small detail: box, bars, leader
            _rect(page, x0 + w * 0.1, y0, x1 - w * 0.1, y1 - h * 0.1, 1.2)
            for k in range(4):
                page.draw_line((x0 + w * 0.15, y0 + h * (k + 1) / 5), (x1 - w * 0.15, y0 + h * (k + 1) / 5), width=0.4)
            page.draw_line((x1 - w * 0.1, y0 + h * 0.5), (x1 + 10, y0 + h * 0.4), width=0.4)
        _t(page, x0 + 4, y1 - 4, "150 THK", 6)
        _label(page, x0, x1, y1 + 32, name, size=12)
    # dimension lines bridging the bottom-row views (one ink blob for the XY-cut)
    page.draw_line((120, 1012), (1720, 1012), width=0.5)
    page.draw_line((820, 590), (820, 760), width=0.5)
    # notes column + title block
    _t(page, 1880, 80, "NOTES:", 12)
    for i in range(12):
        _t(page, 1880, 104 + 16 * i, f"{i + 1}. ALL DIMENSIONS ARE IN MM UNLESS OTHERWISE NOTED, CLAUSE {i + 1}.", 8)
    _rect(page, 1860, 1380, 2364, 1664, 1.0)
    for y in (1440, 1520, 1600):
        page.draw_line((1860, y), (2364, y), width=0.5)
    _t(page, 1870, 1420, "CLIENT", 9)
    _t(page, 1960, 1420, "CRUDE OIL TERMINAL", 10)
    _t(page, 1870, 1500, "TITLE", 9)
    _t(page, 1960, 1500, "PILE LAYOUT AND DETAILS", 10)
    _t(page, 1870, 1580, "DRAWING NO.", 9)
    _t(page, 1960, 1580, "B224-020-81-41-0001", 10)
    _t(page, 1870, 1640, "SHEET", 9)
    _t(page, 1960, 1640, "1 OF 1", 10)
