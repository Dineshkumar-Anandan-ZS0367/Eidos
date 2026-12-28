"""Graph foundation: deterministic ids, edge policy (tiers, collapse, ownership), review items, coverage,
bounded traversal, the graph_edges_all view and the idempotent migration."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import func, select, text

from eidos.db.models import GraphEdge, GraphEdgeEvidence, PageCoverage, Region, ReviewItem
from eidos.db.session import get_engine, init_db, session_scope
from eidos.extract.common import add_object, add_region, clear_stage_outputs
from eidos.graph import EdgeEvidence, add_edge, clear_edges, neighbors, prune_dangling_edges, upsert_coverage
from eidos.graph.api import EdgeError, snap_confidence
from eidos.ids import IdScope, bbox_key, stable_id, text_key


def test_stable_ids_and_scope():
    assert stable_id("x", 1, "a") == stable_id("x", 1, "a")
    assert stable_id("entity", "v", "equipment", "P-101A") != stable_id("entity", "v", "equipment", "P-101B")
    sc = IdScope()
    a, b = sc.alloc("o", "same"), sc.alloc("o", "same")
    assert a != b and a == stable_id("o", "same")
    sc2 = IdScope()
    assert [sc2.alloc("o", "same"), sc2.alloc("o", "same")] == [a, b]  # ordinal is deterministic
    assert bbox_key({"x0": 0.12341, "y0": 0, "x1": 1, "y1": 1}) == "0.123,0.000,1.000,1.000"
    assert text_key("  Hello   World ") == text_key("hello world")


def test_region_object_ids_reproduce_after_rerun(version):
    pid = version["page_ids"][1]
    from eidos.db.models import Page

    def produce():
        with session_scope() as s:
            page = s.get(Page, pid)
            clear_stage_outputs(s, [pid], "rerun_stage")
            r = add_region(s, page, stage="rerun_stage", region_type="notes",
                           bbox={"x0": 0.7, "y0": 0.1, "x1": 0.95, "y1": 0.5}, detector="t")
            o1 = add_object(s, page, stage="rerun_stage", object_type="note", extraction_method="rules",
                            content_text="NOTE 1", region=r)
            o2 = add_object(s, page, stage="rerun_stage", object_type="note", extraction_method="rules",
                            content_text="NOTE 1", region=r)  # identical twin -> ordinal
            return r.id, o1.id, o2.id, o1.observed_type, o1.normalized_type

    first, second = produce(), produce()
    assert first == second
    assert first[1] != first[2]
    assert first[3] == first[4] == "note"


def test_add_edge_defaults_collapse_and_evidence(version):
    v, vid = version, version["version_id"]
    with session_scope() as s:
        e = add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", v["tag"]), tgt=("region", v["view_a"]),
                     stage="t_stage", page_id=v["page_ids"][0],
                     evidence=EdgeEvidence(page_id=v["page_ids"][0], bbox={"x0": .1, "y0": .1, "x1": .15, "y1": .12},
                                           rule="contain"))
        assert (e.tier, e.status, e.confidence) == ("EXTRACTED", "confirmed", 1.0)
        # same edge from a VLM pass in another stage: collapsed, kept in also_seen, tier stays EXTRACTED
        e2 = add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", v["tag"]),
                      tgt=("region", v["view_a"]), stage="vlm_stage", method="vlm", confidence=0.8,
                      page_id=v["page_ids"][0], evidence=EdgeEvidence(evidence_type="vlm_claim", text="P-101A"))
        assert e2.id == e.id and e2.tier == "EXTRACTED" and len(e2.also_seen) == 1
        assert e2.also_seen[0]["confidence"] == 0.85  # snapped
        # repeat of the vlm finding does not pile up also_seen
        add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", v["tag"]), tgt=("region", v["view_a"]),
                 stage="vlm_stage", method="vlm", confidence=0.8, page_id=v["page_ids"][0])
        assert len(s.get(GraphEdge, e.id).also_seen) == 1
        n_ev = s.scalar(select(func.count()).select_from(GraphEdgeEvidence).where(GraphEdgeEvidence.edge_id == e.id))
        assert n_ev == 2


def test_kind_enforcement_and_unknown_type(version):
    v = version
    with session_scope() as s:
        with pytest.raises(EdgeError):
            add_edge(s, version_id=v["version_id"], rel_type="CELL_OF_ROW", src=("page", v["page_ids"][0]),
                     tgt=("region", v["view_a"]), stage="t")
        with pytest.raises(EdgeError):
            add_edge(s, version_id=v["version_id"], rel_type="NOT_A_TYPE", src=("object", v["tag"]),
                     tgt=("region", v["view_a"]), stage="t")


def test_ambiguous_edge_creates_review_and_ownership_handover(version):
    v, vid = version, version["version_id"]
    with session_scope() as s:
        e = add_edge(s, version_id=vid, rel_type="REFERENCES_VIEW", src=("region", v["view_b"]),
                     tgt=("region", v["view_a"]), stage="bind", tier="AMBIGUOUS", confidence=0.6,
                     page_id=v["page_ids"][0])
        assert e.status == "needs_review" and e.confidence == 0.3
        r = s.scalar(select(ReviewItem).where(ReviewItem.target_id == e.id))
        assert r is not None and r.state == "open" and r.issue_type == "edge_references_view"
        # another stage confirms it deterministically -> tier upgraded
        add_edge(s, version_id=vid, rel_type="REFERENCES_VIEW", src=("region", v["view_b"]),
                 tgt=("region", v["view_a"]), stage="callouts", page_id=v["page_ids"][0])
        assert s.get(GraphEdge, e.id).tier == "EXTRACTED"
    with session_scope() as s:
        assert clear_edges(s, version_id=vid, stage="bind", page_ids=[v["page_ids"][0]]) == 0  # handed over
        e = s.get(GraphEdge, e.id)
        assert e.stage == "callouts" and e.also_seen == []
        assert clear_edges(s, version_id=vid, stage="callouts") == 1
        assert s.get(GraphEdge, e.id) is None


def test_view_structural_and_neighbors_hub_skip(version):
    v, vid = version, version["version_id"]
    with session_scope() as s:
        add_edge(s, version_id=vid, rel_type="SECTION_CUT_IN", src=("region", v["view_a"]),
                 tgt=("region", v["view_b"]), stage="t_stage", method="deterministic", tier="INFERRED",
                 confidence=0.85)
        rels = {r[0] for r in s.execute(text("SELECT rel_type FROM graph_edges_all WHERE document_version_id = :v"),
                                        {"v": vid})}
        assert {"CHILD_REGION_OF", "REGION_OF_PAGE", "IN_REGION", "ON_PAGE", "IN_SECTION", "BELONGS_TO_SECTION",
                "SECTION_CUT_IN"} <= rels
        g = neighbors(s, [("object", v["tag"])], version_id=vid, depth=2)
        ids = set(g["nodes"])
        assert v["view_a"] in ids and v["page_ids"][0] in ids
        assert v["view_b"] in ids  # tag -> view_a -> (section cut) view_b
        g2 = neighbors(s, [("object", v["tag"])], version_id=vid, depth=2, rel_types=["IN_REGION"])
        assert set(g2["nodes"]) == {v["tag"], v["view_a"]}
        # page 1 has many structural neighbours; with a tiny hub limit it is returned but not expanded
        g3 = neighbors(s, [("object", v["tag"])], version_id=vid, depth=2, hub_max_degree=2)
        assert g3["nodes"][v["page_ids"][0]].get("hub") is True


def test_coverage_upsert_and_prune(version):
    v, vid = version, version["version_id"]
    with session_scope() as s:
        upsert_coverage(s, version_id=vid, page_id=v["page_ids"][0], stage="t", state="partial",
                        metrics={"word_coverage": 0.9})
        upsert_coverage(s, version_id=vid, page_id=v["page_ids"][0], stage="t", state="complete",
                        metrics={"word_coverage": 1.0})
        rows = s.scalars(select(PageCoverage).where(PageCoverage.page_id == v["page_ids"][0])).all()
        assert len(rows) == 1 and rows[0].state == "complete"
        add_edge(s, version_id=vid, rel_type="APPLIES_TO", src=("region", v["view_b"]), tgt=("region", v["view_a"]),
                 stage="t")
        s.delete(s.get(Region, v["view_b"]))
        s.flush()
        assert prune_dangling_edges(s, vid) == 1


def test_snap_confidence():
    assert snap_confidence("INFERRED", 0.9) in (0.85, 0.95)
    assert snap_confidence("INFERRED", 0.56) == 0.55
    assert snap_confidence("AMBIGUOUS", 0.9) == 0.3
    assert snap_confidence("EXTRACTED", 0.1) == 1.0


def test_migration_adds_missing_columns():
    """Runs against its own database (eidos_migrate_test) so it cannot disturb concurrent test runs."""
    url = os.environ.get("EIDOS_MIGRATE_TEST_DATABASE_URL",
                         "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_migrate_test")
    init_db(url)
    with get_engine(url).begin() as c:
        c.execute(text("ALTER TABLE pages DROP COLUMN IF EXISTS printed_label"))
        c.execute(text("ALTER TABLE information_objects DROP COLUMN IF EXISTS status"))
    added = init_db(url)
    assert {"pages.printed_label", "information_objects.status"} <= set(added)
    assert init_db(url) == []  # idempotent
    with get_engine(url).begin() as c:
        assert c.execute(text("SELECT count(*) FROM graph_edges_all")).scalar() >= 0
