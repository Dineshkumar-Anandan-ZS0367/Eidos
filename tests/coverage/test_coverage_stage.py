"""Stage 85 `coverage`: word accounting, residual_text objects (indexed), page_coverage roll-up, review items."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from eidos.coverage import stage as coverage_stage
from eidos.coverage.words import Claimer, NWord, claim_words, cluster_blocks, cluster_lines, word_token
from eidos.db.models import InformationObject, ObjectEvidence, Page, PageCoverage, ReviewItem
from eidos.db.session import session_scope
from eidos.extract.common import add_evidence, add_object
from eidos.graph import upsert_coverage
from eidos.pipeline.stages import StageContext

from .conftest import PREFIX, line_words, norm_box, put_words

STAGE = "coverage"


def run_cov(built, storage, **opts):
    ctx = StageContext(built.version_id, STAGE, storage=storage, options={"coverage": opts} if opts else {})
    return coverage_stage.run(ctx)


def obj(page_id, *, stage="docling_extract", object_type="paragraph", text=None, words=None, bbox=None,
        evidence_words=None, structured=None):
    with session_scope() as s:
        page = s.get(Page, page_id)
        o = add_object(s, page, stage=stage, object_type=object_type, extraction_method="docling",
                       content_text=text, bbox=bbox or (norm_box(words) if words else None), structured=structured)
        add_evidence(s, o, source_text=text)
        if evidence_words:
            add_evidence(s, o, bbox=norm_box(evidence_words), source_text=text)
        return o.id


def residuals(version_id) -> list[InformationObject]:
    with session_scope() as s:
        return list(s.scalars(select(InformationObject).where(
            InformationObject.document_version_id == version_id, InformationObject.object_type == "residual_text")
            .order_by(InformationObject.bbox_normalized["y0"].astext)))


def cov_row(page_id, stage=STAGE) -> PageCoverage:
    with session_scope() as s:
        return s.scalar(select(PageCoverage).where(PageCoverage.page_id == page_id, PageCoverage.stage == stage))


def reviews(page_id) -> dict[str, ReviewItem]:
    with session_scope() as s:
        return {r.issue_type: r for r in s.scalars(select(ReviewItem).where(ReviewItem.page_id == page_id,
                                                                             ReviewItem.state == "open"))}


# ------------------------------------------------------------------------------------------------- units
def _w(i, x0, y0, x1, y1, t):
    return NWord(i, x0, y0, x1, y1, t, word_token(t))


def test_claim_requires_box_and_text():
    words = [_w(0, 0.1, 0.1, 0.15, 0.11, "Pump"), _w(1, 0.16, 0.1, 0.2, 0.11, "P-101A,"),
             _w(2, 0.1, 0.5, 0.15, 0.51, "Pump")]
    box = {"x0": 0.05, "y0": 0.05, "x1": 0.3, "y1": 0.2}
    got = claim_words(words, [Claimer(box, "object", "a", "pump"), Claimer(box, "boilerplate", "b", None)])
    assert got[0].ref == "a"  # text + box
    assert got[1].ref == "b"  # token "p-101a" not in the object's text -> geometry-only boilerplate claims it
    assert got[2] is None  # outside every box


def test_cluster_lines_and_blocks():
    words = [_w(0, 0.10, 0.10, 0.14, 0.11, "SEE"), _w(1, 0.145, 0.10, 0.19, 0.11, "NOTE"),
             _w(2, 0.10, 0.112, 0.15, 0.122, "BELOW"),  # next line, same block
             _w(3, 0.60, 0.80, 0.70, 0.81, "FAR")]  # far away -> own block
    lines = cluster_lines(words)
    assert [ln.text for ln in lines] == ["SEE NOTE", "BELOW", "FAR"]
    blocks = cluster_blocks(lines)
    assert [[ln.text for ln in b] for b in blocks] == [["SEE NOTE", "BELOW"], ["FAR"]]


# ------------------------------------------------------------------------------------------------- stage
def text_page(built, storage):
    """Page 1: heading + paragraph extracted; a stray two-line note and a far label are not; a repeated triage
    line; punctuation."""
    pid = built.page_ids[1]
    head = line_words("1.0 GENERAL", 72, 80, block=0, line=0)
    para = line_words("Pipes shall be seamless and hydrotested.", 72, 100, block=1, line=0)
    stray1 = line_words("SEE NOTE 7", 300, 400, block=2, line=0)
    stray2 = line_words("FOR SUPPORTS", 300, 412, block=2, line=1)
    far = line_words("TYP.", 500, 700, block=3, line=0)
    bp = line_words("Confidential - ACME", 72, 820, block=4, line=0)
    dash = [[400, 600, 410, 610, "—", 5, 0, 0]]
    put_words(storage, built.version_id, 1, head + para + stray1 + stray2 + far + bp + dash)
    with session_scope() as s:
        s.get(Page, pid).stage_status = {"docling_extract": "done"}
    obj(pid, object_type="heading", text="1.0 GENERAL", words=head)
    obj(pid, object_type="requirement", text="Pipes shall be seamless and hydrotested.", words=para)
    return {"head": head, "para": para, "stray": stray1 + stray2, "far": far, "bp": bp}


def test_residual_text_for_unclaimed_words(make_version, storage):
    built = make_version(["text"], boilerplate={1: ["Confidential - ACME"]})
    w = text_page(built, storage)
    res = run_cov(built, storage, word_coverage_min=0.5)
    assert res.ok and res.counts["pages"] == 1 and res.counts["residual_objects"] == 2
    r = residuals(built.version_id)
    assert [o.content_text for o in r] == ["SEE NOTE 7\nFOR SUPPORTS", "TYP."]
    assert r[0].structured_content["n_words"] == 5 and r[0].structured_content["n_lines"] == 2
    assert r[0].metadata_["stage"] == STAGE and r[0].observed_type == "residual_text"
    assert r[0].toc_node_id == built.toc_id
    assert r[0].bbox_normalized["x0"] == pytest.approx(300 / 595, abs=1e-6)
    with session_scope() as s:
        ev = s.scalar(select(ObjectEvidence).where(ObjectEvidence.information_object_id == r[0].id))
        assert ev.source_text == "SEE NOTE 7\nFOR SUPPORTS" and ev.evidence_type == "text_span"
    c = cov_row(built.page_ids[1])
    m = c.metrics
    n_bp = len(w["bp"]) - 1  # the "-" of "Confidential - ACME" is punctuation: ignored like the dash
    n_counted = len(w["head"]) + len(w["para"]) + len(w["stray"]) + len(w["far"]) + n_bp
    assert m["words_total"] == n_counted and m["words_ignored"] == 2
    assert m["words_claimed"] == len(w["head"]) + len(w["para"]) and m["words_boilerplate"] == n_bp
    assert m["words_residual"] == 6 and m["word_coverage"] == 1.0
    assert m["word_coverage_extracted"] == pytest.approx((n_counted - 6) / n_counted, abs=1e-4)
    assert m["words_by_stage"] == {"docling_extract": len(w["head"]) + len(w["para"])}
    assert c.state == "complete" and c.detected_counts == {"heading": 1, "requirement": 1, "residual_text": 2}
    assert c.expected_kinds == ["text_content"]
    assert {g["kind"] for g in c.gaps} == {"residual_text"}


def test_low_word_coverage_review(make_version, storage):
    built = make_version(["text"], boilerplate={1: ["Confidential - ACME"]})
    text_page(built, storage)
    run_cov(built, storage, word_coverage_min=0.95)
    c = cov_row(built.page_ids[1])
    assert c.state == "partial" and c.review_count == 1
    rv = reviews(built.page_ids[1])
    assert set(rv) == {"low_word_coverage"} and rv["low_word_coverage"].stage == STAGE
    assert rv["low_word_coverage"].details["threshold"] == 0.95


def test_figure_box_does_not_swallow_its_labels(make_version, storage):
    built = make_version(["text"])
    pid = built.page_ids[1]
    labels = line_words("PUMP P-101A", 100, 300)
    caption = line_words("Figure 1 - Layout", 100, 420)
    put_words(storage, built.version_id, 1, labels + caption)
    big = {"x0": 0.1, "y0": 0.3, "x1": 0.9, "y1": 0.55}
    obj(pid, object_type="figure", text="Figure 1 - Layout", bbox=big)
    run_cov(built, storage)
    assert [o.content_text for o in residuals(built.version_id)] == ["PUMP P-101A"]
    # a type listed in bbox_only_object_types claims by geometry alone
    run_cov(built, storage, bbox_only_object_types=["figure"])
    assert residuals(built.version_id) == []
    assert cov_row(pid).metrics["word_coverage_extracted"] == 1.0


def test_evidence_boxes_and_continuations_claim(make_version, storage):
    built = make_version(["text", "text"])
    p1, p2 = built.page_ids[1], built.page_ids[2]
    a = line_words("Values per table", 72, 100)
    b = line_words("below apply.", 72, 300)
    put_words(storage, built.version_id, 1, a + b)
    obj(p1, object_type="paragraph", text="Values per table below apply.", words=a, evidence_words=b)
    first = obj(p1, object_type="paragraph", text="The contractor shall paint all steel", words=line_words("x", 72, 600))
    c = line_words("all steel", 72, 80)
    put_words(storage, built.version_id, 2, c)
    obj(p2, object_type="paragraph", text=None, words=c, structured={"continuation_of": str(first)})
    run_cov(built, storage)
    assert residuals(built.version_id) == []
    assert cov_row(p2).metrics["word_coverage_extracted"] == 1.0


def test_zero_objects_missing_kind_and_failed_stage_reviews(make_version, storage):
    built = make_version(["text", "drawing", "blank"])
    p1, p2, p3 = (built.page_ids[i] for i in (1, 2, 3))
    put_words(storage, built.version_id, 1, line_words("Orphan words only", 72, 100))
    put_words(storage, built.version_id, 2, line_words("PLAN AT EL 100", 72, 100))
    obj(p2, stage="drawing_extract", object_type="finding", text="PLAN AT EL 100",
        words=line_words("PLAN AT EL 100", 72, 100))
    with session_scope() as s:
        pg = s.get(Page, p2)
        pg.stage_status = {"drawing_extract": "failed"}
        upsert_coverage(s, version_id=built.version_id, page_id=p2, stage="drawing_extract", state="partial",
                        metrics={"ink_coverage": 0.82, "residual_ink_share": 0.18, "word_coverage": 0.9},
                        gaps=[{"kind": "residual_ink", "bbox": {"x0": 0, "y0": 0, "x1": 0.1, "y1": 0.1}}])
    run_cov(built, storage)
    r1, r2, r3 = reviews(p1), reviews(p2), reviews(p3)
    assert {"page_without_objects", "low_word_coverage", "stage_not_run"} <= set(r1)
    assert r1["page_without_objects"].severity == "high"
    assert r1["stage_not_run"].details["stages"] == ["docling_extract"]
    assert set(r2) == {"missing_expected_kind", "stage_failed"}
    assert r2["missing_expected_kind"].details["missing"] == ["title_block"]
    assert r3 == {}  # blank page: no objects expected
    c1, c2, c3 = cov_row(p1), cov_row(p2), cov_row(p3)
    assert c1.state == "partial" and c1.metrics["words_residual"] == 3 and c1.metrics["objects"] == 0
    assert c2.state == "failed" and c2.expected_kinds == ["title_block"] and c2.review_count == 2
    m2 = c2.metrics
    assert m2["ink_coverage"] == 0.82 and m2["residual_ink_share"] == 0.18 and m2["drawing_word_coverage"] == 0.9
    assert m2["stages"]["drawing_extract"]["state"] == "partial"
    kinds = {g["kind"] for g in c2.gaps}
    assert {"missing_expected_kind", "stage_failed", "residual_ink"} <= kinds
    assert c3.state == "complete" and c3.metrics["words_total"] == 0


def test_rollup_copies_docling_item_coverage(make_version, storage):
    built = make_version(["text"])
    pid = built.page_ids[1]
    words = line_words("Plain text", 72, 100)
    put_words(storage, built.version_id, 1, words)
    obj(pid, text="Plain text", words=words)
    with session_scope() as s:
        s.get(Page, pid).stage_status = {"docling_extract": "done"}
        upsert_coverage(s, version_id=built.version_id, page_id=pid, stage="docling_extract", state="complete",
                        metrics={"docling_item_coverage": 1.0, "docling_items": 3})
    run_cov(built, storage)
    c = cov_row(pid)
    assert c.state == "complete" and c.metrics["docling_item_coverage"] == 1.0
    assert c.metrics["stages"]["docling_extract"]["docling_items"] == 3 and c.review_count == 0


def test_rerun_is_idempotent(make_version, storage):
    built = make_version(["text", "text"], boilerplate={1: ["Confidential - ACME"]})
    text_page(built, storage)
    put_words(storage, built.version_id, 2, line_words("Lonely words", 72, 100))
    run_cov(built, storage, word_coverage_min=0.95)

    def snap():
        with session_scope() as s:
            objs = sorted(str(i) for i in s.scalars(select(InformationObject.id).where(
                InformationObject.document_version_id == built.version_id)))
            revs = sorted(str(i) for i in s.scalars(select(ReviewItem.id).where(
                ReviewItem.document_version_id == built.version_id)))
            covs = sorted((str(c.id), c.state, c.review_count) for c in s.scalars(select(PageCoverage).where(
                PageCoverage.document_version_id == built.version_id)))
            evs = s.query(ObjectEvidence).filter(ObjectEvidence.document_version_id == built.version_id).count()
        return objs, revs, covs, evs

    first = snap()
    run_cov(built, storage, word_coverage_min=0.95)
    assert snap() == first


def test_residual_text_is_indexed_and_searchable(make_version, storage):
    from eidos.index.config import area_settings
    from eidos.index.embedder import FakeEmbedder
    from eidos.index.indexer import build_representations, run_index

    built = make_version(["text"])
    pid = built.page_ids[1]
    para = line_words("Paint all structural steel.", 72, 100)
    stray = line_words("HOLD FOR VENDOR DATA", 300, 500)
    put_words(storage, built.version_id, 1, para + stray)
    obj(pid, object_type="requirement", text="Paint all structural steel.", words=para)
    run_cov(built, storage)
    over = {"text_collection": f"{PREFIX}text", "toc_collection": f"{PREFIX}toc"}
    emb = FakeEmbedder(64, "fake-hash")
    with session_scope() as s:
        cfg = area_settings("index", s, version_id=built.version_id, overrides=over)
        reps, _ = build_representations(s, built.version_id, cfg, emb.model_name)
    rr = [r for r in reps if r.representation == "residual_text"]
    assert len(rr) == 1 and "HOLD FOR VENDOR DATA" in rr[0].text
    assert rr[0].payload["object_type"] == "residual_text" and rr[0].payload["page_number"] == 1

    from eidos.index.qdrant_store import get_client, make_filter, match

    try:
        client = get_client()
        client.get_collections()
    except Exception:  # noqa: BLE001
        pytest.skip("Qdrant not reachable")
    try:
        res = run_index(built.version_id, overrides=over, embedder=emb)
        assert res.ok
        hits = client.query_points(f"{PREFIX}text", query=emb.embed(["HOLD FOR VENDOR DATA"])[0], limit=3,
                                   query_filter=make_filter([match("document_version_id", built.version_id)]),
                                   with_payload=True).points
        assert hits and hits[0].payload["representation"] == "residual_text"
        assert hits[0].payload["information_object_id"] == str(residuals(built.version_id)[0].id)
    finally:
        for col in over.values():
            if client.collection_exists(col):
                client.delete_collection(col)
