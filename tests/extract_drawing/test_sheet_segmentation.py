"""drawing_extract on synthetic multi-view sheets: regions, drawing_view objects, graph edges, coverage, review
items, cross-sheet references, idempotency (deterministic ids). Synthetic PDFs only."""

from __future__ import annotations

from sheet_fixtures import STRAY_TEXT
from sqlalchemy import select

from eidos.db.models import GraphEdge, GraphEdgeEvidence, InformationObject, PageCoverage, Region, ReviewItem
from eidos.db.session import session_scope
from eidos.extract.drawing_stage import STAGE, XREF_STAGE
from eidos.extract.drawing_stage import run as run_drawing
from eidos.pipeline.stages import StageContext

TOCS = {"ga": {"doc_number": "AR-B-101-0001", "title": "ARCHITECTURAL GA DRAWINGS", "doc_kind": "drawing",
               "discipline": "civil", "start_page": 1, "end_page": 2}}
XTOCS = {"s1": {"doc_number": "7-31-0020", "title": "PLAN OF PUMP HOUSE", "doc_kind": "drawing",
                "start_page": 1, "end_page": 1},
         "s2": {"doc_number": "7-31-0021", "title": "DETAILS OF PUMP HOUSE", "doc_kind": "drawing",
                "start_page": 2, "end_page": 3}}


def _run(vid, force=False):
    res = run_drawing(StageContext(vid, STAGE, workers=2, force=force))
    assert res.ok and not res.failed_pages, res
    return res


def _snapshot(s, vid) -> dict:
    return {"regions": {r.id for r in s.scalars(select(Region).where(Region.document_version_id == vid))},
            "objects": {o.id for o in s.scalars(select(InformationObject).where(
                InformationObject.document_version_id == vid))},
            "edges": {e.id for e in s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == vid))}}


def test_multiview_sheet_vector_and_raster(make_version):
    ids = make_version([{"kind": "multiview", "toc": "ga"}, {"kind": "multiview_raster", "toc": "ga"}], TOCS)
    vid, (p_vec, p_ras) = ids["version_id"], ids["page_ids"]
    res = _run(vid)
    assert res.counts["pages"] == 2 and res.counts["views"] >= 9 + 8
    with session_scope() as s:
        regs = list(s.scalars(select(Region).where(Region.page_id == p_vec)))
        by_id = {r.id: r for r in regs}
        da = next(r for r in regs if r.region_type == "drawing_area")
        views = {r.label: r for r in regs if r.region_type == "view"}
        assert set(views) == {"GROUND FLOOR PLAN", "TERRACE PLAN", "FRONT ELEVATION", "DETAIL 2", "KEY PLAN",
                              "SECTION A-A", "Panel 1", "FINISHES SCHEDULE", "DETAIL 1"}
        # views are parented (the old bug): drawing area, or the enclosing view for nested ones
        assert views["DETAIL 2"].parent_region_id == views["TERRACE PLAN"].id
        assert all(r.parent_region_id == da.id for k, r in views.items() if k != "DETAIL 2")
        assert views["SECTION A-A"].region_subtype == "section" and views["Panel 1"].region_subtype == "panel"
        assert views["FINISHES SCHEDULE"].region_subtype == "schedule"
        assert {r.region_type for r in regs} >= {"title_block", "revision_table", "notes", "legend", "border",
                                                 "residual"}
        dv = {o.title: o for o in s.scalars(select(InformationObject).where(
            InformationObject.page_id == p_vec, InformationObject.object_type == "drawing_view"))}
        assert dv["SECTION A-A"].structured_content["view_id"] == "A-A"
        assert dv["SECTION A-A"].structured_content["scale"] == "1:50"
        assert dv["SECTION A-A"].region_id == views["SECTION A-A"].id
        assert dv["Panel 1"].status == "candidate" and dv["DETAIL 1"].status == "observed"
        assert set(dv["DETAIL 1"].structured_content["signals"]) == {"ink", "label"}
        residual = s.scalar(select(InformationObject).where(InformationObject.page_id == p_vec,
                                                            InformationObject.object_type == "residual_text"))
        assert residual.content_text == STRAY_TEXT and by_id[residual.region_id].region_type == "residual"

        # ---- edges
        edges = list(s.scalars(select(GraphEdge).where(GraphEdge.page_id == p_vec)))
        kinds = {(e.rel_type, e.tier, e.status) for e in edges}
        assert {("HAS_VIEW", "EXTRACTED", "confirmed"), ("CHILD_VIEW_OF", "EXTRACTED", "confirmed"),
                ("IN_VIEW", "EXTRACTED", "confirmed"), ("APPLIES_TO", "EXTRACTED", "confirmed"),
                ("REFERENCES_NOTE", "EXTRACTED", "confirmed"), ("SECTION_CUT_IN", "INFERRED", "candidate"),
                ("LOCATES", "INFERRED", "candidate"), ("REFERENCES_VIEW", "INFERRED", "candidate")} <= kinds
        has_view = [e for e in edges if e.rel_type == "HAS_VIEW"]
        assert {e.tgt_id for e in has_view} == {r.id for k, r in views.items() if k != "DETAIL 2"}
        assert all(e.src_id == da.id for e in has_view)
        cut = next(e for e in edges if e.rel_type == "SECTION_CUT_IN")
        assert (cut.src_id, cut.tgt_id, cut.confidence) == (views["SECTION A-A"].id, views["GROUND FLOOR PLAN"].id, 0.85)
        ev = list(s.scalars(select(GraphEdgeEvidence).where(GraphEdgeEvidence.edge_id == cut.id)))
        assert len(ev) == 2 and all(x.source_text == "A" and x.rule and x.bbox_normalized for x in ev)
        note = next(e for e in edges if e.rel_type == "REFERENCES_NOTE")
        assert s.get(InformationObject, note.tgt_id).structured_content["number"] == "3"
        refs = [e for e in edges if e.rel_type == "REFERENCES_VIEW"]
        assert refs and all(e.stage == XREF_STAGE and e.tgt_id == views["DETAIL 1"].id for e in refs)
        assert {s.get(InformationObject, e.src_id).content_text for e in refs} == {"SEE DETAIL 1", "1"}
        tb = s.scalar(select(InformationObject).where(InformationObject.page_id == p_vec,
                                                      InformationObject.object_type == "title_block"))
        applies_tb = {e.tgt_id for e in edges if e.rel_type == "APPLIES_TO" and e.src_id == tb.id}
        assert applies_tb == {r.id for r in views.values()}
        assert all(e.attributes == {"scope": "sheet"} for e in edges if e.rel_type == "APPLIES_TO")
        fcu = s.scalar(select(InformationObject).where(InformationObject.page_id == p_vec,
                                                       InformationObject.title == "FCU-101"))
        assert any(e.rel_type == "IN_VIEW" and e.src_id == fcu.id and e.tgt_id == views["GROUND FLOOR PLAN"].id
                   for e in edges)

        # ---- coverage: every word accounted for; residual ink low (vector) / measured (raster)
        cov = {c.page_id: c for c in s.scalars(select(PageCoverage).where(PageCoverage.stage == STAGE,
                                                                          PageCoverage.page_id.in_([p_vec, p_ras])))}
        mv = cov[p_vec].metrics
        assert mv["word_coverage"] == 1.0 and mv["residual_words"] == len(STRAY_TEXT.split())
        assert mv["residual_ink_share"] < 0.08 and mv["n_views"] == 9 and cov[p_vec].state == "complete"
        assert {g["kind"] for g in cov[p_vec].gaps} == {"residual_words", "unlabelled_views"}
        mr = cov[p_ras].metrics
        assert mr["word_coverage"] == 1.0 and mr["n_words"] == 0 and mr["n_views"] >= 8
        assert mr["residual_ink_share"] is not None and 0 <= mr["residual_ink_share"] < 0.2
        ras_views = list(s.scalars(select(Region).where(Region.page_id == p_ras, Region.region_type == "view")))
        assert all(r.parent_region_id is not None for r in ras_views)
        assert not s.scalars(select(ReviewItem).where(ReviewItem.page_id == p_vec, ReviewItem.stage == STAGE)).all()
        before = _snapshot(s, vid)

    # ---- re-run with force: identical region / object / edge id sets
    _run(vid, force=True)
    with session_scope() as s:
        assert _snapshot(s, vid) == before


def test_residual_ink_review_item(make_version):
    """A page whose ink lies mostly outside every zone gets a review item and a partial coverage state."""
    import pymupdf as fitz

    from eidos.storage import get_storage, keys

    ids = make_version([{"kind": "xref", "sheet": 3}], {})
    vid, pid = ids["version_id"], ids["page_ids"][0]
    # replace the source with a sheet of scattered small marks (no panel big enough, no label)
    doc = fitz.open()
    pg = doc.new_page(width=1191, height=842)
    for i in range(12):
        for j in range(8):
            pg.draw_circle((80 + 90 * i, 80 + 90 * j), 6, fill=(0, 0, 0))
    get_storage().put_bytes(keys(vid)["source"], doc.tobytes())
    _run(vid)
    with session_scope() as s:
        cov = s.scalar(select(PageCoverage).where(PageCoverage.page_id == pid, PageCoverage.stage == STAGE))
        assert cov.state == "partial" and cov.metrics["residual_ink_share"] > 0.08 and cov.review_count == 1
        item = s.scalar(select(ReviewItem).where(ReviewItem.page_id == pid, ReviewItem.issue_type == "residual_ink"))
        assert item is not None and item.state == "open" and item.target_kind == "region"
        assert s.get(Region, item.target_id).region_type == "residual"


def test_cross_sheet_references(make_version):
    ids = make_version([{"kind": "xref", "sheet": 1, "toc": "s1"}, {"kind": "xref", "sheet": 2, "toc": "s2"},
                        {"kind": "xref", "sheet": 3, "toc": "s2"}], XTOCS)
    vid, (p1, p2, p3) = ids["version_id"], ids["page_ids"]
    res = _run(vid)
    assert res.counts["xref_references_view"] >= 5 and res.counts["xref_continues_to"] == 1
    with session_scope() as s:
        views = {(r.page_id, r.label): r for r in s.scalars(select(Region).where(
            Region.document_version_id == vid, Region.region_type == "view"))}
        area1 = s.scalar(select(Region).where(Region.page_id == p1, Region.region_type == "drawing_area"))
        callouts = {o.content_text: o for o in s.scalars(select(InformationObject).where(
            InformationObject.page_id == p1, InformationObject.object_type == "callout"))}
        assert callouts["A/7-31-0021"].structured_content["target_doc_normalized"] == "7-31-0021"

        def out(text, rel="REFERENCES_VIEW"):
            return list(s.scalars(select(GraphEdge).where(GraphEdge.src_id == callouts[text].id,
                                                          GraphEdge.rel_type == rel)))

        cross = out("A/7-31-0021")
        assert [(e.tgt_id, e.tier, e.status) for e in cross] == [(views[(p2, "DETAIL A")].id, "INFERRED", "candidate")]
        assert cross[0].attributes["resolution"] == "cross_sheet" and cross[0].attributes["target_page"] == 2
        same = out("SEE DETAIL B")
        assert [(e.tgt_id, e.tier) for e in same] == [(views[(p1, "DETAIL B")].id, "INFERRED")]
        assert same[0].confidence == 0.95 and same[0].attributes["resolution"] == "same_sheet"
        amb = out("C/7-31-0021")
        assert {e.tgt_id for e in amb} == {views[(p2, "DETAIL C")].id, views[(p3, "DETAIL C")].id}
        assert all(e.tier == "AMBIGUOUS" and e.status == "needs_review" and e.confidence <= 0.3 for e in amb)
        missing = out("SEE DETAIL Z")
        assert [(e.tgt_id, e.tier) for e in missing] == [(area1.id, "AMBIGUOUS")]
        assert missing[0].attributes["missing_view"] is True
        cont = out("CONT. ON SHEET 7-31-0021", "CONTINUES_TO")
        assert [(e.tgt_kind, e.tgt_id, e.tier) for e in cont] == [("toc_node", ids["toc_ids"]["s2"], "INFERRED")]
        reviews = list(s.scalars(select(ReviewItem).where(ReviewItem.document_version_id == vid,
                                                          ReviewItem.stage == XREF_STAGE)))
        assert len(reviews) == 3  # two ambiguous C targets + missing Z
        ev = s.scalar(select(GraphEdgeEvidence).where(GraphEdgeEvidence.edge_id == cross[0].id))
        assert ev.source_text == "A/7-31-0021" and ev.rule == "callout_patterns:split_bubble" and ev.bbox_normalized
        before = _snapshot(s, vid)
        n_reviews = len(reviews)

    # idempotent: only page 2 re-run -> the cross-sheet pass rebuilds the same edges for the whole version
    run_drawing(StageContext(vid, STAGE, page_numbers=[2], workers=1, force=True))
    with session_scope() as s:
        assert _snapshot(s, vid) == before
        assert len(s.scalars(select(ReviewItem).where(ReviewItem.document_version_id == vid,
                                                      ReviewItem.stage == XREF_STAGE)).all()) == n_reviews
