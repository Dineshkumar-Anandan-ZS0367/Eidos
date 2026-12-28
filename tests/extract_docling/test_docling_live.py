"""Optional live check against the local Docling Serve with a SYNTHETIC PDF (never client data): the request
switches are accepted and the response shapes (prov fragments, picture classification) parse. Skipped when the
service is down."""

from __future__ import annotations

import pymupdf
import pytest

from eidos.docling.client import DoclingClient
from eidos.docling.doc import iter_items, picture_classes

pytestmark = pytest.mark.docling_live


def _bar_chart_pixmap() -> pymupdf.Pixmap:
    src = pymupdf.open()
    pg = src.new_page(width=400, height=300)
    sh = pg.new_shape()
    for i, h in enumerate((80, 150, 220, 120, 60)):
        sh.draw_rect(pymupdf.Rect(40 + i * 65, 280 - h, 90 + i * 65, 280))
    sh.finish(color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
    sh.draw_line((30, 280), (380, 280))
    sh.draw_line((30, 20), (30, 280))
    sh.finish(color=(0, 0, 0))
    sh.commit()
    return pg.get_pixmap(dpi=150)


def synthetic_pdf() -> bytes:
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.insert_text((72, 80), "1.0 GENERAL", fontsize=14)
    p.insert_textbox(pymupdf.Rect(72, 100, 523, 200),
                     "The contractor shall supply all pipes, fittings and flanges as listed in the line list. "
                     "All materials shall be new and free from defects.", fontsize=11)
    p.insert_image(pymupdf.Rect(72, 260, 523, 600), pixmap=_bar_chart_pixmap())
    return d.tobytes()


def test_live_switches_and_shapes():
    client = DoclingClient(base_url="http://localhost:5001", timeout_s=300)
    if not client.health().get("ok"):
        pytest.skip("Docling Serve not running on localhost:5001")
    res = client.convert(synthetic_pdf(), "synthetic_live_1-1.pdf", do_ocr=False, do_picture_classification=True,
                         do_pdf_heading_hierarchy=True, do_formula_enrichment=False)
    assert res.status in ("success", "partial_success")
    assert res.request_options["do_picture_classification"] is True
    items = list(iter_items(res.document))
    assert any(i.kind == "texts" and "contractor" in i.text for i in items)
    assert all(i.page_no in (None, 1) for i in items)
    for pic in res.document.get("pictures") or []:
        preds = picture_classes(pic)  # meta.classification (new) or annotations (legacy), whichever is written
        assert preds and preds[0]["class_name"]
        assert all(p["confidence"] is None or 0 <= p["confidence"] <= 1 for p in preds)
