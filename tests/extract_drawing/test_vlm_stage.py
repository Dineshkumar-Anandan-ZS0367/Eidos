from __future__ import annotations

import pytest
from drawing_vlm_fakes import INVALID, VALID, FakeChat
from sqlalchemy import func, select

from eidos.db.models import (
    DocumentVersion,
    Entity,
    ExtractionRun,
    InformationObject,
    ObjectEntity,
    ProcessingProfile,
    PromptExecutionRecord,
    Region,
    RegionAsset,
    Relationship,
    RelationshipEvidence,
)
from eidos.db.session import session_scope
from eidos.extract import vlm_stage
from eidos.extract.drawing_stage import run as run_drawing
from eidos.extract.vlm_stage import STAGE, inner_bbox, to_page
from eidos.geometry import crop_to_page, valid
from eidos.pipeline.stages import StageContext
from eidos.storage import get_storage

TOCS = {"pid": {"doc_number": "B224-020-81-41-34213", "title": "P&ID CRUDE CHARGE PUMPS", "doc_kind": "pid",
                "discipline": "process", "start_page": 1, "end_page": 1}}

def _prep(make_version):
    ids = make_version([{"kind": "drawing", "toc": "pid"}], TOCS, render=True)
    assert run_drawing(StageContext(ids["version_id"], "drawing_extract")).ok
    return ids


def _ctx(vid, force=False):
    return StageContext(vid, STAGE, force=force, workers=2)


def test_bbox_mapping_crop_to_page():
    crop = {"x0": 0.2, "y0": 0.1, "x1": 0.6, "y1": 0.5}
    # per-mille, fractions and pixels all map to the same inner box
    assert inner_bbox([250, 500, 750, 1000], 1000, 800, 600) == {"x0": 0.25, "y0": 0.5, "x1": 0.75, "y1": 1.0}
    assert inner_bbox([0.25, 0.5, 0.75, 1.0], 1000, 800, 600) == {"x0": 0.25, "y0": 0.5, "x1": 0.75, "y1": 1.0}
    assert inner_bbox([400, 600, 1200, 1200], 1000, 1600, 1200) == {"x0": 0.25, "y0": 0.5, "x1": 0.75, "y1": 1.0}
    assert inner_bbox([10, 10, 10, 20], 1000, 100, 100) is None  # degenerate
    assert inner_bbox("nonsense", 1000, 100, 100) is None
    pb = to_page(crop, {"x0": 0.25, "y0": 0.5, "x1": 0.75, "y1": 1.0})
    assert pb == pytest.approx({"x0": 0.3, "y0": 0.3, "x1": 0.5, "y1": 0.5})
    assert crop_to_page(crop, {"x0": 0, "y0": 0, "x1": 1, "y1": 1}) == pytest.approx(crop)


def test_vlm_stage_valid_then_repair(make_version, monkeypatch, job_errors):
    ids = _prep(make_version)
    vid = ids["version_id"]
    fake = FakeChat(initial=[INVALID, VALID, VALID], repair=[VALID])
    fake.install(monkeypatch)
    res = vlm_stage.run(_ctx(vid))
    assert res.ok and not res.failed_pages, job_errors(vid, STAGE)
    assert res.counts["regions"] == 3  # PLAN, SECTION A-A, DETAIL-1 views (drawing area dropped: prefer_views)
    assert res.counts["invalid"] == 1 and res.counts["repaired"] == 1
    assert len(fake.calls) == 4 and sum(1 for c in fake.calls if not c["image"]) == 1
    first = next(c for c in fake.calls if c["image"])
    assert "P-8213A" in first["user"][0]["text"]  # text-layer hints are passed to the model
    assert "pump" in first["user"][0]["text"] and "SIGNALS_TO" in first["user"][0]["text"]
    assert first["user"][1]["type"] == "image_url" and first["schema"]["required"]
    assert "Never invent" in first["system"] and "{" not in first["system"].replace("{\"", "")

    with session_scope() as s:
        runs = list(s.scalars(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                          ExtractionRun.stage == STAGE)))
        assert len(runs) == 3 and all(r.status == "done" for r in runs)
        assert all(r.provider == "vlm:default_vlm" and r.prompt_version_id for r in runs)
        st = get_storage()
        for r in runs:
            assert st.exists(r.raw_output_uri) and st.exists(r.validated_output_uri)
        repaired = [r for r in runs if r.metrics["attempts"] == 2]
        assert len(repaired) == 1
        raw = st.get_json(repaired[0].raw_output_uri)
        assert raw["attempts"][1]["kind"] == "repair" and raw["attempts"][1]["errors_before"]
        n_pe = s.scalar(select(func.count()).select_from(PromptExecutionRecord)
                        .where(PromptExecutionRecord.extraction_run_id == repaired[0].id))
        assert n_pe == 2

        regs = list(s.scalars(select(Region).where(Region.document_version_id == vid, Region.region_type == "diagram")))
        assert len(regs) == 3 and all(r.crop_uri and st.exists(r.crop_uri) and r.parent_region_id for r in regs)
        asset = s.scalar(select(RegionAsset).where(RegionAsset.region_id == regs[0].id))
        assert asset.transformation_metadata["crop_box_norm"] == regs[0].bbox_normalized
        assert asset.transformation_metadata["px_w"] > 0

        comps = list(s.scalars(select(InformationObject).where(InformationObject.document_version_id == vid,
                                                                InformationObject.object_type == "diagram_component")))
        assert len(comps) == 12
        c1 = next(c for c in comps if c.structured_content["tag"] == "P-8213A" and c.region_id == regs[0].id)
        reg = regs[0].bbox_normalized
        assert c1.bbox_normalized == pytest.approx(crop_to_page(reg, {"x0": 0.1, "y0": 0.2, "x1": 0.3, "y1": 0.4}),
                                                   abs=1e-4)
        assert valid(c1.bbox_normalized)
        unknown = [c for c in comps if c.object_subtype == "unknown"]
        assert len(unknown) == 3  # type outside the taxonomy is kept as "unknown", not invented
        summaries = list(s.scalars(select(InformationObject).where(InformationObject.document_version_id == vid,
                                                                    InformationObject.object_type == "diagram_summary")))
        assert len(summaries) == 3 and summaries[0].content_text.startswith("Two crude charge pumps")

        ents = list(s.scalars(select(Entity).where(Entity.document_version_id == vid)))
        assert len(ents) == 12 and all(e.resolution_status == "candidate" for e in ents)
        assert s.scalar(select(func.count()).select_from(ObjectEntity).join(Entity)
                        .where(Entity.document_version_id == vid)) == 12
        rels = list(s.scalars(select(Relationship).where(Relationship.document_version_id == vid)))
        assert len(rels) == 9  # 3 valid connections x 3 regions (dangling c9 dropped)
        assert {r.relationship_type for r in rels} == {"FEEDS", "SIGNALS_TO", "ASSOCIATED_WITH"}
        assert all(r.verification_status == "unverified" and r.extraction_method == "vlm" for r in rels)
        assoc = next(r for r in rels if r.relationship_type == "ASSOCIATED_WITH")
        src = s.get(Entity, assoc.source_entity_id)
        assert src.canonical_name == "P-8213A" and assoc.attributes["original_type"] == "RECIRCULATES"
        ev = s.scalar(select(RelationshipEvidence).where(RelationshipEvidence.relationship_id == rels[0].id))
        assert ev.source_crop_uri and valid(ev.bbox_normalized)

    # done pages are skipped without --force; --force replaces outputs (idempotent)
    res2 = vlm_stage.run(_ctx(vid))
    assert res2.counts["skipped_done"] == 1 and res2.counts["pages"] == 0
    res3 = vlm_stage.run(_ctx(vid, force=True))
    assert res3.ok and res3.counts["regions"] == 3
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(InformationObject).where(
            InformationObject.document_version_id == vid, InformationObject.object_type == "diagram_component")) == 12
        assert s.scalar(select(func.count()).select_from(Entity).where(Entity.document_version_id == vid)) == 12
        assert s.scalar(select(func.count()).select_from(Region).where(
            Region.document_version_id == vid, Region.region_type == "diagram")) == 3


def test_vlm_invalid_twice_marks_run_failed(make_version, monkeypatch):
    ids = _prep(make_version)
    vid = ids["version_id"]
    fake = FakeChat(initial=["not json at all", VALID, VALID], repair=[INVALID])
    fake.install(monkeypatch)
    res = vlm_stage.run(_ctx(vid))
    assert res.ok and res.counts["invalid"] == 1 and res.counts["repaired"] == 0
    with session_scope() as s:
        runs = list(s.scalars(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                          ExtractionRun.stage == STAGE)))
        failed = [r for r in runs if r.status == "failed"]
        assert len(failed) == 1 and failed[0].error_details["validation_errors"]
        assert get_storage().exists(failed[0].raw_output_uri)
        n = s.scalar(select(func.count()).select_from(InformationObject).where(
            InformationObject.document_version_id == vid, InformationObject.object_type == "diagram_summary"))
        assert n == 2


def test_vlm_disabled_profile_skips(make_version, monkeypatch):
    ids = _prep(make_version)
    vid = ids["version_id"]
    with session_scope() as s:
        prof = ProcessingProfile(profile_key=f"test_novlm_{vid.hex[:8]}", version=1, name="no vlm",
                                 settings={"vlm": {"enabled": False}})
        s.add(prof)
        s.flush()
        s.get(DocumentVersion, vid).processing_profile_id = prof.id
        pid = prof.id
    fake = FakeChat([], [])
    fake.install(monkeypatch)
    try:
        res = vlm_stage.run(_ctx(vid))
        assert res.ok and res.counts == {"skipped": 1} and "disabled" in res.message and not fake.calls
    finally:
        with session_scope() as s:
            s.get(DocumentVersion, vid).processing_profile_id = None
            s.delete(s.get(ProcessingProfile, pid))
