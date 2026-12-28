"""page_sections (toc_assign) and toc_refine (nested contents pages, heading-derived subsections) on synthetic
packs."""

from __future__ import annotations

import pymupdf
from sqlalchemy import select, update
from toc_synth import A3L, A4, Row, _drawing, _stamp, _text_lines, build_pack, draw_toc_page, run_stage

from eidos.db.models import GraphEdge, Page, PageSection, ReviewItem, TocNode
from eidos.db.session import session_scope
from eidos.extract.common import add_object
from eidos.ids import stable_id
from eidos.toc.api import get_tree, list_documents, node_for_page, sections_of_page

CONTENTS = [("1.0", "SCOPE", 3), ("2.0", "DESIGN REQUIREMENTS", 4), ("2.1", "MATERIALS", 5), ("2.2", "TESTING", 6),
            ("3.0", "DOCUMENTATION", 7), ("4.0", "ANNEXURES", 25)]


def build_nested_pack(path: str, *, extra_cover: bool = False) -> dict:
    """Cover (1), master TOC (2), a specification with its own contents page and numbered clauses, a drawing.
    extra_cover: the specification starts with an unnumbered cover sheet, so its printed page numbers ("Page k
    of 7" labels) are offset from document-relative numbering."""
    doc = pymupdf.open()
    spec_start = 3
    body = ["title", "contents"] + [c[1] for c in CONTENTS[:5]]
    spec_pages = (["cover"] if extra_cover else []) + body
    dwg_start = spec_start + len(spec_pages)
    total = dwg_start + 1
    cover = doc.new_page(width=A4[0], height=A4[1])
    _text_lines(cover, [(120, 300, "TENDER DOCUMENT", 28)])
    doc.new_page(width=A4[0], height=A4[1])
    labels = {}
    for i, kind in enumerate(spec_pages):
        pno = spec_start + i
        pg = doc.new_page(width=A4[0], height=A4[1])
        _stamp(pg, pno, total)
        lines = [(40, 50, "STANDARD SPECIFICATION No. 6-52-0021 Rev. 0", 10)]
        if kind == "cover":
            lines.append((150, 400, "TENDER SET - SPECIFICATIONS", 14))
        elif kind == "title":
            lines.append((40, 70, "STANDARD SPECIFICATION FOR CENTRIFUGAL PUMPS", 11))
        elif kind == "contents":
            lines.append((260, 100, "CONTENTS", 12))
            for k, (num, title, page) in enumerate(CONTENTS):
                lines.append((60, 140 + 18 * k, f"{num} {title} ........................ {page}", 9))
        else:
            num = next(c[0] for c in CONTENTS if c[1] == kind)
            lines += [(40, 120, f"{num} {kind}", 10), (40, 140, f"Requirements of clause {num} apply.", 9)]
        if kind != "cover":
            n_label = len(labels) + 1
            labels[pno] = f"Page {n_label} of {len(body)}"
            lines.append((260, 800, labels[pno], 9))
        _text_lines(pg, lines)
    dwg = doc.new_page(width=A3L[0], height=A3L[1])
    _stamp(dwg, dwg_start, total)
    _drawing(dwg, "7-75-0101", "STANDARD DRAWING FOR PUMP SUPPORTS")
    rows = [Row(["6-52-0021"], "0", ["STANDARD SPECIFICATION FOR CENTRIFUGAL PUMPS"], str(spec_start)),
            Row(["7-75-0101"], "0", ["STANDARD DRAWING FOR PUMP SUPPORTS"], str(dwg_start))]
    _stamp(doc[1], 2, total)
    draw_toc_page(doc[1], rows, 2)
    doc.save(path)
    doc.close()
    return {"labels": labels, "spec": (spec_start, dwg_start - 1), "total": total}


def _nodes(vid, source=None) -> dict:
    with session_scope() as s:
        q = select(TocNode).where(TocNode.document_version_id == vid)
        if source:
            q = q.where(TocNode.source == source)
        return {n.title: n for n in s.scalars(q)}


def _sections(vid) -> set:
    with session_scope() as s:
        return {(r.id, r.page_id, r.toc_node_id, r.role, r.method, r.status) for r in s.scalars(
            select(PageSection).where(PageSection.document_version_id == vid))}


def _refine_state(vid) -> tuple:
    with session_scope() as s:
        nodes = {(n.id, n.parent_id, n.start_page, n.end_page, n.verification_status) for n in s.scalars(
            select(TocNode).where(TocNode.document_version_id == vid, TocNode.source.in_(("nested_toc", "headings"))))}
        edges = {e.id for e in s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == vid,
                                                                 GraphEdge.stage == "toc_refine"))}
        reviews = {r.id for r in s.scalars(select(ReviewItem).where(ReviewItem.document_version_id == vid,
                                                                    ReviewItem.stage == "toc_refine"))}
    return nodes, edges, reviews, _sections(vid)


# ---------------------------------------------------------------------------------------------- page_sections
def test_page_sections_primary_and_ancestors(make_version, tmp_pdf):
    p = tmp_pdf()
    build_pack(p)
    vid = make_version(p, stamp_total=14, families={2: "toc", 3: "toc"})
    run_stage("toc", vid, docling=False)
    res = run_stage("toc_assign", vid)
    assert res.ok and res.counts["page_sections"] > 0
    with session_scope() as s:
        pages = {pg.page_number: pg for pg in s.scalars(select(Page).where(Page.document_version_id == vid))}
        nodes = {n.id: n for n in s.scalars(select(TocNode).where(TocNode.document_version_id == vid))}
        rows = list(s.scalars(select(PageSection).where(PageSection.document_version_id == vid)))
    by_page: dict = {}
    for r in rows:
        by_page.setdefault(r.page_id, []).append(r)
    p4 = pages[4]
    mine = {r.role: r for r in by_page[p4.id] if r.role == "primary"}
    prim = mine["primary"]
    assert prim.toc_node_id == p4.toc_node_id  # pages.toc_node_id stays the primary membership
    assert prim.method == "printed_toc" and prim.stage == "toc_assign"
    assert prim.id == stable_id("page_section", p4.id, prim.toc_node_id)
    anc = [r for r in by_page[p4.id] if r.role == "ancestor"]
    assert {nodes[r.toc_node_id].node_type for r in anc} == {"section", "pack"}
    assert next(r for r in anc if nodes[r.toc_node_id].node_type == "pack").status == "confirmed"
    smap = {"accepted": "confirmed", "corrected": "confirmed", "unverified": "provisional",
            "needs_review": "provisional"}
    for r in rows:
        if r.role == "primary":
            assert r.status == smap[nodes[r.toc_node_id].verification_status]
    assert any(r.status == "provisional" for r in rows if r.role == "primary")  # the off-by-one job spec
    assert sum(1 for r in rows if r.role == "primary") == sum(1 for pg in pages.values() if pg.toc_node_id)
    before = _sections(vid)
    run_stage("toc_assign", vid)
    assert _sections(vid) == before  # deterministic ids, no duplicates


# ---------------------------------------------------------------------------------------------- nested TOC
def test_nested_contents_page_creates_child_nodes(make_version, tmp_pdf):
    p = tmp_pdf("nested.pdf")
    info = build_nested_pack(p)
    vid = make_version(p, stamp_total=info["total"], families={2: "toc"})
    run_stage("toc", vid, docling=False)
    run_stage("toc_assign", vid)
    res = run_stage("toc_refine", vid)
    assert res.ok, res
    assert res.counts["nested_documents"] == 1
    nodes = _nodes(vid, "nested_toc")
    spans = {t: (n.start_page, n.end_page) for t, n in nodes.items()}
    assert spans == {"1.0 SCOPE": (5, 5), "2.0 DESIGN REQUIREMENTS": (6, 8), "2.1 MATERIALS": (7, 7),
                     "2.2 TESTING": (8, 8), "3.0 DOCUMENTATION": (9, 9), "4.0 ANNEXURES": (None, None)}
    docs = _nodes(vid)
    spec = next(n for n in docs.values() if n.doc_number_normalized == "6-52-0021")
    assert (spec.start_page, spec.end_page, spec.node_type) == (3, 9, "document")  # never re-parented
    assert nodes["1.0 SCOPE"].parent_id == spec.id and nodes["2.1 MATERIALS"].parent_id == nodes[
        "2.0 DESIGN REQUIREMENTS"].id
    assert nodes["2.1 MATERIALS"].depth == spec.depth + 2 and nodes["2.1 MATERIALS"].node_type == "subsection"
    assert nodes["2.0 DESIGN REQUIREMENTS"].verification_status == "accepted"
    assert nodes["2.0 DESIGN REQUIREMENTS"].metadata_["page_basis"] == "document_relative"
    assert nodes["2.0 DESIGN REQUIREMENTS"].metadata_["nested_toc_pages"] == [4]
    # unresolved printed page -> not in file + review item
    ann = nodes["4.0 ANNEXURES"]
    assert not ann.in_file and ann.verification_status == "needs_review"
    with session_scope() as s:
        rv = s.scalar(select(ReviewItem).where(ReviewItem.target_id == ann.id))
        assert rv is not None and rv.issue_type == "toc_refine_unresolved_span" and rv.state == "open"
        page8 = s.scalar(select(Page).where(Page.document_version_id == vid, Page.page_number == 8))
        roles = {(r.role, r.toc_node_id) for r in s.scalars(select(PageSection).where(PageSection.page_id == page8.id))}
        assert page8.toc_node_id == spec.id  # the primary membership is untouched
    assert ("nested", nodes["2.0 DESIGN REQUIREMENTS"].id) in roles
    assert ("nested", nodes["2.2 TESTING"].id) in roles
    assert ("primary", spec.id) in roles
    # routing prefers the deepest node, and still knows the document
    hit = node_for_page(vid, 8)
    assert hit["id"] == str(nodes["2.2 TESTING"].id) and hit["document_node_id"] == str(spec.id)
    assert node_for_page(vid, 4)["id"] == str(spec.id)  # contents page itself: only the document
    assert [x["role"] for x in sections_of_page(vid, 7)][:2] == ["nested", "nested"]
    tree = get_tree(vid)
    flat = []
    stack = list(tree)
    while stack:
        x = stack.pop()
        flat.append(x)
        stack += x["children"]
    spec_d = next(x for x in flat if x["id"] == str(spec.id))
    assert [c["title"] for c in spec_d["children"]][:3] == ["1.0 SCOPE", "2.0 DESIGN REQUIREMENTS", "3.0 DOCUMENTATION"]
    assert all(d["source"] not in ("nested_toc", "headings") for d in list_documents(vid))
    # idempotent re-run
    state = _refine_state(vid)
    run_stage("toc_refine", vid)
    assert _refine_state(vid) == state


def test_nested_contents_uses_printed_labels(make_version, tmp_pdf):
    p = tmp_pdf("nested_labels.pdf")
    info = build_nested_pack(p, extra_cover=True)
    vid = make_version(p, stamp_total=info["total"], families={2: "toc"})
    with session_scope() as s:
        for pno, lab in info["labels"].items():
            s.execute(update(Page).where(Page.document_version_id == vid, Page.page_number == pno)
                      .values(printed_label=lab))
    run_stage("toc", vid, docling=False)
    run_stage("toc_assign", vid)
    assert run_stage("toc_refine", vid).ok
    nodes = _nodes(vid, "nested_toc")
    spans = {t: (n.start_page, n.end_page) for t, n in nodes.items() if n.in_file}
    assert spans == {"1.0 SCOPE": (6, 6), "2.0 DESIGN REQUIREMENTS": (7, 9), "2.1 MATERIALS": (8, 8),
                     "2.2 TESTING": (9, 9), "3.0 DOCUMENTATION": (10, 10)}
    assert nodes["1.0 SCOPE"].metadata_["page_basis"] == "printed_label"


# ---------------------------------------------------------------------------------------------- headings
def _heading(s, page, text, clause, level, path):
    return add_object(s, page, stage="docling_extract", object_type="heading", extraction_method="docling",
                      content_text=text, title=text.split(" ", 1)[1],
                      structured={"level": level, "clause_no": clause, "heading": text.split(" ", 1)[1],
                                  "section_path": path},
                      bbox={"x0": 0.07, "y0": 0.1 + 0.05 * level, "x1": 0.5, "y1": 0.12 + 0.05 * level})


def test_heading_derived_subsections(make_version, tmp_pdf):
    p = tmp_pdf()
    build_pack(p)
    vid = make_version(p, stamp_total=14, families={2: "toc", 3: "toc"})
    run_stage("toc", vid, docling=False)
    run_stage("toc_assign", vid)
    with session_scope() as s:
        pg = {x.page_number: x for x in s.scalars(select(Page).where(Page.document_version_id == vid))}
        h = {
            "1.0": _heading(s, pg[7], "1.0 SCOPE", "1.0", 1, ["1.0 SCOPE"]),
            "1.1": _heading(s, pg[7], "1.1 GENERAL", "1.1", 2, ["1.0 SCOPE", "1.1 GENERAL"]),
            "2.0": _heading(s, pg[8], "2.0 DESIGN", "2.0", 1, ["2.0 DESIGN"]),
            "2.1": _heading(s, pg[8], "2.1 BODY", "2.1", 2, ["2.0 DESIGN", "2.1 BODY"]),
            "2.1.1": _heading(s, pg[8], "2.1.1 CASTINGS", "2.1.1", 3, ["2.0 DESIGN", "2.1 BODY", "2.1.1 CASTINGS"]),
        }
        entry = add_object(s, pg[7], stage="docling_extract", object_type="toc_entry", extraction_method="docling",
                           content_text="2.0 DESIGN ..... 2", structured={"entry": "2.0 DESIGN", "page": "2"})
    res = run_stage("toc_refine", vid, toc={"refine": {"max_depth": 2}})
    assert res.ok, res
    assert res.counts["heading_documents"] == 1 and res.counts["folded_by_depth"] == 1
    nodes = _nodes(vid, "headings")
    spans = {t: (n.start_page, n.end_page) for t, n in nodes.items()}
    assert spans == {"1.0 SCOPE": (7, 7), "1.1 GENERAL": (7, 7), "2.0 DESIGN": (8, 8), "2.1 BODY": (8, 8)}
    assert all(n.verification_status == "unverified" and n.node_type == "subsection" for n in nodes.values())
    spec = next(n for n in _nodes(vid).values() if n.doc_number_normalized == "6-52-0014")
    assert nodes["1.0 SCOPE"].parent_id == spec.id and nodes["2.1 BODY"].parent_id == nodes["2.0 DESIGN"].id
    with session_scope() as s:
        ps = list(s.scalars(select(PageSection).where(PageSection.toc_node_id == nodes["2.0 DESIGN"].id)))
        assert [(r.role, r.method, r.status) for r in ps] == [("derived", "headings", "provisional")]
        hos = {(e.src_id, e.tgt_id) for e in s.scalars(select(GraphEdge).where(
            GraphEdge.document_version_id == vid, GraphEdge.rel_type == "HEADING_OF_SECTION"))}
        assert (h["2.0"].id, nodes["2.0 DESIGN"].id) in hos and (h["1.1"].id, nodes["1.1 GENERAL"].id) in hos
        assert not any(src == h["2.1.1"].id for src, _ in hos)  # folded by max_depth
        mts = list(s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == vid,
                                                     GraphEdge.rel_type == "MAPS_TO_SECTION",
                                                     GraphEdge.stage == "toc_refine")))  # toc writes its own
        assert [(e.src_id, e.tgt_id, e.tier) for e in mts] == [(entry.id, nodes["2.0 DESIGN"].id, "EXTRACTED")]
    assert node_for_page(vid, 8)["id"] in {str(nodes["2.0 DESIGN"].id), str(nodes["2.1 BODY"].id)}
    assert node_for_page(vid, 8)["id"] == str(nodes["2.1 BODY"].id)  # deepest wins
    state = _refine_state(vid)
    run_stage("toc_refine", vid, toc={"refine": {"max_depth": 2}})
    assert _refine_state(vid) == state
