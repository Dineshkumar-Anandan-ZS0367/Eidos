"""Docling path (mocked Docling Serve) + reconciliation with the geometric parser."""

from __future__ import annotations

import dataclasses

from sqlalchemy import select
from toc_synth import build_pack, docling_json, run_stage

from eidos.db.models import ExtractionRun
from eidos.db.session import session_scope
from eidos.docling.client import DoclingClient, DoclingResult
from eidos.storage import get_storage, keys
from eidos.toc.api import list_documents
from eidos.toc.config import load_config
from eidos.toc.entries import Entry, finalize, reconcile
from eidos.toc.parse_docling import rows_from_document


def _mock_docling(monkeypatch, rows_by_page, calls, drop=None, misread=None):
    rows = [[dataclasses.replace(r, page=(misread or {}).get(" ".join(r.doc_lines), r.page)) for r in pg]
            for pg in rows_by_page]
    doc = docling_json(rows, first_toc_page=2, drop=drop)

    def convert(self, pdf_bytes, filename="document.pdf", **kw):
        calls.append(filename)
        assert pdf_bytes[:4] == b"%PDF"
        return DoclingResult(status="success", document=doc, md=None, processing_time=0.1)

    monkeypatch.setattr(DoclingClient, "health", lambda self: {"ok": True})
    monkeypatch.setattr(DoclingClient, "convert", convert)


def test_docling_rows_from_document():
    from toc_synth import toc_rows

    rows = toc_rows()
    for i, pg in enumerate(rows):  # give rows positions as the renderer would
        for j, r in enumerate(pg):
            r.toc_page = 2 + i
            r.cell_boxes = {k: (0, 100 + 20 * j, 10, 110 + 20 * j) for k in ("doc_number", "revision", "title", "page")}
    cfg = load_config()
    lines, info = rows_from_document(docling_json(rows, 2), 2, cfg)
    assert info["tables"] == 2 and info["tables_with_header"] == 2
    assert len(lines) == 8
    assert lines[0].cells["doc_number"] == "B224-020-81-41- 34213" and lines[0].toc_page == 2
    assert lines[5].toc_page == 3


def test_docling_and_geometric_reconciled(monkeypatch, make_version, tmp_pdf):
    p = tmp_pdf()
    rows = build_pack(p)
    calls: list[str] = []
    _mock_docling(monkeypatch, rows, calls, drop={"B224-020-16-50-SP- 9903"}, misread={"7-75-0097": "19"})
    vid = make_version(p, stamp_total=14)  # no page_family: detection by ruleset only
    res = run_stage("toc", vid)
    assert res.ok and res.counts["docling_used"] is True and res.counts["entries"] == 8
    assert calls == ["toc_p00002-00003.pdf"]
    docs = {d["doc_number_normalized"]: d for d in list_documents(vid) if d["doc_number_normalized"]}
    both = docs["B224-020-81-41-34213"]
    assert both["metadata"]["sources"] == ["geometric", "docling"]
    assert both["confidence"] > 0.95  # both agree + link agrees
    # disagreement on the page number: geometric value kept, docling value recorded, lower confidence
    conflict = docs["7-75-0097"]
    assert conflict["metadata"]["alt"]["printed_page"] == 19 and conflict["pack_start_page"] == 9
    assert conflict["confidence"] < both["confidence"]
    # entry only the geometric parser found
    only = docs["B224-020-16-50-SP-9903"]
    assert only["metadata"]["sources"] == ["geometric"]
    assert only["confidence"] < both["confidence"]
    with session_scope() as s:
        run = s.scalar(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                   ExtractionRun.stage == "toc"))
        assert run.provider == "docling+rules"
    raw = get_storage().get_json(keys(vid)["docling_raw"].format(name="toc"))
    assert raw["runs"][0]["chunks"][0]["start_page"] == 2


def test_docling_unavailable_falls_back(monkeypatch, make_version, tmp_pdf):
    p = tmp_pdf()
    build_pack(p)
    monkeypatch.setattr(DoclingClient, "health", lambda self: {"ok": False, "error": "connection refused"})

    def boom(*a, **k):
        raise AssertionError("convert must not be called when the service is down")

    monkeypatch.setattr(DoclingClient, "convert", boom)
    vid = make_version(p, stamp_total=14, families={2: "toc", 3: "toc"})
    res = run_stage("toc", vid)
    assert res.ok and res.counts["docling_used"] is False and res.counts["entries"] == 8
    with session_scope() as s:
        run = s.scalar(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                   ExtractionRun.stage == "toc"))
        assert run.provider == "rules"


def test_reconcile_unit():
    cfg = load_config()

    def e(dn, title, page, src_y):
        x = Entry(toc_page=2, doc_number=dn, title=title, printed_page=page, bbox=(0, src_y, 10, src_y + 5),
                  page_w=595, page_h=842)
        return finalize(x, cfg)

    geo = [e("6-52-0014", "SPEC A", 7, 100), e("B224-020-81-41-34213", "DRAWING B", 9, 120)]
    dl = [e("6-52-0014", "SPEC A", 7, 100), e("6-81-0133", "ITP C", 8, 110),
          e("B224-O20-81-41-34213", "DRAWING B", 9, 120)]
    out = reconcile(geo, dl, cfg)
    assert [x.doc_number_normalized for x in out] == ["6-52-0014", "6-81-0133", "B224-020-81-41-34213"]
    assert out[0].sources == ["geometric", "docling"] and out[0].confidence == cfg.conf("both_agree")
    assert out[1].sources == ["docling"] and out[1].confidence == cfg.conf("docling_only")
    # fuzzy doc-number pairing (OCR O/0) still pairs, but counts as a conflict
    assert out[2].sources == ["geometric", "docling"] and out[2].confidence == cfg.conf("both_conflict")
    assert reconcile(geo, None, cfg)[0].confidence == cfg.conf("geometric_only")
