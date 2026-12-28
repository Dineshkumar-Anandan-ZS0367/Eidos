"""Slices: a slice containing the TOC (pack offsets, out-of-file entries, clipping) and a slice from the
middle of the pack with no printed TOC (derived TOC from title blocks / spec headers / page counters)."""

from __future__ import annotations

from sqlalchemy import select
from toc_synth import build_middle_slice, build_slice, run_stage

from eidos.db.models import Page, TocNode
from eidos.db.session import session_scope
from eidos.toc.api import get_tree, list_documents


def test_slice_with_toc(make_version, tmp_pdf):
    p = tmp_pdf()
    build_slice(p)  # pack pages 2..7 -> file pages 1..6, links lost
    vid = make_version(p, page_offset=1, stamp_total=14)
    res = run_stage("toc", vid, docling=False)
    assert res.ok and res.counts["entries"] == 8
    run_stage("toc_assign", vid)
    docs = {d["doc_number_normalized"]: d for d in list_documents(vid) if d["doc_number_normalized"]}
    e1 = docs["B224-020-81-41-34213"]
    assert (e1["pack_start_page"], e1["pack_end_page"], e1["start_page"], e1["end_page"]) == (4, 5, 3, 4)
    assert e1["in_file"] and e1["verification_status"] == "accepted"
    # partial overlap: pack 7-8, only pack 7 (file 6) is in this slice
    e3 = docs["6-52-0014"]
    assert (e3["pack_start_page"], e3["pack_end_page"], e3["start_page"], e3["end_page"]) == (7, 8, 6, 6)
    assert e3["metadata"]["clipped"] is True
    # outside the slice: kept, in_file false, unverified; last entry still ends at the pack total
    e8 = docs["B224-020-16-50-SP-9903"]
    assert not e8["in_file"] and e8["start_page"] is None and (e8["pack_start_page"], e8["pack_end_page"]) == (13, 14)
    assert e8["verification_status"] == "unverified" and e8["verification"]["reason"] == "not_in_file"
    root = get_tree(vid)[0]
    assert (root["pack_start_page"], root["pack_end_page"]) == (2, 14)
    fm = next(s for s in root["children"] if s["section_key"] == "front_matter")
    assert [c["doc_kind"] for c in fm["children"]] == ["toc"]  # TOC is file page 1: no cover node
    with session_scope() as s:
        assigned = {p.page_number: p.toc_node_id for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
    assert all(assigned.values())


def test_derived_toc_from_middle_slice(make_version, tmp_pdf):
    p = tmp_pdf()
    build_middle_slice(p)
    # no words.json -> pymupdf fallback on the stored source PDF; pack stamps "Page 100x of 10705"
    vid = make_version(p, page_offset=1000, stamp_total=10705, words=False)
    res = run_stage("toc", vid, docling=False)
    assert res.ok and res.counts["source"] == "derived" and res.counts["documents"] == 5
    res2 = run_stage("toc_assign", vid)
    assert res2.counts["pages_assigned"] == 8
    docs = list_documents(vid)
    got = [(d["doc_number_normalized"], d["start_page"], d["end_page"], d["doc_kind"]) for d in docs]
    assert got == [
        ("B224-020-81-41-34213", 1, 1, "pid"),
        ("B224-020-81-41-34214", 2, 2, "pid"),       # consecutive serials are different drawings
        ("6-52-0014", 3, 5, "specification"),        # same spec header + Page 1..3 of 3
        (None, 6, 7, "itp"),                         # counter-only document, title from prominent line
        ("7-75-0097", 8, 8, "standard_drawing"),
    ]
    assert all(d["source"] == "derived" for d in docs)
    assert docs[2]["revision"] == "4" and docs[2]["title"] == "STANDARD SPECIFICATION FOR FLAME ARRESTOR"
    assert docs[3]["title"] == "INSPECTION AND TEST PLAN FOR VALVES"
    assert docs[3]["metadata"]["counters"] == [[1, 2], [2, 2]]  # pack stamp ignored
    assert (docs[0]["pack_start_page"], docs[4]["pack_end_page"]) == (1001, 1008)
    assert docs[0]["confidence"] < 0.95 and docs[3]["confidence"] < docs[0]["confidence"]
    with session_scope() as s:
        root = s.scalar(select(TocNode).where(TocNode.document_version_id == vid, TocNode.node_type == "pack"))
        assert root.source == "derived" and root.metadata_["toc_source"] == "derived"
