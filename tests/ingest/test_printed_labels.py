"""Printed page labels (the document's own "Page 3 of 12" / "Sheet 2 of 5") vs the pack stamp, and NEXT_PAGE
edges written by register_pages."""

from __future__ import annotations

import pymupdf
from sqlalchemy import select, text

from eidos.db.models import GraphEdge, Page
from eidos.db.session import session_scope
from eidos.ingest.stages import choose_printed_label
from eidos.ingest.workers import label_candidates


def _build(path, pdfs):
    """5 pages, pack stamp 'Page 201..205 of 900'; own labels: Page 1/2 of 2, Sheet 2 of 5, Sheet 4, none."""
    doc = pymupdf.open()
    own = ["Page 1 of 2", "Page 2 of 2", "SHEET 2 OF 5", "SHEET NO. 4", None]
    for i, lab in enumerate(own):
        p = pdfs.text_page(doc, header="SPECIFICATION FOR PUMPS", body_lines=4)
        p.insert_text((p.rect.width - 140, p.rect.height - 20), f"Page {201 + i} of 900", fontsize=9)
        if lab:
            p.insert_text((60, p.rect.height - 40), lab, fontsize=9)
    pdfs.unique(doc)
    doc.save(path)
    return path


def test_label_candidates_and_choice():
    import re

    rules = [(r"\bpage\s*(?P<n>\d{1,5})\s*(?:of|/)\s*(?P<total>\d{1,5})\b", {"kind": "page", "label": "Page {n} of {total}"}),
             (r"\bsheet\s*(?P<n>\d{1,4})\s*of\s*(?P<total>\d{1,4})\b", {"kind": "sheet", "label": "Sheet {n} of {total}"})]
    compiled = [(f"r{i}", re.compile(rx, re.IGNORECASE | re.MULTILINE), then) for i, (rx, then) in enumerate(rules)]
    cands = label_candidates("Page 1001 of 10705\nSHEET 2 OF 5\npage 3 of 12", compiled)
    assert [c["label"] for c in cands] == ["Page 1001 of 10705", "Page 3 of 12", "Sheet 2 of 5"]
    pack = {"n": 1001, "total": 10705}
    got = choose_printed_label(cands, pack, 10705)
    assert got["label"] == "Page 3 of 12" and got["method"] == "rules:printed_label/r0"
    assert choose_printed_label(cands[:1], pack, 10705) is None  # the pack stamp is never a printed label


def test_printed_label_vs_pack_stamp_and_next_page(tmp_path, pdfs, run_stages):
    from eidos.ingest import register_document

    path = _build(tmp_path / "labels.pdf", pdfs)
    vid = register_document(path, title="labels")
    res = run_stages(vid, stages=("register_pages",))
    assert res["register_pages"].ok
    assert res["register_pages"].counts["printed_labels"] == 4
    with session_scope() as s:
        pages = list(s.scalars(select(Page).where(Page.document_version_id == vid).order_by(Page.page_number)))
        got = [(p.pack_page_number, p.printed_label) for p in pages]
        assert got == [(201, "Page 1 of 2"), (202, "Page 2 of 2"), (203, "Sheet 2 of 5"), (204, "Sheet 4"),
                       (205, None)]
        assert pages[0].triage["printed_label"]["method"] == "rules:printed_label/page_x_of_n"
        assert pages[2].triage["printed_label"]["kind"] == "sheet"
        assert pages[4].triage["printed_label"] is None
        assert pages[0].triage["stamp"]["total"] == 900  # the pack stamp stays in pack_page_number / triage.stamp
        # NEXT_PAGE is structural: computed by the graph_edges_all view from page numbers, never stored
        pid = {p.page_number: p.id for p in pages}
        edges = s.execute(text("SELECT id, src_id, tgt_id, tier, status, method, origin FROM graph_edges_all "
                               "WHERE document_version_id = :v AND rel_type = 'NEXT_PAGE'"), {"v": vid}).all()
        assert {(e.src_id, e.tgt_id) for e in edges} == {(pid[n], pid[n + 1]) for n in range(1, 5)}
        assert all((e.tier, e.status, e.method, e.origin) == ("EXTRACTED", "confirmed", "deterministic", "structural")
                   for e in edges)
        assert not s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == vid,
                                                     GraphEdge.rel_type == "NEXT_PAGE")).first()
        first = {e.id for e in edges}
    assert run_stages(vid, stages=("register_pages",))["register_pages"].ok
    with session_scope() as s:
        again = {r[0] for r in s.execute(text("SELECT id FROM graph_edges_all WHERE document_version_id = :v "
                                              "AND rel_type = 'NEXT_PAGE'"), {"v": vid})}
        labels = [p.printed_label for p in s.scalars(select(Page).where(Page.document_version_id == vid)
                                                     .order_by(Page.page_number))]
    assert again == first
    assert labels == ["Page 1 of 2", "Page 2 of 2", "Sheet 2 of 5", "Sheet 4", None]


def test_pack_fixture_labels(pdfs, tmp_path, run_stages):
    """The shared synthetic pack: text pages carry 'Page k of 14' next to the pack stamp 'Page 20+k of 500'."""
    from eidos.ingest import register_document

    path = pdfs.build_pack(tmp_path / "pack_labels.pdf")
    vid = register_document(path, title="pack labels")
    assert run_stages(vid, stages=("register_pages",))["register_pages"].ok
    with session_scope() as s:
        pages = {p.page_number: p for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
    for n, (fam, _) in enumerate(pdfs.PACK, start=1):
        if fam == "text":
            assert pages[n].printed_label == f"Page {n} of 14"
            assert pages[n].pack_page_number == pdfs.STAMP_OFFSET + n
