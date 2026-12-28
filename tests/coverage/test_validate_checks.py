"""validate: the lossless-accounting / graph-consistency checks (counts + examples) on a synthetic version with one
defect of every kind."""

from __future__ import annotations

import uuid

from eidos.db.models import Entity, GraphEdge, Page, TableGroup
from eidos.db.session import session_scope
from eidos.extract.common import CellSpec, add_object, add_region, add_table
from eidos.graph import EdgeEvidence, add_edge, upsert_coverage
from eidos.ids import stable_id
from eidos.index.validate import run_validate
from eidos.storage import keys

from .conftest import PREFIX

BOX = {"x0": 0.1, "y0": 0.1, "x1": 0.3, "y1": 0.2}


def ev(page_id):
    return EdgeEvidence(page_id=page_id, bbox=BOX, rule="test")


def defective_version(make_version) -> dict:
    built = make_version(["text", "drawing", "blank"])
    p1, p2, p3 = (built.page_ids[i] for i in (1, 2, 3))
    v = built.version_id
    with session_scope() as s:
        page2 = s.get(Page, p2)
        a = add_object(s, page2, stage="t", object_type="paragraph", extraction_method="rules", content_text="A",
                       bbox=BOX)
        b = add_object(s, page2, stage="t", object_type="caption", extraction_method="rules", content_text="B",
                       bbox=BOX)
        callout = add_object(s, page2, stage="t", object_type="callout", object_subtype="view_ref",
                             extraction_method="rules", content_text="SEE DETAIL A", bbox=BOX)
        # region outside its parent
        parent = add_region(s, page2, stage="t", region_type="drawing_area", detector="t",
                            bbox={"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5})
        add_region(s, page2, stage="t", region_type="view", detector="t", parent_region_id=parent.id,
                   bbox={"x0": 0.2, "y0": 0.2, "x1": 0.8, "y1": 0.4})
        add_region(s, page2, stage="t", region_type="view", detector="t", parent_region_id=parent.id,
                   bbox={"x0": 0.2, "y0": 0.2, "x1": 0.4, "y1": 0.4})
        # two vlm candidates, one of them processed
        add_region(s, page2, stage="docling_extract", region_type="figure", detector="docling", route="vlm_candidate",
                   bbox={"x0": 0.6, "y0": 0.6, "x1": 0.9, "y1": 0.9}, metadata={"picture_class": "flow_chart"})
        done = add_region(s, page2, stage="docling_extract", region_type="figure", detector="docling",
                          route="vlm_candidate", bbox={"x0": 0.6, "y0": 0.1, "x1": 0.9, "y1": 0.3})
        add_region(s, page2, stage="vlm_diagrams", region_type="diagram", detector="vlm", parent_region_id=done.id,
                   bbox={"x0": 0.6, "y0": 0.1, "x1": 0.9, "y1": 0.3})
        # edges: fine, ambiguous, no evidence, dangling, kind violation
        add_edge(s, version_id=v, rel_type="CAPTION_OF", src=("object", b.id), tgt=("object", a.id), stage="t",
                 page_id=p2, evidence=ev(p2))
        add_edge(s, version_id=v, rel_type="REFERENCES_NOTE", src=("object", callout.id), tgt=("object", a.id),
                 stage="t", tier="AMBIGUOUS", page_id=p2, evidence=ev(p2))
        add_edge(s, version_id=v, rel_type="NEXT_LIST_ITEM", src=("object", a.id), tgt=("object", b.id),
                 stage="t", page_id=p2)
        add_edge(s, version_id=v, rel_type="CONTINUES_ON", src=("object", a.id),
                 tgt=("object", stable_id("object", "gone")), stage="t", page_id=p2, evidence=ev(p2))
        s.add(GraphEdge(id=uuid.uuid4(), document_version_id=v, rel_type="CAPTION_OF", src_kind="page", src_id=p2,
                        tgt_kind="object", tgt_id=a.id, method="deterministic", tier="EXTRACTED", confidence=1.0,
                        status="confirmed", stage="t", attributes={}, also_seen=[]))
        # orphan entity
        s.add(Entity(document_version_id=v, entity_type="equipment", canonical_name="P-999"))
        # table group with a single fragment + a continuation flag without a group
        t1 = add_object(s, page2, stage="t", object_type="table", extraction_method="rules", bbox=BOX)
        b1 = add_table(s, t1, [CellSpec(0, 0, "x")], n_rows=1, n_cols=1)
        g = TableGroup(id=stable_id("table_group", b1.table.id), document_version_id=v, n_fragments=1)
        s.add(g)
        s.flush()
        b1.table.table_group_id, b1.table.fragment_index = g.id, 0
        t2 = add_object(s, page2, stage="t", object_type="table", extraction_method="rules",
                        bbox={"x0": 0.1, "y0": 0.5, "x1": 0.3, "y1": 0.6})
        b2 = add_table(s, t2, [CellSpec(0, 0, "y")], n_rows=1, n_cols=1)
        b2.table.repeated_header = True
        # coverage rows: page 2 only (low extracted coverage, words lost, docling items unmapped)
        upsert_coverage(s, version_id=v, page_id=p2, stage="coverage", state="partial",
                        metrics={"words_total": 10, "word_coverage": 0.9, "word_coverage_extracted": 0.4})
        upsert_coverage(s, version_id=v, page_id=p2, stage="docling_extract", state="partial",
                        metrics={"docling_item_coverage": 0.5}, gaps=[{"kind": "docling_item_unmapped",
                                                                        "ref": "#/texts/9"}])
    return {"built": built, "p1": p1, "p3": p3}


def test_validate_reports_graph_and_coverage_checks(make_version, storage):
    d = defective_version(make_version)
    v = d["built"].version_id
    res = run_validate(v, storage=storage, index_overrides={"text_collection": f"{PREFIX}text",
                                                             "toc_collection": f"{PREFIX}toc"})
    assert res.ok
    c = res.counts["checks"]
    assert c["pages_without_objects"] == 1  # page 1 (text); the blank page 3 is allowed to be empty
    assert c["pages_without_coverage"] == 2
    assert c["low_word_coverage"] == 1 and c["words_not_accounted"] == 1
    assert c["docling_items_unmapped"] == 1
    assert c["orphan_entities"] == 1
    assert c["regions_outside_parent"] == 1
    assert c["vlm_candidates_unprocessed"] == 1
    assert c["ambiguous_edges_open"] == 1
    assert c["unresolved_view_callouts"] == 1
    assert c["edges_without_evidence"] == 2  # NEXT_LIST_ITEM + the raw kind-violating row
    assert c["edge_kind_violations"] == 1
    assert c["dangling_edges"] == 1
    assert c["table_group_issues"] == 2
    report = storage.get_json(keys(v)["validate_report"])
    chk = report["checks"]
    assert chk["pages_without_objects"]["examples"] == [{"page_number": 1, "page_family": "text"}]
    assert chk["pages_without_coverage"]["examples"] == [1, 3]
    assert chk["low_word_coverage"]["examples"][0]["word_coverage_extracted"] == 0.4
    assert chk["edge_kind_violations"]["examples"][0]["problem"].startswith("src kind page")
    assert chk["dangling_edges"]["examples"][0]["missing"] == "tgt:object"
    assert chk["vlm_candidates_unprocessed"]["examples"][0]["picture_class"] == "flow_chart"
    assert chk["orphan_entities"]["examples"][0]["name"] == "P-999"
    msgs = " ".join(i["message"] for i in report["issues"])
    for phrase in ("have no extracted items", "word coverage below", "point at items that no longer exist",
                   "node kinds their link type does not allow", "routed to the diagram reader",
                   "table groups / fragments are inconsistent", "neither extracted nor kept as residual"):
        assert phrase in msgs, phrase
    # count only: validation never prunes
    with session_scope() as s:
        assert s.query(GraphEdge).filter(GraphEdge.document_version_id == v).count() == 5
