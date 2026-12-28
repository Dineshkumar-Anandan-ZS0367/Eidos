"""toc_enrich + index + validate stages on the synthetic knowledge set."""

from __future__ import annotations

from iq_helpers import PREFIX, build_kb, delete_kb
from sqlalchemy import func, select


def _node(s, nid):
    from eidos.db.models import TocNode

    return s.get(TocNode, nid)


def test_stages_registered():
    import eidos.index.stages  # noqa: F401
    from eidos.pipeline.stages import _REGISTRY

    got = {n: (_REGISTRY[n].order, _REGISTRY[n].label) for n in ("toc_enrich", "index", "validate")}
    assert got == {"toc_enrich": (80, "Preparing search index"), "index": (90, "Preparing search index"),
                   "validate": (95, "Quality checks")}


def test_toc_enrich_key_terms_stats_summary(kb):
    from eidos.db.session import session_scope

    assert kb["enrich_result"].ok and kb["enrich_result"].counts["enriched"] == 8
    with session_scope() as s:
        tanks = _node(s, kb["nodes"]["tanks"])
        terms = [t.lower() for t in tanks.key_terms]
        assert "cathodic" in terms and "protection" in terms          # content-only topic is now routable
        assert any("cathodic protection" in t for t in terms)          # heading captured
        assert tanks.stats["pages"] == 3 and tanks.stats["objects"] == 5
        assert tanks.stats["objects_by_type"]["requirement"] == 2
        assert "B224-020-16-50-SP-9902" in tanks.summary
        fa = _node(s, kb["nodes"]["fa_ds"])
        assert "FA-101" in fa.key_terms                                  # datasheet item no.
        pid = _node(s, kb["nodes"]["pid"])
        assert {"81-XV-1001", "81-XV-1002", "81-PT-2001"} <= set(pid.key_terms)  # entity identifiers
        assert pid.stats["entities"] == 3
        sec = _node(s, kb["nodes"]["section:spec"])
        assert sec.stats["rollup"] and sec.stats["children"] == 3 and sec.stats["pages"] == 8
        assert "cathodic" in [t.lower() for t in sec.key_terms]
        before = (list(tanks.key_terms), dict(tanks.stats, enriched_at=None), tanks.summary)

    from eidos.index.enrich import enrich_version

    enrich_version(kb["version_id"])  # idempotent
    with session_scope() as s:
        tanks = _node(s, kb["nodes"]["tanks"])
        assert (list(tanks.key_terms), dict(tanks.stats, enriched_at=None), tanks.summary) == before


def test_index_points_payload_and_refs(kb, opts):
    from eidos.db.models import VectorIndexReference
    from eidos.db.session import session_scope
    from eidos.index.qdrant_store import count, get_client, make_filter, match

    r = kb["index_result"]
    assert r.ok and r.counts["embedded"] == r.counts["representations"] > 0
    by_rep = r.counts["embedded_by_representation"]
    assert by_rep["table_row"] == 3          # 2 body rows of drawing list + 1 revision row; header row skipped
    assert by_rep["toc_entry"] == 12         # pack + 3 sections + 8 documents
    assert by_rep["entity"] == 3 and by_rep["datasheet"] == 2 and by_rep["title_block"] == 2
    c = get_client()
    flt = make_filter([match("document_version_id", kb["version_id"])])
    assert count(c, f"{PREFIX}text", flt) == r.counts["text_points"]
    assert count(c, f"{PREFIX}toc", flt) == 12
    pts, _ = c.scroll(f"{PREFIX}text", scroll_filter=make_filter(
        [match("information_object_id", kb["objects"]["fa_ds"])]), limit=5, with_payload=True)
    pl = pts[0].payload
    assert pl["toc_node_id"] == str(kb["nodes"]["fa_ds"]) and str(kb["nodes"]["section:process"]) in pl["toc_node_ids"]
    assert pl["page_number"] == 4 and pl["pack_page_number"] == 104 and pl["doc_kind"] == "datasheet"
    assert pl["content_text"].startswith("[B224-020-81-41-DS-8210] DATA SHEET FOR FALME ARRESTOR")
    assert "structured_content" not in pl
    info = c.get_collection(f"{PREFIX}text")
    assert {"toc_node_id", "document_version_id", "page_number", "object_type", "source_type"} <= set(info.payload_schema)
    point_ids = [p.id for p in c.scroll(f"{PREFIX}text", scroll_filter=flt, limit=1000)[0]]
    with session_scope() as s:
        n_refs = s.scalar(select(func.count()).select_from(VectorIndexReference).where(
            VectorIndexReference.qdrant_collection == f"{PREFIX}text",
            VectorIndexReference.qdrant_point_id.in_(point_ids)))
        assert n_refs == r.counts["text_points"]


def test_reindex_idempotent_and_stale_purge(db, opts):
    """Separate knowledge set so mutations don't affect the query tests."""
    from eidos.db.models import InformationObject
    from eidos.db.session import session_scope
    from eidos.index.enrich import enrich_version
    from eidos.index.indexer import run_index
    from eidos.index.qdrant_store import count, get_client, make_filter, match

    ids = build_kb("reindex")
    try:
        enrich_version(ids["version_id"])
        r1 = run_index(ids["version_id"], overrides=opts["index"])
        c = get_client()
        flt = make_filter([match("document_version_id", ids["version_id"])])
        n1 = count(c, f"{PREFIX}text", flt)
        r2 = run_index(ids["version_id"], overrides=opts["index"])
        assert r2.counts.get("embedded", 0) == 0
        assert r2.counts["skipped_unchanged"] == r1.counts["representations"]
        assert count(c, f"{PREFIX}text", flt) == n1                     # no duplicate points
        r3 = run_index(ids["version_id"], overrides=opts["index"], force=True)
        assert r3.counts["embedded"] == r1.counts["representations"] and count(c, f"{PREFIX}text", flt) == n1
        with session_scope() as s:  # change one object, delete another
            s.get(InformationObject, ids["objects"]["paint_p"]).content_text = "Painting covers zinc silicate primer."
            s.delete(s.get(InformationObject, ids["objects"]["ps_note"]))
        r4 = run_index(ids["version_id"], overrides=opts["index"])
        assert r4.counts["embedded"] == 1 and r4.counts["deleted_stale"] == 1
        assert count(c, f"{PREFIX}text", flt) == n1 - 1
    finally:
        delete_kb(ids)


def test_toc_enrich_llm_summary_mocked(db, monkeypatch):
    from eidos.db.session import session_scope
    from eidos.index.enrich import enrich_version
    from eidos.providers.openai_compat import ChatResult, OpenAICompatClient

    calls = []

    def fake_chat(self, messages, **kw):
        calls.append(messages)
        return ChatResult('{"summary": "LLM summary."}', {"summary": "LLM summary."}, {}, "fake", 0.0, 1)

    monkeypatch.setattr(OpenAICompatClient, "chat", fake_chat)
    ids = build_kb("llm_summary")
    try:
        r = enrich_version(ids["version_id"], overrides={"use_llm": True})
        assert r.counts["llm_summaries"] == 8 and len(calls) == 8
        assert "Document number:" in calls[0][1]["content"]
        with session_scope() as s:
            n = _node(s, ids["nodes"]["tanks"])
            assert n.summary == "LLM summary." and n.metadata_["toc_enrich"]["summary_source"] == "llm"
            assert "B224-020-16-50-SP-9902" in n.stats["summary_rules"]
    finally:
        delete_kb(ids)


def test_validate_report(kb, opts):
    from eidos.index.validate import run_validate
    from eidos.storage import get_storage

    r = run_validate(kb["version_id"], index_overrides=opts["index"])
    c = r.counts
    assert r.ok
    assert c["pages"] == 20 and c["pages_assigned"] == 19 and c["pages_with_image"] == 19 and c["pages_with_words"] == 20
    assert c["toc_nodes"] == 12 and c["toc_needs_review"] == 1 and c["toc_verified"] == 7
    assert c["objects_without_evidence"] == 1 and c["invalid_bboxes"] == 1
    assert c["tables"] == 2 and c["tables_inconsistent"] == 1
    assert c["relationships_without_evidence"] == 1
    v = c["vectors"][f"{PREFIX}text"]
    assert v["qdrant_points"] == v["postgres_refs"] and v["points_without_ref"] == 0 and v["refs_without_point"] == 0
    report = get_storage().get_json(c["report_uri"])
    assert report["tables"]["examples"][0]["problems"]
    assert report["pages"]["unassigned_examples"] == [20]
    assert any("invalid bounding box" in i["message"] for i in report["issues"])
    assert "pages in TOC documents" in r.message


def test_stage_wrappers_via_context(kb, opts):
    """Stages run through the pipeline contract (StageContext + options) and record version stage_status."""
    from eidos.db.models import DocumentVersion
    from eidos.db.session import session_scope
    from eidos.index import stages
    from eidos.pipeline.stages import StageContext, mark_version_stage

    for name, fn in (("toc_enrich", stages.toc_enrich), ("index", stages.index), ("validate", stages.validate)):
        ctx = StageContext(kb["version_id"], name, options={"index": opts["index"]})
        res = fn(ctx)
        assert res.ok, res.message
        mark_version_stage(kb["version_id"], name, res)
    with session_scope() as s:
        st = s.get(DocumentVersion, kb["version_id"]).stage_status
        assert st["index"]["counts"]["embedded"] == 0          # nothing changed since the fixture indexed
        assert st["validate"]["counts"]["report_uri"].startswith("file://")
        assert "pages in TOC documents" in st["validate"]["message"]
