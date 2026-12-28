"""Synthetic tender-pack PDFs imitating the real printed TOC layout (see docs/BUILD_PLAN.md reference
observations): repeated header per TOC page, Document Number | Rev. | Document Title | Page Number,
wrapped doc numbers and titles, link annotations, "(Deleted)" entries, typos, non-monotonic pages,
red "Page X of N" stamps. Plus a DoclingDocument JSON builder mimicking Docling's table output."""

from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

A4 = (595, 842)
A3L = (1191, 842)
FS = 8
LH = 11
GAP = 7
COL_X = {"doc_number": 40, "revision": 150, "title": 185, "page": 520}
COL_SPAN = {"doc_number": (38, 140), "revision": (148, 175), "title": (183, 500), "page": (505, 575)}
HEADER = [("Document Number", 40), ("Rev.", 150), ("Document Title", 185), ("Page Number", 505)]


@dataclass
class Row:
    doc_lines: list[str]
    rev: str
    title_lines: list[str]
    page: str
    link: int | None = None  # target file page (1-based)
    page_pos: str = "top"  # top | middle
    # filled by the renderer
    toc_page: int = 0
    cell_boxes: dict = field(default_factory=dict)


def toc_rows(typo_page: bool = True, links: bool = True) -> list[list[Row]]:
    """Rows for TOC pages 2 and 3 of the 14-page synthetic pack."""
    p2 = [
        Row(["B224-020-81-41-", "34213"], "0", ["PIPING AND INSTRUMENTATION DIAGRAM", "FOR CRUDE UNIT (P & ID)"], "4", 4),
        # printed page typo "5" - the link annotation points to the real start (6)
        Row(["B224-020-81-41-DS-", "8210"], "1", ["DATA SHEET FOR CENTRIFUGAL PUMP"], "5" if typo_page else "6", 6),
        Row(["6-52-0014"], "4", ["STANDARD SPECIFICATION FOR FALME", "ARRESTOR"], "7", 7, page_pos="middle"),
        Row(["6-81-0133"], "0", ["(Deleted) INSPECTION AND TEST PLAN FOR VALVES"], "9", 9),
        Row(["7-75-0097"], "0", ["STANDARD DRAWING FOR PIPE SUPPORT"], "9", 9),
    ]
    p3 = [
        # TOC says 11 but the job spec really starts on page 12 (off by one)
        Row(["B224-020-16-50-SP-", "9902"], "0", ["JOB SPECIFICATION FOR PIPING"], "11", 11),
        # non-monotonic: listed after page 11
        Row(["B224-020-83-41-LL-", "0001"], "A", ["LIST OF DRAWINGS"], "10", 10),
        Row(["B224-020-16-50-SP-", "9903"], "0", ["SCOPE OF WORK FOR", "DISTRIBUTN SYSTEM"], "13", 13),
    ]
    if not links:
        for r in p2 + p3:
            r.link = None
    return [p2, p3]


def _stamp(page, n: int, total: int):
    page.insert_text((page.rect.width - 140, 20), f"Page {n} of {total}", fontsize=9, color=(1, 0, 0))


def draw_toc_page(page, rows: list[Row], toc_page_no: int, link_offset: int = 0):
    page.insert_text((40, 45), "Click on the Document Title to go to that section of the document", fontsize=8)
    page.insert_text((230, 64), "Table of Contents", fontsize=12)
    y = 92
    for label, x in HEADER:
        page.insert_text((x, y), label, fontsize=FS)
    page.draw_line((36, y + 4), (578, y + 4), width=0.5)
    y += 18
    for r in rows:
        n = max(len(r.doc_lines), len(r.title_lines))
        top = y
        for i in range(n):
            yy = y + i * LH
            if i < len(r.doc_lines):
                page.insert_text((COL_X["doc_number"], yy), r.doc_lines[i], fontsize=FS)
            if i == 0:
                page.insert_text((COL_X["revision"] + 4, yy), r.rev, fontsize=FS)
            if i < len(r.title_lines):
                page.insert_text((COL_X["title"], yy), r.title_lines[i], fontsize=FS)
        py = top if r.page_pos == "top" or n == 1 else top + (n - 1) * LH / 2
        page.insert_text((COL_X["page"], py), r.page, fontsize=FS)
        y0, y1 = top - FS, top + (n - 1) * LH + 3
        r.toc_page = toc_page_no
        r.cell_boxes = {k: (a, y0, b, y1) for k, (a, b) in COL_SPAN.items()}
        if r.link is not None:
            page.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(183, y0, 500, y1),
                              "page": r.link - 1 - link_offset, "to": pymupdf.Point(0, 0)})
        page.draw_line((36, y1 + 2), (578, y1 + 2), width=0.3)
        y += n * LH + GAP


def _text_lines(page, lines: list[tuple[float, float, str, float]]):
    for x, y, t, fs in lines:
        page.insert_text((x, y), t, fontsize=fs)


def _drawing(page, number: str, title: str, rev: str = "0"):
    w, h = page.rect.width, page.rect.height
    page.draw_rect(pymupdf.Rect(20, 20, w - 20, h - 20), width=1)
    page.draw_rect(pymupdf.Rect(w - 420, h - 160, w - 20, h - 20), width=1)
    for i in range(30):  # some vector "diagram"
        page.draw_line((100 + i * 20, 200), (100 + i * 20, 500), width=0.5)
    _text_lines(page, [
        (w - 410, h - 140, "HPCL RAJASTHAN REFINERY LTD", 9),
        (w - 410, h - 120, f"TITLE: {title}", 8),
        (w - 410, h - 95, f"DRAWING NO. {number}", 9),
        (w - 410, h - 75, f"REV {rev}", 8),
        (60, 120, "NOTES: 1. ALL DIMENSIONS ARE IN MM.", 8),
    ])


def target_pages(doc, total: int, offset: int = 0, only: set[int] | None = None) -> None:
    """Content of pack pages 4..14 (offset = pack page of file page 0)."""
    def want(p):
        return only is None or p in only

    def new(pack_no, size=A4):
        pg = doc.new_page(width=size[0], height=size[1])
        _stamp(pg, pack_no, total)
        return pg

    if want(4):
        _drawing(new(4, A3L), "B224-020-81-41-34213", "PIPING AND INSTRUMENTATION DIAGRAM FOR CRUDE UNIT")
    if want(5):
        _drawing(new(5, A3L), "B224-020-81-41-34213", "PIPING AND INSTRUMENTATION DIAGRAM FOR CRUDE UNIT SHEET 2")
    if want(6):
        _text_lines(new(6), [(40, 60, "DATA SHEET FOR CENTRIFUGAL PUMP", 12),
                             (40, 80, "DATA SHEET No. B224-020-81-41-DS-8210 Rev 1", 9),
                             (40, 110, "PROJECT: RAJASTHAN REFINERY   ITEM NO: P-101 A/B   SERVICE: CRUDE CHARGE", 8)])
    if want(7):
        _text_lines(new(7), [(40, 50, "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4", 10),
                             (40, 70, "STANDARD SPECIFICATION FOR FLAME ARRESTOR", 11),
                             (40, 120, "1.0 SCOPE", 9), (40, 135, "This specification covers flame arrestors.", 9),
                             (260, 800, "Page 1 of 2", 9)])
    if want(8):
        _text_lines(new(8), [(40, 50, "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4", 10),
                             (40, 120, "2.0 DESIGN", 9), (260, 800, "Page 2 of 2", 9)])
    if want(9):
        _drawing(new(9, A3L), "7-75-0097", "STANDARD DRAWING FOR PIPE SUPPORT")
    if want(10):
        _text_lines(new(10), [(40, 60, "LIST OF DRAWINGS", 12), (40, 80, "DOCUMENT No. B224-020-83-41-LL-0001", 9),
                              (40, 110, "1  B224-020-81-41-34213  P&ID CRUDE UNIT", 8)])
    if want(11):
        _text_lines(new(11), [(40, 60, "2  B224-020-81-41-34214  P&ID VACUUM UNIT", 8),
                              (40, 75, "3  B224-020-81-41-34215  P&ID GAS PLANT", 8)])
    if want(12):
        _text_lines(new(12), [(40, 50, "JOB SPECIFICATION No. B224-020-16-50-SP-9902", 10),
                              (40, 70, "JOB SPECIFICATION FOR PIPING", 12), (40, 120, "1.0 GENERAL", 9)])
    if want(13):
        _text_lines(new(13), [(40, 50, "B224-020-16-50-SP-9903", 10),
                              (40, 70, "SCOPE OF WORK FOR DISTRIBUTION SYSTEM", 12)])
    if want(14):
        _text_lines(new(14), [(40, 60, "3.0 SCOPE OF SUPPLY", 9)])


def build_pack(path: str, *, typo_page: bool = True, links: bool = True) -> list[list[Row]]:
    """14-page pack: cover (1), TOC (2-3), documents (4-14)."""
    total = 14
    doc = pymupdf.open()
    cover = doc.new_page(width=A4[0], height=A4[1])
    _stamp(cover, 1, total)
    _text_lines(cover, [(120, 300, "TENDER DOCUMENT", 28), (150, 350, "VOLUME I OF I", 18)])
    doc.new_page(width=A4[0], height=A4[1])
    doc.new_page(width=A4[0], height=A4[1])
    target_pages(doc, total)
    _stamp(doc[1], 2, total)
    _stamp(doc[2], 3, total)
    rows = toc_rows(typo_page=typo_page, links=links)
    draw_toc_page(doc[1], rows[0], 2)
    draw_toc_page(doc[2], rows[1], 3)
    doc.save(path)
    doc.close()
    return rows


def build_slice(path: str) -> list[list[Row]]:
    """Slice of the pack: pack pages 2..7 (TOC + first documents), links lost, page_offset = 1."""
    total = 14
    doc = pymupdf.open()
    doc.new_page(width=A4[0], height=A4[1])
    doc.new_page(width=A4[0], height=A4[1])
    target_pages(doc, total, only={4, 5, 6, 7})
    _stamp(doc[0], 2, total)
    _stamp(doc[1], 3, total)
    rows = toc_rows(typo_page=False, links=False)
    draw_toc_page(doc[0], rows[0], 1)
    draw_toc_page(doc[1], rows[1], 2)
    doc.save(path)
    doc.close()
    return rows


def build_middle_slice(path: str) -> None:
    """No printed TOC: pack pages 1001..1008 of 10705 - drawings + spec pages with own page counters."""
    total = 10705
    doc = pymupdf.open()

    def new(n, size=A4):
        pg = doc.new_page(width=size[0], height=size[1])
        _stamp(pg, 1000 + n, total)
        return pg

    _drawing(new(1, A3L), "B224-020-81-41-34213", "PIPING AND INSTRUMENTATION DIAGRAM CRUDE UNIT")
    _drawing(new(2, A3L), "B224-020-81-41-34214", "PIPING AND INSTRUMENTATION DIAGRAM VACUUM UNIT")
    for i in range(3):
        lines = [(40, 50, "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4", 10), (260, 800, f"Page {i + 1} of 3", 9)]
        if i == 0:
            lines.append((40, 70, "STANDARD SPECIFICATION FOR FLAME ARRESTOR", 11))
        _text_lines(new(3 + i), lines + [(40, 200, f"{i + 1}.0 CLAUSE TEXT", 9)])
    for i in range(2):
        lines = [(40, 300, "QUALITY RECORDS AND CHECKS", 9), (260, 800, f"Page {i + 1} of 2", 9)]
        if i == 0:
            lines.append((40, 260, "INSPECTION AND TEST PLAN FOR VALVES", 12))
        _text_lines(new(6 + i), lines)
    _drawing(new(8, A3L), "7-75-0097", "STANDARD DRAWING FOR PIPE SUPPORT")
    doc.save(path)
    doc.close()


# ---------------------------------------------------------------------------------------------- docling
def docling_json(rows_by_page: list[list[Row]], first_toc_page: int, drop: set[str] | None = None,
                 page_size=A4) -> dict:
    """DoclingDocument JSON for the sliced TOC pages: one table per page, header row + one grid row per
    entry with wrapped lines merged into one cell (what Docling's table structure model produces)."""
    drop = drop or set()
    doc = {"schema_name": "DoclingDocument", "version": "1.0.0", "texts": [], "tables": [], "pictures": [],
           "groups": [], "pages": {}, "body": {"self_ref": "#/body", "children": []}}
    for rows in rows_by_page:
        if not rows:
            continue
        k = rows[0].toc_page - first_toc_page + 1
        doc["pages"][str(k)] = {"size": {"width": page_size[0], "height": page_size[1]}, "page_no": k}
        cells = []
        hy0, hy1 = 84, 95
        for ci, (label, _x) in enumerate(HEADER):
            a, b = list(COL_SPAN.values())[ci]
            cells.append(_cell(label, 0, ci, (a, hy0, b, hy1), header=True))
        ri = 1
        for r in rows:
            dn = " ".join(r.doc_lines)
            if dn in drop:
                continue
            vals = {"doc_number": dn, "revision": r.rev, "title": " ".join(r.title_lines), "page": r.page}
            for ci, key in enumerate(COL_SPAN):
                cells.append(_cell(vals[key], ri, ci, r.cell_boxes[key]))
            ri += 1
        idx = len(doc["tables"])
        doc["tables"].append({
            "self_ref": f"#/tables/{idx}", "label": "table",
            "prov": [{"page_no": k, "bbox": {"l": 36, "t": 80, "r": 578, "b": 600, "coord_origin": "TOPLEFT"}}],
            "data": {"num_rows": ri, "num_cols": 4, "table_cells": cells},
        })
        doc["body"]["children"].append({"$ref": f"#/tables/{idx}"})
    return doc


def _cell(text, r, c, box, header=False):
    return {"text": text, "start_row_offset_idx": r, "end_row_offset_idx": r + 1, "start_col_offset_idx": c,
            "end_col_offset_idx": c + 1, "row_span": 1, "col_span": 1, "column_header": header, "row_header": False,
            "bbox": {"l": box[0], "t": box[1], "r": box[2], "b": box[3], "coord_origin": "TOPLEFT"}}


def run_stage(name: str, vid, **options):
    """Run a TOC stage directly (no dependency on other agents' stage modules)."""
    from eidos.pipeline.stages import StageContext
    from eidos.toc.refine import run_toc_refine
    from eidos.toc.stages import run_toc, run_toc_assign

    ctx = StageContext(vid, name, options=options)
    return {"toc": run_toc, "toc_assign": run_toc_assign, "toc_refine": run_toc_refine}[name](ctx)
