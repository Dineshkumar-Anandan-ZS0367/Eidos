"""Printed TOC, geometric parser only (words.json from the ingest contract) + link annotations."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from toc_synth import build_pack, run_stage

from eidos.db.models import ExtractionRun, GraphEdge, InformationObject, Page, TocNode
from eidos.db.session import session_scope
from eidos.storage import get_storage
from eidos.toc.api import find_nodes_by_doc_number, get_tree, list_documents, node_for_page


@pytest.fixture
def pack(make_version, tmp_pdf):
    p = tmp_pdf()
    build_pack(p)
    vid = make_version(p, stamp_total=14, families={2: "toc", 3: "toc"})
    res = run_stage("toc", vid, docling=False)
    res2 = run_stage("toc_assign", vid)
    docs = {d["doc_number_normalized"]: d for d in list_documents(vid) if d["doc_number_normalized"]}
    return vid, res, res2, docs


def test_rows_and_wrapped_merge(pack):
    _, res, _, docs = pack
    assert res.ok and res.counts["source"] == "printed_toc"
    assert res.counts["toc_pages"] == 2
    assert res.counts["entries"] == 8
    assert set(docs) == {
        "B224-020-81-41-34213", "B224-020-81-41-DS-8210", "6-52-0014", "6-81-0133", "7-75-0097",
        "B224-020-16-50-SP-9902", "B224-020-83-41-LL-0001", "B224-020-16-50-SP-9903"}
    # wrapped doc number + wrapped title merged into one entry
    e1 = docs["B224-020-81-41-34213"]
    assert e1["title"] == "PIPING AND INSTRUMENTATION DIAGRAM FOR CRUDE UNIT (P & ID)"
    assert e1["revision"] == "0"
    # vertically centred page number + wrapped title (typo kept as printed)
    e3 = docs["6-52-0014"]
    assert e3["title"] == "STANDARD SPECIFICATION FOR FALME ARRESTOR" and e3["revision"] == "4"
    assert e3["metadata"]["printed_page"] == 7
    assert docs["B224-020-16-50-SP-9903"]["title_normalized"] == "scope of work for distributn system"
    # TOC position recorded
    assert e1["toc_page_number"] == 2 and docs["B224-020-16-50-SP-9902"]["toc_page_number"] == 3
    assert e1["toc_bbox_normalized"]["y0"] < e1["toc_bbox_normalized"]["y1"]


def test_deleted_flag_kept(pack):
    _, res, _, docs = pack
    d = docs["6-81-0133"]
    assert d["metadata"]["deleted"] is True
    assert d["title"].startswith("(Deleted)")
    assert d["title_normalized"] == "inspection and test plan for valves"
    assert res.counts["deleted"] == 1


def test_links_and_ranges(pack):
    _, _, _, docs = pack
    # printed "5" is a typo; the link annotation (authoritative) says 6
    e2 = docs["B224-020-81-41-DS-8210"]
    assert e2["metadata"]["printed_page"] == 5 and e2["metadata"]["link_target_pack"] == 6
    assert e2["metadata"]["link_disagrees_printed"] is True
    assert (e2["pack_start_page"], e2["pack_end_page"]) == (6, 6)

    def rng(k):
        return docs[k]["pack_start_page"], docs[k]["pack_end_page"]

    assert rng("B224-020-81-41-34213") == (4, 5)
    assert rng("6-52-0014") == (7, 8)
    # siblings sharing a start page share the range
    assert rng("6-81-0133") == rng("7-75-0097") == (9, 9)
    # non-monotonic TOC order: ranges come from sorted starts
    assert rng("B224-020-83-41-LL-0001") == (10, 10)
    assert rng("B224-020-16-50-SP-9902") == (11, 12)
    # last entry ends at the pack total (stamp)
    assert rng("B224-020-16-50-SP-9903") == (13, 14)
    for d in docs.values():  # full pack: file pages == pack pages
        assert d["in_file"] and (d["start_page"], d["end_page"]) == (d["pack_start_page"], d["pack_end_page"])


def test_doc_kind_and_sections_from_rules(pack):
    _, _, _, docs = pack
    kinds = {k: (d["doc_kind"], d["section_key"]) for k, d in docs.items()}
    assert kinds["B224-020-81-41-34213"] == ("pid", "drawings")
    assert kinds["B224-020-81-41-DS-8210"] == ("datasheet", "datasheets")
    assert kinds["6-52-0014"] == ("specification", "standard_specifications")
    assert kinds["6-81-0133"] == ("itp", "inspection_test_plans")
    assert kinds["7-75-0097"] == ("standard_drawing", "standard_drawings")
    assert kinds["B224-020-16-50-SP-9902"] == ("job_spec", "job_specifications")
    assert kinds["B224-020-83-41-LL-0001"] == ("list", "lists")
    assert kinds["B224-020-16-50-SP-9903"] == ("scope_of_work", "job_specifications")
    assert docs["B224-020-81-41-34213"]["discipline"] == "process"


def test_tree_shape_and_front_matter(pack):
    vid, _, _, _ = pack
    tree = get_tree(vid)
    assert len(tree) == 1 and tree[0]["node_type"] == "pack"
    root = tree[0]
    assert (root["start_page"], root["end_page"], root["pack_end_page"]) == (1, 14, 14)
    secs = root["children"]
    assert all(s["node_type"] == "section" for s in secs)
    assert secs[0]["section_key"] == "front_matter"
    fm = {c["doc_kind"]: c for c in secs[0]["children"]}
    assert (fm["cover"]["start_page"], fm["cover"]["end_page"]) == (1, 1)
    assert (fm["toc"]["start_page"], fm["toc"]["end_page"]) == (2, 3)
    js = next(s for s in secs if s["section_key"] == "job_specifications")
    assert [c["doc_number_normalized"] for c in js["children"]] == ["B224-020-16-50-SP-9902",
                                                                    "B224-020-16-50-SP-9903"]
    assert js["stats"]["n_documents"] == 2
    assert root["stats"]["assigned_pages"] == 14


def test_verification(pack):
    _, _, _, docs = pack
    for k in ("B224-020-81-41-34213", "B224-020-81-41-DS-8210", "6-52-0014", "7-75-0097",
              "B224-020-83-41-LL-0001", "B224-020-16-50-SP-9903"):
        assert docs[k]["verification_status"] == "accepted", (k, docs[k]["verification"])
        assert docs[k]["verification"]["doc_number_found"] is True
    # title typo still verifies (doc number found; title fuzzy)
    assert docs["6-52-0014"]["verification"]["title_score"] >= 70
    # off-by-one start page: not silently changed, suggestion recorded
    js = docs["B224-020-16-50-SP-9902"]
    assert js["verification_status"] == "needs_review"
    assert js["pack_start_page"] == 11
    assert js["verification"]["suggested_start_page"] == 12
    assert js["verification"]["suggested_pack_start_page"] == 12
    assert js["verification"]["checked_page"] == 11
    # deleted entry pointing at another document's page -> mismatch
    d = docs["6-81-0133"]
    assert d["verification_status"] == "needs_review" and d["verification"]["doc_number_found"] is False
    assert docs["B224-020-81-41-DS-8210"]["verification"]["link_agrees"] is False
    assert docs["B224-020-81-41-34213"]["verification"]["link_agrees"] is True


def test_page_assignment_and_stats(pack):
    vid, _, res2, docs = pack
    assert res2.counts["pages_assigned"] == 14
    with session_scope() as s:
        pages = {p.page_number: p for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
        nodes = {n.id: n for n in s.scalars(select(TocNode).where(TocNode.document_version_id == vid))}
    by_page = {n: nodes[p.toc_node_id] for n, p in pages.items()}
    assert by_page[1].doc_kind == "cover"
    assert by_page[2].doc_kind == by_page[3].doc_kind == "toc"
    assert by_page[5].doc_number_normalized == "B224-020-81-41-34213"
    # shared start page: the verified, non-deleted sibling wins
    assert by_page[9].doc_number_normalized == "7-75-0097"
    assert by_page[11].doc_number_normalized == "B224-020-16-50-SP-9902"
    assert by_page[14].doc_number_normalized == "B224-020-16-50-SP-9903"
    st = docs["6-52-0014"]["stats"]
    assert st["page_count"] == 2 and st["assigned_pages"] == 2
    assert docs["6-81-0133"]["stats"]["assigned_pages"] == 0
    assert node_for_page(vid, 9)["doc_number_normalized"] == "7-75-0097"


def test_run_record_and_artifacts(pack):
    vid, _, _, _ = pack
    with session_scope() as s:
        run = s.scalar(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                   ExtractionRun.stage == "toc"))
        assert run.status == "done" and run.provider == "rules"
        assert "toc_columns" in run.configuration_snapshot["rulesets"]
        payload = get_storage().get_json(run.validated_output_uri)
    assert payload["source"] == "printed_toc" and len(payload["entries"]) == 8
    assert payload["toc_runs"] == [[2, 3]]


def test_find_by_doc_number(pack):
    vid, _, _, _ = pack
    hit = find_nodes_by_doc_number(vid, "B224-020-81-41- 34213")
    assert hit[0]["doc_number_normalized"] == "B224-020-81-41-34213" and hit[0]["match_type"] == "exact"
    fuzzy = find_nodes_by_doc_number(vid, "B224-O20-81-41-DS-8210")  # OCR O/0
    assert fuzzy[0]["doc_number_normalized"] == "B224-020-81-41-DS-8210"
    assert find_nodes_by_doc_number(vid, "6-52")[0]["doc_number_normalized"] == "6-52-0014"


def test_toc_entry_objects_map_to_sections(pack):
    """Every printed TOC row becomes a toc_entry object (exact wording, page + box) with MAPS_TO_SECTION to its
    node; re-running the toc stage reproduces the same ids."""
    vid, res, _, docs = pack
    assert res.counts["toc_entry_objects"] == 8

    def snapshot():
        with session_scope() as s:
            objs = list(s.scalars(select(InformationObject).where(InformationObject.document_version_id == vid,
                                                                  InformationObject.object_type == "toc_entry")))
            edges = {(e.src_id, e.tgt_id) for e in s.scalars(select(GraphEdge).where(
                GraphEdge.document_version_id == vid, GraphEdge.rel_type == "MAPS_TO_SECTION",
                GraphEdge.stage == "toc"))}
            pages = {p.id: p.page_number for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
            return objs, edges, pages

    objs, edges, pages = snapshot()
    assert len(objs) == 8 and len(edges) == 8
    assert {pages[o.page_id] for o in objs} == {2, 3}
    node = docs["B224-020-81-41-34213"]
    o = next(o for o in objs if o.structured_content["doc_number"] == node["doc_number"])
    assert node["title"] in o.content_text and o.bbox_normalized
    assert (o.id, uuid.UUID(node["id"])) in edges
    run_stage("toc", vid, docling=False)
    objs2, edges2, _ = snapshot()
    assert {x.id for x in objs2} == {x.id for x in objs} and edges2 == edges
