"""visual_index stage on synthetic multi-sheet PDFs (drawing_extract views first): units, payload, ledger,
coverage, idempotent re-run, failed unit + retry, view geometry change, pause / resume, background status, skips,
vector cache; then search_visual over the stage's output."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select, text

from eidos.db.models import DocumentVersion, InformationObject, PageCoverage, Region, VectorIndexReference
from eidos.db.session import session_scope
from eidos.extract.drawing_stage import STAGE as DRAWING_STAGE
from eidos.extract.drawing_stage import run as run_drawing
from eidos.index.qdrant_store import count, get_client, make_filter, match, scroll_ids
from eidos.pipeline.runner import run_pipeline
from eidos.pipeline.stages import RunInterrupt, StageContext
from eidos.rag import visual_store as vs
from eidos.rag.visual_stage import STAGE
from eidos.rag.visual_stage import run as run_visual

TOCS = {"ga": {"doc_number": "AR-B-101-0001", "title": "ARCHITECTURAL GA DRAWINGS", "doc_kind": "drawing",
               "discipline": "civil", "start_page": 1, "end_page": 2},
        "notes": {"doc_number": "GN-001", "title": "GENERAL NOTES", "doc_kind": "specification",
                  "start_page": 3, "end_page": 3}}
MODEL = "Col-Qwen3.5-4.5B"  # the provider row names the model (the fake only replaces the client)
PAGES = [
    {"kind": "multiview", "toc": "ga", "marks": [("pump", 480, 380), ("valve", 1600, 450)], "drawing_type": "ga"},
    {"kind": "multiview", "toc": "ga", "marks": [("transformer", 900, 400)], "render": False},
    {"kind": "text", "toc": "notes", "marks": [("cable", 300, 300)]},
]


def _opts(col, **kw):
    return {"visual": {"collection": col, "page_max_side": 768, "view_max_side": 640, "view_dpi": 72,
                       "prefer_grpc": True, **kw}}


def _ctx(vid, col, force=False, pages=None, **kw):
    return StageContext(vid, STAGE, page_numbers=pages, force=force, workers=2, options=_opts(col, **kw))


def _rows(vid):
    with session_scope() as s:
        return list(s.scalars(select(VectorIndexReference).where(
            VectorIndexReference.document_version_id == vid, VectorIndexReference.vector_type == "visual")))


def _points(col, vid):
    return scroll_ids(get_client(), col, make_filter([match("document_version_id", vid)]))


@pytest.fixture()
def drawn(make_version):
    ids = make_version(PAGES, TOCS)
    res = run_drawing(StageContext(ids["version_id"], DRAWING_STAGE, workers=2))
    assert res.ok and not res.failed_pages, res
    with session_scope() as s:
        views = s.execute(select(Region.id, Region.page_id, Region.region_subtype, Region.label).where(
            Region.document_version_id == ids["version_id"], Region.region_type == "view")).all()
    ids["views"] = views
    return ids


def test_index_units_payload_ledger_coverage_and_rerun(drawn, fake, colqwen_role, collection):
    vid, (p1, p2, p3) = drawn["version_id"], drawn["page_ids"]
    assert any(v.page_id == p1 for v in drawn["views"])
    res = run_pipeline(vid, [STAGE], options=_opts(collection))
    r = res[STAGE]
    assert r.ok and not r.failed_pages, r
    c = r.counts
    assert c["page_image"] == 3 and c["view_crop"] >= 4 and c["failed_units"] == 0
    assert c["embedded"] == c["units"] == c["upserted"] == 3 + c["view_crop"]
    assert c["views_skipped"] >= 1  # schedule / legend / key plan / tiny views are not units
    with session_scope() as s:
        v = s.get(DocumentVersion, vid)
        assert v.status == "ready"  # background stage: status untouched
        assert v.stage_status[STAGE]["ok"] is True
    rows = _rows(vid)
    pts = _points(collection, vid)
    assert len(rows) == len(pts) == c["units"]
    assert {str(r.qdrant_point_id) for r in rows} == pts
    for row in rows:
        assert row.indexing_status == "indexed" and row.attempts == 1 and row.last_error is None
        assert row.model_name == MODEL and row.vector_dim == 320 and row.vector_count >= 12
        assert row.config_hash and row.content_hash and row.source_asset_uri
        assert row.representation == row.unit_kind and row.qdrant_collection == collection
        if row.unit_kind == "view_crop":
            assert row.region_id is not None and row.source_asset_uri.startswith(f"/api/pages/{row.page_id}/crop?")
        else:
            assert row.region_id is None
    page_rows = {r.page_id: r for r in rows if r.unit_kind == "page_image"}
    assert page_rows[p1].source_asset_uri.endswith("render.png")
    assert "#page=2" in page_rows[p2].source_asset_uri  # no render: drawn from the source PDF
    # payload = graph metadata of the leaf
    got = get_client().retrieve(collection, ids=[str(r.qdrant_point_id) for r in rows], with_payload=True)
    by_kind = {}
    for p in got:
        by_kind.setdefault(p.payload["unit_kind"], []).append(p.payload)
    pg = next(p for p in by_kind["page_image"] if p["page_id"] == str(p1))
    assert pg["page_number"] == 1 and pg["pack_page_number"] == 1 and pg["printed_label"] == "Sheet 1"
    assert pg["toc_node_id"] == str(drawn["toc_ids"]["ga"]) and pg["toc_node_ids"] == [str(drawn["toc_ids"]["ga"])]
    assert pg["section_path"] == ["ARCHITECTURAL GA DRAWINGS"] and pg["doc_number"] == "AR-B-101-0001"
    assert pg["doc_kind"] == "drawing" and pg["discipline"] == "civil" and pg["drawing_type"] == "ga"
    assert pg["bbox_normalized"] == {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
    assert pg["coordinate_system"] == "norm_tl" and pg["object_ids"] == [] and pg["n_vectors"] >= 12
    assert pg["model_name"] == MODEL and pg["payload_version"] == 1 and pg["config_hash"]
    view = by_kind["view_crop"][0]
    assert view["region_id"] and view["view_label"] is not None and view["region_subtype"]
    assert view["region_subtype"] not in ("legend", "notes", "title_block")
    with session_scope() as s:
        dv = s.scalar(select(InformationObject.id).where(InformationObject.region_id == uuid.UUID(view["region_id"]),
                                                         InformationObject.object_type == "drawing_view"))
    assert view["object_ids"] and view["object_ids"][0] == str(dv) and len(view["object_ids"]) <= 20
    # the planted marks: the 'pump' view crop saw only 'pump'
    assert any(kws == ["pump"] for kws in fake.seen) and any(set(kws) == {"pump", "valve"} for kws in fake.seen)
    # coverage
    with session_scope() as s:
        cov = {r.page_id: r for r in s.scalars(select(PageCoverage).where(
            PageCoverage.document_version_id == vid, PageCoverage.stage == STAGE))}
    assert set(cov) == {p1, p2, p3} and all(x.state == "complete" for x in cov.values())
    assert cov[p1].detected_counts["page_image"] == 1 and cov[p1].detected_counts["view_crop"] >= 2
    assert cov[p1].metrics["vectors"] > 0 and cov[p3].detected_counts == {"page_image": 1, "view_crop": 0}
    # re-run: nothing re-embedded, nothing upserted
    n_img = fake.calls["image"]
    r2 = run_visual(_ctx(vid, collection))
    assert r2.ok and r2.counts["upserted"] == 0 and r2.counts["pages_skipped_done"] == 3
    assert fake.calls["image"] == n_img and len(_rows(vid)) == len(rows)
    # search over the stage output
    assert vs.visual_available([str(vid)], options={"collection": collection})
    hits = vs.search_visual("transformer", version_ids=[str(vid)], options={"collection": collection}, top_k=3)
    assert hits[0]["page_id"] == str(p2)
    hits = vs.search_visual("pump", version_ids=[str(vid)], options={"collection": collection}, top_k=3)
    assert hits[0]["page_id"] == hits[1]["page_id"] == str(p1)  # the page image and the view holding the pump
    assert {hits[0]["unit_kind"], hits[1]["unit_kind"]} == {"page_image", "view_crop"}
    assert vs.search_visual("cable", version_ids=[str(vid)], options={"collection": collection})[0]["page_id"] \
        == str(p3)


def test_failed_unit_then_retry_without_duplicates(drawn, fake, colqwen_role, collection):
    vid, p3 = drawn["version_id"], drawn["page_ids"][2]
    state = {"fail": True}

    def hook(kws, n):
        if state["fail"] and "cable" in kws:
            from eidos.providers.openai_compat import ProviderError

            raise ProviderError("HTTP 503: overloaded", retryable=True)

    fake.hook = hook
    r = run_visual(_ctx(vid, collection))
    assert r.ok and r.failed_pages == [3] and r.counts["failed_units"] == 1
    rows = _rows(vid)
    bad = [x for x in rows if x.indexing_status == "failed"]
    assert len(bad) == 1 and bad[0].page_id == p3 and "503" in bad[0].last_error and bad[0].attempts == 1
    assert str(bad[0].qdrant_point_id) not in _points(collection, vid)
    with session_scope() as s:
        cov = s.scalar(select(PageCoverage).where(PageCoverage.page_id == p3, PageCoverage.stage == STAGE))
        assert cov.state == "failed" and cov.gaps[0]["kind"] == "visual_unit_failed"
    n_img = fake.calls["image"]
    state["fail"] = False
    r = run_visual(_ctx(vid, collection))
    assert r.ok and not r.failed_pages and r.counts["pages"] == 1 and r.counts["pages_skipped_done"] == 2
    assert fake.calls["image"] == n_img + 1 and r.counts["upserted"] == 1
    rows2 = _rows(vid)
    assert len(rows2) == len(rows) and all(x.indexing_status == "indexed" for x in rows2)
    fixed = next(x for x in rows2 if x.qdrant_point_id == bad[0].qdrant_point_id)
    assert fixed.attempts == 2 and fixed.last_error is None
    assert len(_points(collection, vid)) == len(rows2)


def test_view_geometry_change_purges_stale_point(drawn, fake, colqwen_role, collection):
    vid, p1 = drawn["version_id"], drawn["page_ids"][0]
    assert run_visual(_ctx(vid, collection)).ok
    before = {str(x.qdrant_point_id): x for x in _rows(vid)}
    old = next(x for x in before.values() if x.unit_kind == "view_crop" and x.page_id == p1)
    with session_scope() as s:  # re-extraction with another geometry -> another (deterministic) region id
        reg = s.get(Region, old.region_id)
        bn = dict(reg.bbox_normalized)
        new = Region(id=uuid.uuid4(), page_id=reg.page_id, document_version_id=reg.document_version_id,
                     region_type="view", region_subtype=reg.region_subtype, label=reg.label,
                     bbox_normalized={**bn, "x1": bn["x1"] - 0.01}, detector=reg.detector,
                     metadata_=dict(reg.metadata_ or {}))
        s.add(new)
        s.execute(text("UPDATE information_objects SET region_id = :n WHERE region_id = :o"),
                  {"n": new.id, "o": reg.id})
        s.delete(reg)
    n_img = fake.calls["image"]
    r = run_visual(_ctx(vid, collection))
    assert r.ok and r.counts["pages"] == 1 and r.counts["embedded"] == 1 and r.counts["stale_deleted"] == 1
    assert fake.calls["image"] == n_img + 1  # only the new view; the page image and other views unchanged
    after = {str(x.qdrant_point_id): x for x in _rows(vid)}
    assert str(old.qdrant_point_id) not in after and str(old.qdrant_point_id) not in _points(collection, vid)
    assert len(after) == len(before) and set(after) == _points(collection, vid)
    assert any(x.region_id == new.id for x in after.values())


def test_pause_and_resume(drawn, fake, colqwen_role, collection):
    vid = drawn["version_id"]
    colqwen_role(max_concurrency=1)  # one page worker: deterministic order
    state = {"armed": True}

    def hook(kws, n):
        if state["armed"] and "transformer" in kws:  # first image of page 2
            state["armed"] = False
            raise RunInterrupt("pause")

    fake.hook = hook
    with pytest.raises(RunInterrupt):
        run_visual(_ctx(vid, collection))
    rows = _rows(vid)
    assert rows and {x.page_id for x in rows} == {drawn["page_ids"][0]}  # page 1 finished, page 2 not recorded
    n_img = fake.calls["image"]
    r = run_visual(_ctx(vid, collection))
    assert r.ok and r.counts["pages_skipped_done"] == 1 and r.counts["pages"] == 2 and not r.failed_pages
    rows = _rows(vid)
    assert {x.page_id for x in rows} == set(drawn["page_ids"]) and all(x.indexing_status == "indexed" for x in rows)
    assert fake.calls["image"] == n_img + r.counts["embedded"]
    assert len(_points(collection, vid)) == len(rows)
    with session_scope() as s:
        jobs = s.execute(text("SELECT status, error_details->>'error' FROM processing_jobs "
                              "WHERE document_version_id = :v AND stage = :st"), {"v": vid, "st": STAGE}).all()
    assert ("failed", "interrupted") in [tuple(j) for j in jobs]


def test_skips_cleanly_when_disabled_or_role_inactive(drawn, fake, collection):
    vid = drawn["version_id"]
    with session_scope() as s:
        before = s.get(DocumentVersion, vid).status
    r = run_visual(_ctx(vid, collection))  # role inactive (seed)
    assert r.ok and r.counts == {"skipped": 1} and "inactive" in r.message
    r = run_visual(_ctx(vid, collection, enabled=False))
    assert r.ok and r.counts == {"skipped": 1} and "disabled" in r.message
    res = run_pipeline(vid, [STAGE], options=_opts(collection))
    assert res[STAGE].ok
    with session_scope() as s:
        assert s.get(DocumentVersion, vid).status == before
        assert s.scalar(select(func.count()).select_from(VectorIndexReference).where(
            VectorIndexReference.document_version_id == vid)) == 0
    assert fake.calls["image"] == 0


def test_page_subset_vector_cache_and_force(drawn, fake, colqwen_role, collection):
    vid = drawn["version_id"]
    r = run_visual(_ctx(vid, collection, pages=[3], cache_vectors=True))
    assert r.ok and r.counts["units"] == 1 and len(_rows(vid)) == 1
    from eidos.storage import get_storage, keys

    row = _rows(vid)[0]
    key = keys(vid)["visual_vectors"].format(content_hash=row.content_hash)
    assert get_storage().exists(key)
    n_img = fake.calls["image"]
    r = run_visual(_ctx(vid, collection, force=True, pages=[3], cache_vectors=True))
    assert r.ok and r.counts["embedded"] == 1 and fake.calls["image"] == n_img  # served from the .npy cache
    assert _rows(vid)[0].attempts == 2
    # a different config (page size) makes the unit stale -> re-embedded on the next run
    r = run_visual(_ctx(vid, collection, pages=[3], page_max_side=512))
    assert r.counts["embedded"] == 1 and fake.calls["image"] == n_img + 1
    assert count(get_client(), collection, make_filter([match("document_version_id", vid)])) == 1


def test_version_isolation_in_search(make_version, fake, colqwen_role, collection):
    a = make_version([{"kind": "text", "marks": [("pile", 100, 100)]}, {"kind": "text", "marks": []}])
    b = make_version([{"kind": "text", "marks": [("pile", 100, 100)]}])
    for ids in (a, b):
        assert run_visual(_ctx(ids["version_id"], collection, units=["page_image"])).ok
    hits = vs.search_visual("pile", version_ids=[str(a["version_id"])], options={"collection": collection})
    assert hits[0]["page_id"] == str(a["page_ids"][0])
    assert {h["document_version_id"] for h in hits} == {str(a["version_id"])}
    hits = vs.search_visual("pile", version_ids=[str(b["version_id"])], options={"collection": collection})
    assert [h["page_id"] for h in hits] == [str(b["page_ids"][0])]


def test_status_reconcile_and_stale_reindex(make_version, fake, colqwen_role, collection, monkeypatch):
    from qdrant_client import models as qm

    from eidos.rag import visual_commands as vc

    ids = make_version([{"kind": "text", "marks": [("pile", 100, 100)]}, {"kind": "text", "marks": []}])
    vid = ids["version_id"]
    assert run_visual(_ctx(vid, collection, units=["page_image"])).ok
    real = vs.visual_settings
    same = _opts(collection, units=["page_image"])["visual"]  # the CLI sees the config the stage ran with
    monkeypatch.setattr(vs, "visual_settings", lambda s, version_id=None, overrides=None: real(
        s, version_id=version_id, overrides={**same, **(overrides or {})}))
    st = vc.visual_status(vid)
    assert st["qdrant_points"] == 2 and st["collection"] == collection
    assert sum(x["units"] for x in st["ledger"] if x["status"] == "indexed") == 2
    rows = _rows(vid)
    c = get_client()
    c.delete(collection, points_selector=qm.PointIdsList(points=[str(rows[0].qdrant_point_id)]), wait=True)
    orphan = str(uuid.uuid4())
    c.upsert(collection, points=[qm.PointStruct(id=orphan, vector={vs.POOLED: [0.1] * 320, vs.MULTI: [[0.1] * 320]},
                                                payload={"document_version_id": str(vid)})], wait=True)
    dry = vc.visual_reconcile(vid, dry_run=True)
    assert dry["orphan_points"] == 1 and dry["missing_points"] == 1
    out = vc.visual_reconcile(vid)
    assert out["orphan_points_deleted"] == 1 and out["missing_points_marked_stale"] == 1
    assert out["outdated_marked_stale"] == 0
    assert orphan not in _points(collection, vid)
    assert [x.indexing_status for x in _rows(vid) if x.qdrant_point_id == rows[0].qdrant_point_id] == ["stale"]
    r = run_visual(_ctx(vid, collection, units=["page_image"]))  # = visual-reindex --stale-only
    assert r.counts["embedded"] == 1 and r.counts["pages_skipped_done"] == 1
    assert len(_points(collection, vid)) == 2 and all(x.indexing_status == "indexed" for x in _rows(vid))


def test_units_in_a_renamed_collection_become_stale(make_version):
    """Rows recorded in another (old) visual collection are stale after a run, never counted as indexed."""
    import uuid as _uuid

    from sqlalchemy import select

    from eidos.db.models import VectorIndexReference
    from eidos.db.session import session_scope
    from eidos.rag.visual_stage import _mark_other_collections_stale

    ids = make_version([{"kind": "text"}])
    vid = ids["version_id"]
    with session_scope() as s:
        s.add(VectorIndexReference(qdrant_collection="old_visual", qdrant_point_id=_uuid.uuid4(), vector_type="visual",
                                   representation="page_image", unit_kind="page_image", model_name="m",
                                   document_version_id=vid, page_id=ids["page_ids"][0], indexing_status="indexed"))
    assert _mark_other_collections_stale(vid, "new_visual") == 1
    with session_scope() as s:
        row = s.scalar(select(VectorIndexReference).where(VectorIndexReference.document_version_id == vid))
        assert row.indexing_status == "stale" and "new_visual" in row.last_error
        s.delete(row)
