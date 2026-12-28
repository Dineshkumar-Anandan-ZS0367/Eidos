"""Phase 0 / 2 gates: coverage report matches hand counts; the provenance audit traces object -> page -> region ->
evidence -> edge -> vector -> Qdrant point with zero broken links on a synthetic version, and detects / explains
broken links and orphan points. validate covers the visual ledger. Router + CLI plug-in smoke tests."""

from __future__ import annotations

import uuid

import pytest
from qdrant_client import models
from sqlalchemy import text

from eidos.db.session import session_scope

PREFIX = "test_rag_a_"
VISUAL_COL = f"{PREFIX}visual"


@pytest.fixture(scope="module")
def visual(gq):
    """Visual ledger rows (+ Qdrant points for indexed / stale units) and visual_index page_coverage rows."""
    from eidos.db.models import VectorIndexReference
    from eidos.graph import upsert_coverage
    from eidos.index.qdrant_store import get_client

    client = get_client()
    if client.collection_exists(VISUAL_COL):
        client.delete_collection(VISUAL_COL)
    client.create_collection(VISUAL_COL, vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE))
    vid, P, R = gq["version_id"], gq["pages"], gq["regions"]
    units = [  # unit, page, region, status, config_hash, last_error
        ("page_image", 1, None, "indexed", "h1", None),
        ("page_image", 2, None, "indexed", "h1", None),
        ("page_image", 3, None, "failed", None, "ColQwen timeout after 3 attempts"),
        ("page_image", 4, None, "skipped", None, "blank page"),
        ("page_image", 5, None, "indexed", "h0", None),
        ("view_crop", 1, "plan", "indexed", "h1", None),
        ("view_crop", 1, "section_aa", "stale", "h0", None),
    ]
    rows, points = [], []
    with session_scope() as s:
        for unit, pno, reg, st, h, err in units:
            pid = str(uuid.uuid4())
            rid = R[reg] if reg else None
            s.add(VectorIndexReference(
                qdrant_collection=VISUAL_COL, qdrant_point_id=uuid.UUID(pid), vector_type="visual",
                representation=unit, model_name="fake-colqwen", indexing_status=st, document_version_id=vid,
                page_id=P[pno], region_id=rid, unit_kind=unit, attempts=3 if st == "failed" else 1, last_error=err,
                config_hash=h, vector_count=400 if st in ("indexed", "stale") else None, vector_dim=320))
            if st in ("indexed", "stale"):
                points.append(models.PointStruct(id=pid, vector=[0.1, 0.2, 0.3, 0.4], payload={
                    "document_version_id": str(vid), "page_id": str(P[pno]), "region_id": str(rid) if rid else None,
                    "unit_kind": unit, "model": "fake-colqwen"}))
            rows.append(pid)
        for pno, state in ((1, "complete"), (2, "complete"), (3, "failed"), (4, "skipped"), (5, "complete")):
            upsert_coverage(s, version_id=vid, page_id=P[pno], stage="visual_index", state=state,
                            metrics={"units": 1}, gaps=[{"kind": "visual", "detail": state}] if state != "complete" else [])
    client.upsert(VISUAL_COL, points=points)
    yield rows
    with session_scope() as s:
        s.execute(text("DELETE FROM vector_index_references WHERE qdrant_collection = :c"), {"c": VISUAL_COL})
        s.execute(text("DELETE FROM page_coverage WHERE stage = 'visual_index' AND document_version_id = :v"), {"v": vid})


def test_coverage_matches_hand_counts(gq, visual):
    from eidos.rag.coverage import get_coverage

    c = get_coverage(gq["version_id"], current_config_hash="h1")
    v = c["visual"]
    assert c["pages_total"] == 5
    assert v["by_unit_kind"]["page_image"] | {} == {"indexed": 3, "failed": 1, "skipped": 1, "not_applicable": 0,
                                                    "stale": 0, "total": 5, "vectors": 1200}
    assert v["by_unit_kind"]["view_crop"]["indexed"] == 1 and v["by_unit_kind"]["view_crop"]["stale"] == 1
    assert v["pages_with_page_image"] == 3 and v["pages_without_page_image"] == [3, 4]
    assert v["collections"] == [VISUAL_COL]
    assert c["failed"]["count"] == 1 and c["failed"]["units"][0]["last_error"].startswith("ColQwen timeout")
    assert c["failed"]["units"][0]["page_number"] == 3 and c["failed"]["units"][0]["attempts"] == 3
    assert c["skipped"]["count"] == 1 and c["skipped"]["units"][0]["last_error"] == "blank page"
    assert c["stale"]["count"] == 2  # status stale + indexed with an old config hash
    assert {(u["page_number"], u["unit_kind"]) for u in c["stale"]["units"]} == {(5, "page_image"), (1, "view_crop")}
    assert get_coverage(gq["version_id"])["stale"]["count"] == 1  # without a current hash: status only
    assert c["crops"]["view_regions"] == 3 and c["crops"]["view_crops_indexed"] == 1
    assert c["page_coverage"]["by_state"] == {"complete": 3, "failed": 1, "skipped": 1}
    assert [r["page_number"] for r in c["page_coverage"]["not_complete"]] == [3, 4]
    # text: hand count through the ledger and the objects
    ir = gq["index_result"].counts
    t = c["text"]
    assert t["by_collection"][f"{PREFIX}text"]["indexed"] == ir["text_points"]
    assert t["by_collection"][f"{PREFIX}toc"]["indexed"] == ir["toc_points"]
    with session_scope() as s:
        pages = s.execute(text("""
            SELECT count(DISTINCT o.page_id) FROM vector_index_references r
            JOIN information_objects o ON o.id = r.information_object_id
            WHERE o.document_version_id = :v"""), {"v": gq["version_id"]}).scalar()
    assert t["pages_with_text_vectors"] == pages and pages >= 4
    # scope: page range
    sc = get_coverage(gq["version_id"], scope={"page_range": [3, 4]})
    assert sc["pages_total"] == 2 and sc["failed"]["count"] == 1 and sc["visual"]["pages_with_page_image"] == 0
    capped = get_coverage(gq["version_id"], max_list=1)
    assert capped["visual"]["pages_without_page_image"] == [3]
    assert capped["visual"]["pages_without_page_image_count"] == 2


def test_audit_zero_broken_links(gq, visual):
    from eidos.rag.audit import trace_samples

    r = trace_samples(gq["version_id"], 3)
    assert r["broken_count"] == 0, r["broken"]
    assert r["ok"] and r["objects_sampled"] >= 10 and r["object_types"] >= 8
    lc = r["links_checked"]
    assert lc["page"] == r["objects_sampled"] and lc["region"] > 0 and lc["object_evidence"] > 0
    assert lc["edge"] > 0 and lc["vector_point"] > 0 and lc["visual_point"] == 3 + 1  # page_image <= 3, view 1
    for col in (f"{PREFIX}text", f"{PREFIX}toc", VISUAL_COL):
        o = r["orphans"][col]
        assert o["exists"] and o["points_without_ref"] == 0 and o["refs_without_point"] == 0, (col, o)
    tag = r["samples"]["tag"][0]
    assert tag["links"]["page_number"] == 1 and tag["links"]["edges"].get("IN_VIEW") == 1
    assert isinstance(r["gaps"], dict)  # gaps (no bbox / evidence / vector) are reported, not broken


def test_audit_detects_broken_payload_and_orphans(gq, visual, opts):
    from eidos.index.qdrant_store import get_client
    from eidos.rag.audit import trace_samples

    client = get_client()
    col = f"{PREFIX}text"
    with session_scope() as s:
        oid, pid = s.execute(text("""
            SELECT r.information_object_id, r.qdrant_point_id::text FROM vector_index_references r
            JOIN information_objects o ON o.id = r.information_object_id
            WHERE o.document_version_id = :v AND r.qdrant_collection = :c AND o.object_type IN (
              SELECT object_type FROM information_objects WHERE document_version_id = :v GROUP BY 1
              HAVING count(*) = 1)
            ORDER BY o.object_type LIMIT 1"""),
            {"v": gq["version_id"], "c": col}).first()
    orphan = str(uuid.uuid4())
    good = client.retrieve(col, ids=[pid], with_payload=True)[0].payload["page_id"]
    try:
        client.set_payload(col, payload={"page_id": str(gq["pages"][2])}, points=[pid])
        client.upsert(col, points=[models.PointStruct(id=orphan, vector=[0.1] * 64,
                                                      payload={"document_version_id": str(gq["version_id"])})])
        r = trace_samples(gq["version_id"], 3)
        b = [x for x in r["broken"] if x["object_id"] == str(oid)]
        assert b and b[0]["link"] == "qdrant_point" and "page_id" in b[0]["problem"] and not r["ok"]
        o = r["orphans"][col]
        assert o["points_without_ref"] == 1 and o["examples"]["points_without_ref"] == [orphan]
        assert "points_without_ref" in o["causes"]
    finally:
        client.set_payload(col, payload={"page_id": good}, points=[pid])
        client.delete(col, points_selector=models.PointIdsList(points=[orphan]))
    assert trace_samples(gq["version_id"], 3)["broken_count"] == 0


def test_validate_covers_visual_units(gq, visual, opts):
    from eidos.index.validate import build_report

    rep = build_report(gq["version_id"], index_overrides=opts["index"])
    assert rep["visual"]["by_unit_kind"]["page_image"] == {"indexed": 3, "failed": 1, "skipped": 1}
    assert rep["visual"]["pages_with_page_image"] == 3 and rep["visual"]["collections"] == [VISUAL_COL]
    vc = rep["vectors"][VISUAL_COL]
    assert vc["exists"] and vc["points_without_ref"] == 0 and vc["refs_without_point"] == 0
    assert any("visual index units failed" in i["message"] for i in rep["issues"])
    with session_scope() as s:  # visual rows are never counted as refs without a target
        n = s.execute(text("SELECT count(*) FROM vector_index_references WHERE information_object_id IS NULL "
                           "AND toc_node_id IS NULL AND entity_id IS NULL AND unit_kind IS NULL")).scalar()
    assert rep["vectors"]["refs_without_target"] == n


def test_router_search_and_coverage(kb, gq, visual):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from eidos.api.routers import evidence

    app = FastAPI()
    app.include_router(evidence.router)
    c = TestClient(app)
    r = c.post("/api/evidence/search", json={"query": "81-XV-1001 gate valve", "version_ids": [str(kb["version_id"])],
                                             "channels": ["lexical", "identifier"], "top_k": 5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["results"] and len(body["results"]) <= 5
    top = body["results"][0]
    assert top["ref"] == {"kind": "object", "id": str(kb["objects"]["valve1"])} and top["page_number"] == 2
    assert set(body["trace"]["channels"]) == {"lexical", "identifier"} and "result" not in top
    assert c.post("/api/evidence/search", json={"query": "x", "version_ids": ["nope"]}).status_code == 422
    assert c.post("/api/evidence/search", json={"query": "x", "version_ids": [str(kb["version_id"])],
                                                "channels": ["bogus"]}).status_code == 422
    cov = c.get(f"/api/versions/{gq['version_id']}/evidence-coverage", params={"config_hash": "h1"}).json()
    assert cov["visual"]["pages_with_page_image"] == 3 and cov["stale"]["count"] == 2


def test_cli_plugin(gq, visual):
    import json

    import typer
    from typer.testing import CliRunner

    from eidos.rag import commands

    app = typer.Typer()
    commands.register(app)
    run = CliRunner().invoke(app, ["evidence-coverage", str(gq["version_id"]), "--json"])
    assert run.exit_code == 0, run.output
    assert json.loads(run.output)["failed"]["count"] == 1
    run = CliRunner().invoke(app, ["audit-retrieval", str(gq["version_id"])])
    assert run.exit_code == 0, run.output
    assert "broken links: 0" in run.output
