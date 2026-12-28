"""Fixtures for the extract-drawing tests: test DB + tmp storage, seeded config, synthetic PDFs.

Synthetic pages are drawn with pymupdf; words.json / render.png are written here in the ingest contract
format (the ingest stages are built in parallel and are not used).
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="eidos_drawing_test_")
os.environ["EIDOS_DATABASE_URL"] = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
os.environ["EIDOS_STORAGE_ROOT"] = _TMP

import pymupdf as fitz
import pytest
from sheet_fixtures import A1, draw_multiview_sheet, draw_raster_copy, draw_sld_sheet, draw_xref_sheet
from sqlalchemy import delete, select

import eidos.storage as _storage
from eidos.db import session as _dbs
from eidos.settings import get_settings

get_settings.cache_clear()
_dbs.get_engine.cache_clear()
_dbs._factory.cache_clear()
_storage._default = None

from eidos.db.models import Document, DocumentVersion, Page, TocNode
from eidos.db.session import init_db, session_scope
from eidos.registry import SEED_DIR, load_seed
from eidos.storage import get_storage, keys

MY_SEEDS = ["extract/drawing.yaml", "extract/vlm.yaml", "extract/graph.yaml", "extract/taxonomy.yaml",
            "prompts/diagram.yaml"]

A3 = (1191.0, 842.0)
A4 = (595.0, 842.0)


@pytest.fixture(scope="session", autouse=True)
def seeded():
    for attempt in range(3):
        try:
            init_db()
            break
        except Exception:
            if attempt == 2:
                raise
    load_seed()
    mine = Path(tempfile.mkdtemp(prefix="eidos_drawing_seed_"))
    for rel in MY_SEEDS:
        dst = mine / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_DIR / rel, dst)
    load_seed(mine, overwrite=True)  # my config files always reflect the working tree
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


# ------------------------------------------------------------------------------------------- PDF drawing
def _t(page, x, y, text, size=6.0):
    page.insert_text((x, y), text, fontsize=size, fontname="helv")


def _grid(page, x0, y0, x1, y1, xs=(), ys=()):
    page.draw_rect(fitz.Rect(x0, y0, x1, y1), width=0.6)
    for x in xs:
        page.draw_line((x, y0), (x, y1), width=0.4)
    for y in ys:
        page.draw_line((x0, y), (x1, y), width=0.4)


def draw_drawing_page(page, *, drawing_no="B224-020-81-41-34213", title2="CRUDE CHARGE PUMPS"):
    """A3 P&ID-like sheet: REF DWG table top-right, NOTES column, revision table, title block grid
    bottom-right, symbols + lines + tags + view labels in the drawing area, EIL boilerplate."""
    page.draw_rect(fitz.Rect(20, 20, 1171, 822), width=1.0)
    # reference drawing table
    page.draw_rect(fitz.Rect(880, 20, 1171, 140), width=0.6)
    page.draw_line((880, 42), (1171, 42), width=0.4)
    page.draw_line((880, 56), (1171, 56), width=0.4)
    page.draw_line((995, 42), (995, 140), width=0.4)
    _t(page, 885, 35, "REF. DWG. NO.", 7)
    _t(page, 885, 52, "DRAWING NO.")
    _t(page, 1000, 52, "TITLE")
    _t(page, 885, 68, "B224-020-81-41-34210")
    _t(page, 1000, 68, "P&ID FOR CRUDE CHARGE")
    _t(page, 885, 80, "7-75-0097")
    _t(page, 1000, 80, "STANDARD DRAWING FOR")
    _t(page, 1000, 89, "PIPE SUPPORTS")
    _t(page, 885, 101, "6-52-0014")
    _t(page, 1000, 101, "PAINTING SPECIFICATION")
    # notes column
    _t(page, 885, 172, "NOTES:", 7)
    _t(page, 885, 185, "1. ALL DIMENSIONS ARE IN MM UNLESS OTHERWISE SPECIFIED.")
    _t(page, 885, 195, "2. PUMPS P-8213A/B SHALL BE PROVIDED WITH")
    _t(page, 893, 204, "MECHANICAL SEAL AS PER 6-52-0014.")
    _t(page, 885, 213, "3. CAUTION: VENT LINE FROM LT-101 TO SAFE LOCATION.")
    _t(page, 885, 222, "4. INSTRUMENT AIR PIPING BY VENDOR, NOT IN SCOPE.")
    # revision table (rows grow upward from the header)
    _grid(page, 880, 600, 1171, 648, xs=(902, 955, 1075, 1100, 1130), ys=(612, 624, 636))
    _t(page, 884, 645, "REV")
    _t(page, 906, 645, "DATE")
    _t(page, 960, 645, "DESCRIPTION")
    _t(page, 1080, 645, "BY")
    _t(page, 1104, 645, "CHKD")
    _t(page, 1134, 645, "APPD")
    _t(page, 888, 633, "A")
    _t(page, 905, 633, "01.02.2024")
    _t(page, 960, 633, "ISSUED FOR APPROVAL")
    for x, s in ((1080, "AB"), (1104, "CD"), (1134, "EF")):
        _t(page, x, 633, s)
    _t(page, 888, 621, "0")
    _t(page, 905, 621, "15.03.2024")
    _t(page, 960, 621, "ISSUED FOR CONSTRUCTION")
    for x, s in ((1080, "AB"), (1104, "CD"), (1134, "EF")):
        _t(page, x, 621, s)
    # title block grid
    page.draw_rect(fitz.Rect(880, 660, 1171, 822), width=0.8)
    for y in (690, 715, 760, 790):
        page.draw_line((880, y), (1171, y), width=0.4)
    page.draw_line((940, 660), (940, 822), width=0.4)
    page.draw_line((1080, 760), (1080, 790), width=0.4)
    page.draw_line((1110, 760), (1110, 822), width=0.4)
    page.draw_line((1010, 790), (1010, 822), width=0.4)
    page.draw_line((1060, 790), (1060, 822), width=0.4)
    page.draw_line((1140, 790), (1140, 822), width=0.4)
    _t(page, 884, 678, "CLIENT")
    _t(page, 945, 678, "HPCL RAJASTHAN REFINERY LTD", 7)
    _t(page, 884, 705, "PROJECT")
    _t(page, 945, 705, "RAJASTHAN REFINERY PROJECT", 7)
    _t(page, 884, 740, "TITLE")
    _t(page, 945, 733, "PIPING & INSTRUMENTATION DIAGRAM", 7)
    _t(page, 945, 744, title2, 7)
    _t(page, 884, 778, "DRAWING NO.")
    _t(page, 945, 778, drawing_no, 7)
    _t(page, 1084, 778, "REV")
    _t(page, 1120, 778, "0", 7)
    _t(page, 884, 808, "SCALE")
    _t(page, 945, 808, "NTS")
    _t(page, 1013, 808, "JOB NO.")
    _t(page, 1065, 808, "B224")
    _t(page, 1113, 808, "SHEET")
    _t(page, 1143, 808, "1 OF 1")
    # drawing area: symbols, lines, tags, view labels
    page.draw_circle((200, 300), 20)
    page.draw_circle((400, 300), 20)
    page.draw_rect(fitz.Rect(600, 280, 640, 320))
    page.draw_line((220, 300), (380, 300))
    page.draw_line((420, 300), (600, 300))
    _t(page, 182, 335, "P-8213A", 7)
    _t(page, 382, 335, "P-8213B", 7)
    _t(page, 605, 335, "LT-101", 7)
    _t(page, 250, 292, '6"-P-1001-A1A', 6)
    _t(page, 700, 250, '48" HEADER', 6)
    _t(page, 200, 450, "020-P-8210 A/B", 7)
    _t(page, 200, 400, "PLAN", 8)
    # geometry of the section and the detail (each view is a drawing above its label)
    page.draw_polyline([(380, 680), (550, 680), (550, 600), (465, 560), (380, 600), (380, 680)], width=0.8)
    page.draw_line((380, 640), (550, 640), width=0.4)
    page.draw_circle((720, 620), 55)
    page.draw_line((635, 620), (805, 620), width=0.4)
    _t(page, 420, 700, "SECTION A-A", 8)
    _t(page, 700, 700, "DETAIL-1", 8)
    # boilerplate
    _t(page, 30, 815, "THIS DRAWING IS THE PROPERTY OF ENGINEERS INDIA LIMITED AND IS NOT TO BE COPIED.", 5)


def draw_datasheet_page(page):
    _grid(page, 30, 30, 565, 250, xs=(), ys=(50, 70, 90, 110, 130, 150, 170, 190, 210, 230))
    page.draw_line((130, 30), (130, 130), width=0.4)
    for x in (60, 300, 400):
        page.draw_line((x, 150), (x, 250), width=0.4)
    rows = [("PROJECT", "RAJASTHAN REFINERY PROJECT"), ("CLIENT", "HPCL RAJASTHAN REFINERY LTD"),
            ("ITEM NO.", "P-8213A/B"), ("SERVICE", "CRUDE CHARGE PUMP"), ("JOB NO.", "B224")]
    for i, (k, v) in enumerate(rows):
        y = 44 + 20 * i
        _t(page, 34, y, k, 7)
        _t(page, 135, y, v, 7)
    _t(page, 34, 144, "OPERATING CONDITIONS", 7)
    body = [("1", "CAPACITY", "m3/hr", "250"), ("2", "DESIGN PRESSURE", "kg/cm2 g", "10.5"),
            ("3", "PUMPING TEMPERATURE", "°C", "45"), ("4", "MANUFACTURER", "", "-"),
            ("5", "CASING MATERIAL", "", "ASTM A216 GR WCB")]
    for i, (n, k, u, v) in enumerate(body):
        y = 164 + 20 * i
        _t(page, 34, y, n, 7)
        _t(page, 64, y, k, 7)
        if u:
            _t(page, 304, y, u, 7)
        _t(page, 404, y, v, 7)


# ------------------------------------------------------------------------------------------- DB fixtures
def words_json(page) -> dict:
    words = [[*w[:5], w[5], w[6], w[7]] for w in page.get_text("words")]
    lines = []
    for b in page.get_text("dict")["blocks"]:
        for li, ln in enumerate(b.get("lines", [])):
            spans = ln.get("spans", [])
            if not spans:
                continue
            lines.append({"text": "".join(s["text"] for s in spans), "bbox": list(ln["bbox"]),
                          "block": b["number"], "line": li, "size": spans[0]["size"],
                          "bold": bool(spans[0]["flags"] & 16)})
    return {"page_w": page.rect.width, "page_h": page.rect.height, "rotation": page.rotation,
            "coord": "pt_topleft_displayed", "words": words, "lines": lines}


@pytest.fixture
def make_version():
    """make_version(pages=[{"kind": "drawing"|"datasheet"|"text", "toc": key, "family": ..., "text": ...}],
    tocs={key: {doc_number, title, doc_kind, discipline}}) -> dict(version_id, page_ids, toc_ids)."""
    created: list[uuid.UUID] = []

    def _make(pages: list[dict], tocs: dict | None = None, render: bool = False):
        st = get_storage()
        doc = fitz.open()
        for spec in pages:
            size = A4 if spec["kind"] in ("datasheet", "text") else (
                A1 if spec["kind"] in ("multiview", "multiview_raster", "sld") else A3)
            pg = doc.new_page(width=size[0], height=size[1])
            if spec["kind"] == "drawing":
                draw_drawing_page(pg, **spec.get("draw", {}))
            elif spec["kind"] == "multiview":
                draw_multiview_sheet(pg)
            elif spec["kind"] == "multiview_raster":
                tmp = fitz.open()
                src = tmp.new_page(width=size[0], height=size[1])
                draw_multiview_sheet(src)
                draw_raster_copy(pg, src)
            elif spec["kind"] == "sld":
                draw_sld_sheet(pg)
            elif spec["kind"] == "xref":
                draw_xref_sheet(pg, spec["sheet"])
            elif spec["kind"] == "datasheet":
                draw_datasheet_page(pg)
            else:
                y = 60
                for line in spec.get("text", "").split("\n"):
                    _t(pg, 50, y, line, 9)
                    y += 14
        pdf_bytes = doc.tobytes()
        with session_scope() as s:
            d = Document(filename=f"synthetic-{uuid.uuid4().hex[:8]}.pdf", checksum_sha256=uuid.uuid4().hex,
                         storage_uri="file://x", size_bytes=len(pdf_bytes), total_pages=len(pages))
            s.add(d)
            s.flush()
            v = DocumentVersion(document_id=d.id, checksum=d.checksum_sha256, source_uri="")
            s.add(v)
            s.flush()
            src = st.put_bytes(keys(v.id)["source"], pdf_bytes)
            v.source_uri = src
            toc_ids = {}
            for i, (k, t) in enumerate((tocs or {}).items()):
                node = TocNode(document_version_id=v.id, node_type="document", order_index=i,
                               doc_number=t.get("doc_number"),
                               doc_number_normalized=(t.get("doc_number") or "").replace(" ", "").upper() or None,
                               title=t.get("title", k), title_normalized=t.get("title", k).lower(),
                               doc_kind=t.get("doc_kind"), discipline=t.get("discipline"),
                               start_page=t.get("start_page"), end_page=t.get("end_page"), source="printed_toc")
                s.add(node)
                s.flush()
                toc_ids[k] = node.id
            page_ids = []
            for n, spec in enumerate(pages, 1):
                fp = doc[n - 1]
                wj = words_json(fp)
                st.put_json(keys(v.id)["page_words"].format(page=n), wj)
                image_uri = None
                if render:
                    pix = fp.get_pixmap(dpi=72)
                    image_uri = st.put_bytes(keys(v.id)["page_render"].format(page=n), pix.tobytes("png"))
                fam = spec.get("family") or {"drawing": "drawing", "datasheet": "datasheet", "multiview": "drawing",
                                             "multiview_raster": "drawing", "xref": "drawing",
                                             "sld": "drawing"}.get(spec["kind"], "text")
                p = Page(document_version_id=v.id, document_id=d.id, page_number=n, pdf_page_index=n - 1,
                         width=fp.rect.width, height=fp.rect.height, rotation=0, dpi=72 if render else None,
                         image_uri=image_uri, page_family=fam,
                         text_layer="none" if spec["kind"] == "multiview_raster" else "good",
                         is_scanned=spec["kind"] == "multiview_raster",
                         toc_node_id=toc_ids.get(spec.get("toc")),
                         full_text="\n".join(ln["text"] for ln in wj["lines"]),
                         triage={"size_class": {"drawing": "A3", "xref": "A3", "multiview": "A1", "sld": "A1",
                                                "multiview_raster": "A1"}.get(spec["kind"], "A4"),
                                 "boilerplate_lines": spec.get("boilerplate", [])})
                s.add(p)
                s.flush()
                page_ids.append(p.id)
            created.append(d.id)
            return {"version_id": v.id, "document_id": d.id, "page_ids": page_ids, "toc_ids": toc_ids}

    yield _make
    if created:
        with session_scope() as s:
            s.execute(delete(Document).where(Document.id.in_(created)))


@pytest.fixture
def job_errors():
    """job_errors(version_id, stage) -> error details of failed page jobs (for assertion messages)."""
    from eidos.db.models import ProcessingJob

    def _errs(vid, stage_name):
        with session_scope() as s:
            return [(j.error_details or {}).get("trace", "")[-1500:] for j in s.scalars(select(ProcessingJob).where(
                ProcessingJob.document_version_id == vid, ProcessingJob.stage == stage_name,
                ProcessingJob.status == "failed"))]
    return _errs
