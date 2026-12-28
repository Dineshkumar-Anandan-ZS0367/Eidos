"""Fixtures for ingest tests: test database, tmp storage, seeded registry, synthetic PDF builders."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path

import pymupdf
import pytest

TEST_DB = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")

A4 = (595.0, 842.0)
A3_LANDSCAPE = (1191.0, 842.0)


def _apply_env(store_root: Path) -> None:
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB
    os.environ["EIDOS_STORAGE_ROOT"] = str(store_root)
    from eidos.settings import get_settings

    s = get_settings()
    if s.database_url != TEST_DB or Path(s.storage_root).resolve() != store_root.resolve():
        get_settings.cache_clear()
        from eidos.db import session as sess

        sess.get_engine.cache_clear()
        sess._factory.cache_clear()
    import eidos.storage as st

    if st._default is None or st._default.root != store_root.resolve():
        st._default = None


@pytest.fixture(scope="session")
def store_root(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("ingest_store")
    _apply_env(root)
    from eidos.db.session import init_db
    from eidos.registry import SEED_DIR, load_seed

    init_db()
    # Only what ingest needs: the profiles file (kept if present) + the ingest seed (always current).
    # Loading the whole seed tree would couple these tests to other areas' in-progress YAML.
    prof_dir = tmp_path_factory.mktemp("seed_profiles")
    shutil.copy(SEED_DIR / "profiles.yaml", prof_dir / "profiles.yaml")
    load_seed(prof_dir)
    load_seed(SEED_DIR / "ingest", overwrite=True)
    return root


@pytest.fixture(autouse=True)
def _env(store_root):
    _apply_env(store_root)
    yield


# ------------------------------------------------------------------------------------------ PDF builders
def _unique(doc: pymupdf.Document) -> None:
    """Make every generated file unique (sha256) so registrations never collide across test runs."""
    doc.set_metadata({"subject": f"eidos-ingest-test-{uuid.uuid4()}"})


def stamp(page: pymupdf.Page, n: int, total: int = 500) -> None:
    r = page.rect
    page.insert_text((r.width - 140, r.height - 20), f"Page {n} of {total}", fontsize=9, color=(1, 0, 0))


PARA = ("The contractor shall supply, install and commission all equipment described in this section. "
        "Materials shall comply with the referenced standards and the approved data sheets. "
        "Pressure rating 150 psi, design temperature 65 deg C, item P-101A and valve XV-2003.")


def text_page(doc, header: str | None = "PROJECT ALPHA - SCOPE OF WORK", body_lines: int = 12,
              size=A4) -> pymupdf.Page:
    p = doc.new_page(width=size[0], height=size[1])
    y = 60
    if header:
        p.insert_text((50, 40), header, fontsize=10)
    for i in range(body_lines):
        p.insert_text((50, y + 16 * i), f"{i + 1}.0 " + PARA[(i * 7) % 60:][:80], fontsize=10)
    return p


def drawing_page(doc, n_lines: int = 300) -> pymupdf.Page:
    w, h = A3_LANDSCAPE
    p = doc.new_page(width=w, height=h)
    sh = p.new_shape()
    sh.draw_rect(pymupdf.Rect(20, 20, w - 20, h - 20))
    for i in range(n_lines):  # piping-ish polylines
        x = 40 + (i * 37) % (w - 400)
        y = 40 + (i * 53) % (h - 250)
        sh.draw_line((x, y), (x + 60, y))
        sh.draw_line((x + 60, y), (x + 60, y + 30))
    sh.finish(color=(0, 0, 0), width=0.5)
    # title block bottom-right
    tb = pymupdf.Rect(w - 360, h - 160, w - 20, h - 20)
    sh.draw_rect(tb)
    for k in range(1, 4):
        sh.draw_line((tb.x0, tb.y0 + 35 * k), (tb.x1, tb.y0 + 35 * k))
    sh.finish(color=(0, 0, 0), width=1)
    sh.commit()
    p.insert_text((tb.x0 + 8, tb.y0 + 22), "PIPING LAYOUT UNIT 81", fontsize=11)
    p.insert_text((tb.x0 + 8, tb.y0 + 57), "DRAWING NO. 7-75-0097", fontsize=10)
    p.insert_text((tb.x0 + 8, tb.y0 + 92), "REV. 2", fontsize=10)
    p.insert_text((60, 60), "NOTES: 1. ALL DIMENSIONS IN MM", fontsize=8)
    return p


def toc_page(doc) -> pymupdf.Page:
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((50, 50), "Click on the Document Title to go to that section of the document", fontsize=9)
    p.insert_text((200, 80), "Table of Contents", fontsize=16)
    sh = p.new_shape()
    for i in range(14):
        sh.draw_line((40, 100 + 25 * i), (555, 100 + 25 * i))
    for x in (40, 200, 240, 480, 555):
        sh.draw_line((x, 100), (x, 425))
    sh.finish(color=(0, 0, 0), width=0.5)
    sh.commit()
    p.insert_text((45, 118), "Document Number", fontsize=8)
    p.insert_text((485, 118), "Page Number", fontsize=8)
    for i in range(12):
        p.insert_text((45, 143 + 25 * i), f"B224-020-81-41-{34213 + i}", fontsize=8)
        p.insert_text((245, 143 + 25 * i), f"PIPING LAYOUT SHEET {i + 1}", fontsize=8)
        p.insert_text((485, 143 + 25 * i), str(30 + i), fontsize=8)
    return p


def datasheet_page(doc) -> pymupdf.Page:
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((200, 50), "DATA SHEET - CENTRIFUGAL PUMP", fontsize=12)
    sh = p.new_shape()
    for i in range(16):
        sh.draw_line((40, 70 + 30 * i), (555, 70 + 30 * i))
    for x in (40, 200, 380, 555):
        sh.draw_line((x, 70), (x, 520))
    sh.finish(color=(0, 0, 0), width=0.5)
    sh.commit()
    labels = ["PROJECT", "CLIENT", "ITEM NO", "SERVICE", "CAPACITY", "HEAD", "NPSH", "MOTOR"]
    for i, lab in enumerate(labels):
        p.insert_text((45, 90 + 30 * i), lab, fontsize=9)
        p.insert_text((205, 90 + 30 * i), f"VALUE {i}", fontsize=9)
    return p


def scan_page(doc, with_text: bool) -> pymupdf.Page:
    p = doc.new_page(width=A4[0], height=A4[1])
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 300, 420), 0)
    pix.clear_with(235)
    p.insert_image(p.rect, pixmap=pix)
    if with_text:  # invisible OCR layer, as produced by scanners
        for i in range(10):
            p.insert_text((50, 80 + 18 * i), "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4 " + PARA[:60],
                          fontsize=9, render_mode=3)
    return p


def cover_page(doc) -> pymupdf.Page:
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((80, 300), "TENDER DOCUMENT", fontsize=30)
    p.insert_text((80, 350), "VOLUME II - TECHNICAL", fontsize=22)
    return p


def blank_page(doc) -> pymupdf.Page:
    return doc.new_page(width=A4[0], height=A4[1])


def rotated_page(doc) -> pymupdf.Page:
    p = text_page(doc, header="PROJECT ALPHA - SCOPE OF WORK", body_lines=8)
    p.insert_text((50, 30), "ROTATED MARKER", fontsize=14)
    p.set_rotation(90)
    return p


# The synthetic "pack": (family expected, builder). Stamps "Page {100+n} of 500" on every page except the
# image-only scan; text pages also carry a per-document "Page k of 14" stamp that must NOT win.
PACK = [
    ("cover", cover_page),
    ("toc", toc_page),
    ("text", lambda d: text_page(d)),
    ("drawing", drawing_page),
    ("text", rotated_page),
    ("scan_text", lambda d: scan_page(d, with_text=False)),
    ("scan_text", lambda d: scan_page(d, with_text=True)),
    ("blank", blank_page),
    ("datasheet", datasheet_page),
    ("text", lambda d: text_page(d)),
]
STAMP_OFFSET = 20


def build_pack(path: Path) -> Path:
    doc = pymupdf.open()
    for i, (fam, fn) in enumerate(PACK):
        p = fn(doc)
        n = i + 1
        if not (fam == "scan_text" and i == 5):
            if p.rotation:
                # stamp in displayed bottom-right: insert in unrotated coords via derotation
                r = p.rect
                pt = pymupdf.Point(r.width - 140, r.height - 20) * p.derotation_matrix
                p.insert_text(pt, f"Page {STAMP_OFFSET + n} of 500", fontsize=9, rotate=p.rotation)
            else:
                stamp(p, STAMP_OFFSET + n)
        if fam == "text":
            p.insert_text((50, 20), f"Page {n} of 14", fontsize=8)
    _unique(doc)
    doc.save(path)
    return path


def build_broken(path: Path) -> Path:
    """3-page file whose page tree lies (/Count 3, but one Kid is an empty /Pages node): page 3 can't load."""
    doc = pymupdf.open()
    for i in range(3):
        text_page(doc, header=f"BROKEN TEST {i}", body_lines=4)
    _unique(doc)
    pages_xref = int(re.search(r"/Pages (\d+)", doc.xref_object(doc.pdf_catalog())).group(1))
    kids = re.findall(r"(\d+) 0 R", doc.xref_get_key(pages_xref, "Kids")[1])
    x = doc.get_new_xref()
    doc.update_object(x, "<< /Type /Pages /Kids [] /Count 1 >>")
    doc.xref_set_key(pages_xref, "Kids", f"[{kids[0]} 0 R {x} 0 R {kids[2]} 0 R]")
    doc.save(path)
    return path


def build_many(path: Path, n: int, total: int = 500, start: int = 1) -> Path:
    doc = pymupdf.open()
    for i in range(n):
        p = text_page(doc, header="REPEATED HEADER LINE", body_lines=6)
        word = "".join(chr(65 + (i // 26 ** k) % 26) for k in range(3))  # page-specific (digit-free) text
        p.insert_text((50, 300), f"Unique paragraph {word} about item {word}", fontsize=10)
        stamp(p, start + i, total)
    _unique(doc)
    doc.save(path)
    return path


@pytest.fixture(scope="session")
def pdfs():
    """Builders exposed as a fixture (avoids importing `conftest` by name across test packages)."""
    from types import SimpleNamespace

    return SimpleNamespace(build_pack=build_pack, build_broken=build_broken, build_many=build_many,
                           PACK=PACK, STAMP_OFFSET=STAMP_OFFSET, text_page=text_page, unique=_unique)


@pytest.fixture
def run_stages():
    def _run(vid, stages=("register_pages", "render", "triage"), pages=None, force=False, workers=1):
        from eidos.pipeline.runner import run_pipeline

        return run_pipeline(vid, list(stages), pages, force=force, workers=workers)

    return _run
