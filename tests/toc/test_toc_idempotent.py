"""Re-running the TOC stages replaces generated nodes (stable ids), keeps manual nodes, re-links pages."""

from __future__ import annotations

from sqlalchemy import func, select
from toc_synth import build_pack, run_stage

from eidos.db.models import Page, TocNode
from eidos.db.session import session_scope


def _snapshot(vid):
    with session_scope() as s:
        nodes = {n.id: (n.node_type, n.doc_number_normalized, n.start_page, n.end_page)
                 for n in s.scalars(select(TocNode).where(TocNode.document_version_id == vid))}
        pages = {p.page_number: p.toc_node_id for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
    return nodes, pages


def test_rerun_is_idempotent_and_keeps_manual(make_version, tmp_pdf):
    p = tmp_pdf()
    build_pack(p)
    vid = make_version(p, stamp_total=14, families={2: "toc", 3: "toc"})
    run_stage("toc", vid, docling=False)
    run_stage("toc_assign", vid)
    nodes1, pages1 = _snapshot(vid)
    with session_scope() as s:
        root = s.scalar(select(TocNode).where(TocNode.document_version_id == vid, TocNode.node_type == "pack"))
        s.add(TocNode(document_version_id=vid, parent_id=root.id, node_type="document", title="Engineer note",
                      source="manual", start_page=14, end_page=14, in_file=True,
                      verification_status="accepted"))
    run_stage("toc", vid, docling=False)
    with session_scope() as s:  # toc stage cleared the generated links (FK SET NULL)
        n_linked = s.scalar(select(func.count()).select_from(Page).where(Page.document_version_id == vid,
                                                                         Page.toc_node_id.is_not(None)))
        manual = s.scalar(select(TocNode).where(TocNode.document_version_id == vid, TocNode.source == "manual"))
        assert manual is not None and manual.parent_id is None  # re-parented, not cascaded away
    assert n_linked <= 1
    run_stage("toc_assign", vid)
    nodes2, pages2 = _snapshot(vid)
    gen2 = {k: v for k, v in nodes2.items() if k != manual.id}
    assert gen2 == nodes1  # same ids, same content, no duplicates
    # the manual single-page node is the most specific for page 14 and wins
    assert pages2[14] == manual.id
    assert {k: v for k, v in pages2.items() if k != 14} == {k: v for k, v in pages1.items() if k != 14}
