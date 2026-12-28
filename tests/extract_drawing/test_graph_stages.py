from __future__ import annotations

from drawing_vlm_fakes import VALID, FakeChat
from sqlalchemy import func, select

from eidos.db.models import (
    DocumentReference,
    Entity,
    EntityResolution,
    ObjectEntity,
    Relationship,
    RelationshipEvidence,
)
from eidos.db.session import session_scope
from eidos.extract import graph_stage, vlm_stage
from eidos.extract.drawing_stage import run as run_drawing
from eidos.extract.graph_stage import normalize_identifier
from eidos.geometry import valid
from eidos.pipeline.stages import StageContext

TOCS = {
    "pid": {"doc_number": "B224-020-81-41-34213", "title": "P&ID CRUDE CHARGE PUMPS", "doc_kind": "pid",
            "discipline": "process", "start_page": 1, "end_page": 1},
    "ds": {"doc_number": "B224-020-81-41-DS-8213", "title": "DATASHEET CRUDE CHARGE PUMPS", "doc_kind": "datasheet",
           "start_page": 2, "end_page": 2},
    "spec": {"doc_number": "6-52-0014", "title": "STANDARD SPECIFICATION FOR PAINTING", "doc_kind": "specification",
             "start_page": 3, "end_page": 3},
    "jobspec": {"doc_number": "B224-020-16-50-SP-9902", "title": "JOB SPECIFICATION FOR PUMPS",
                "doc_kind": "specification", "start_page": 4, "end_page": 4},
    "ref34210": {"doc_number": "B224-020-81-41-34210", "title": "P&ID CRUDE UNIT", "doc_kind": "pid"},
    "itp_a": {"doc_number": "6-81-0133", "title": "ITP FOR PUMPS", "doc_kind": "itp"},
    "itp_b": {"doc_number": "6-81-0133", "title": "ITP FOR PUMPS (REVISED)", "doc_kind": "itp"},
}
PAGES = [
    {"kind": "drawing", "toc": "pid"},
    {"kind": "datasheet", "toc": "ds"},
    {"kind": "text", "toc": "spec", "text": "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4\n1.0 SCOPE"},
    {"kind": "text", "toc": "jobspec",
     "text": "Pumps shall comply with API 610 and flanges with ASME B16.5.\n"
             "Concrete as per IS 456 and IS:456 clause 5.\n"
             "Refer drawing B224-020-81-41-34219 and ITP 6-81-0133.\n"
             "Spare pump P-8210A shall be identical."},
]


def _ctx(vid, name, **kw):
    return StageContext(vid, name, workers=2, **kw)


def _refs(s, page_id):
    return {r.referenced_identifier_normalized: r for r in s.scalars(
        select(DocumentReference).where(DocumentReference.source_page_id == page_id))}


def test_normalize_identifier():
    cfg = {"upper": True, "dash_chars": "–—", "remove": r"\s"}
    assert normalize_identifier("b224–020-81-41- 34213", cfg) == "B224-020-81-41-34213"
    assert normalize_identifier("IS : 456", cfg, r"[\s:]") == "IS456"


def test_references_and_entities(make_version, monkeypatch, job_errors):
    ids = make_version(PAGES, TOCS, render=True)
    vid, (p_dwg, _p_ds, p_spec, p_job) = ids["version_id"], ids["page_ids"]
    assert run_drawing(_ctx(vid, "drawing_extract")).ok
    FakeChat([VALID] * 3, []).install(monkeypatch)
    assert vlm_stage.run(_ctx(vid, "vlm_diagrams")).counts["components"] == 12

    res = graph_stage.run_references(_ctx(vid, "references"))
    assert res.ok and not res.failed_pages, job_errors(vid, "references")
    with session_scope() as s:
        dwg = _refs(s, p_dwg)
        assert dwg["B224-020-81-41-34210"].resolution_status == "resolved"
        assert dwg["B224-020-81-41-34210"].referenced_toc_node_id == ids["toc_ids"]["ref34210"]
        assert dwg["B224-020-81-41-34210"].reference_type == "drawing"
        assert dwg["B224-020-81-41-34210"].metadata_["origin"] == "ref_table"
        assert valid(dwg["B224-020-81-41-34210"].bbox_normalized)
        assert dwg["6-52-0014"].resolution_status == "resolved"
        assert dwg["6-52-0014"].metadata_["occurrences"] >= 2  # ref table + note 2
        assert dwg["7-75-0097"].resolution_status == "unresolved"
        assert dwg["7-75-0097"].reference_type == "standard_drawing"
        assert "B224-020-81-41-34213" not in dwg  # own drawing number is not a reference
        assert "6-52-0014" not in _refs(s, p_spec)  # self reference on the spec's own page
        job = _refs(s, p_job)
        fuzzy = job["B224-020-81-41-34219"]
        assert fuzzy.resolution_status == "ambiguous" and fuzzy.metadata_["method"] == "fuzzy"
        assert {c["doc_number"] for c in fuzzy.resolution_candidates} >= {"B224-020-81-41-34213", "B224-020-81-41-34210"}
        itp = job["6-81-0133"]
        assert itp.resolution_status == "ambiguous" and itp.reference_type == "itp"
        assert len(itp.resolution_candidates) == 2
        assert job["IS456"].reference_type == "standard" and job["IS456"].metadata_["occurrences"] == 2
        assert {"API610", "ASMEB16.5"} <= set(job)
        assert job["API610"].resolution_status == "unresolved"
        assert valid(job["API610"].bbox_normalized)  # bbox recovered from the words layer
        n_refs = s.scalar(select(func.count()).select_from(DocumentReference)
                          .where(DocumentReference.source_page_id.in_(ids["page_ids"])))
    assert graph_stage.run_references(_ctx(vid, "references")).ok  # idempotent
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(DocumentReference)
                        .where(DocumentReference.source_page_id.in_(ids["page_ids"]))) == n_refs

    res = graph_stage.run_entities(_ctx(vid, "entities"))
    assert res.ok, res
    with session_scope() as s:
        canon = {e.canonical_identifier: e for e in s.scalars(select(Entity).where(
            Entity.document_version_id == vid, Entity.metadata_["stage"].astext == "entities"))}
        # exact identifier + compatible type -> one canonical entity (finding "equipment" + VLM "pump")
        p13a = canon["P-8213A"]
        assert p13a.entity_type == "pump" and p13a.resolution_status == "resolved"
        assert p13a.occurrence_count >= 4  # drawing tag, note (A/B expanded), datasheet item, 3 VLM components
        assert {a["page_number"] for a in p13a.attributes["appears_on"]} == {1, 2}
        assert "P-8213A/B" in p13a.attributes["variants"]
        assert canon["LT-101"].entity_type == "transmitter"
        assert canon["B224-020-81-41-34213"].entity_type == "document"
        assert canon["IS456"].entity_type == "standard"
        n_links = s.scalar(select(func.count()).select_from(ObjectEntity).where(ObjectEntity.entity_id == p13a.id))
        assert n_links >= 5
        # VLM candidates resolved onto the canonical entity by exact identifier
        res_rows = list(s.scalars(select(EntityResolution).where(EntityResolution.canonical_entity_id == p13a.id)))
        assert len(res_rows) == 3 and all(r.resolution_method == "identifier_exact" for r in res_rows)
        cand = s.get(Entity, res_rows[0].candidate_entity_id)
        assert cand.resolution_status == "resolved" and cand.metadata_["canonical_entity_id"] == str(p13a.id)
        unk = s.scalars(select(Entity).where(Entity.document_version_id == vid,
                                             Entity.metadata_["stage"].astext == "vlm_diagrams",
                                             Entity.canonical_identifier.is_(None))).all()
        assert unk and all(e.resolution_status == "candidate" for e in unk)  # untagged symbols stay candidates
        # variant (unit prefix) -> ambiguous, never merged
        assert "020-P-8210A" in canon and "P-8210A" in canon
        amb = s.scalars(select(EntityResolution).where(EntityResolution.resolution_method == "identifier_variant",
                                                       EntityResolution.candidate_entity_id.in_(
                                                           [canon["020-P-8210A"].id, canon["P-8210A"].id]))).all()
        assert len(amb) == 1 and amb[0].verification_status == "needs_review"
        assert s.get(Entity, amb[0].candidate_entity_id).resolution_status == "ambiguous"
        assert canon["P-8213A"].id != canon["P-8213B"].id  # suffix letters are distinct equipment

        rels = list(s.scalars(select(Relationship).where(Relationship.document_version_id == vid,
                                                         Relationship.attributes["stage"].astext == "entities")))
        trip = {(s.get(Entity, r.source_entity_id).canonical_identifier, r.relationship_type,
                 s.get(Entity, r.target_entity_id).canonical_identifier) for r in rels}
        assert ("B224-020-81-41-34213", "REFERENCES", "B224-020-81-41-34210") in trip
        assert ("B224-020-81-41-34213", "REFERENCES", "7-75-0097") in trip
        assert ("B224-020-16-50-SP-9902", "REFERENCES", "API610") in trip
        assert ("P-8213A", "PART_OF", "B224-020-81-41-34213") in trip
        assert ("P-8213A", "HAS_SPECIFICATION", "B224-020-81-41-DS-8213") in trip
        assert ("P-8213B", "HAS_SPECIFICATION", "B224-020-81-41-DS-8213") in trip
        assert len(trip) == len(rels)  # deduplicated
        assert all(s.scalar(select(func.count()).select_from(RelationshipEvidence)
                            .where(RelationshipEvidence.relationship_id == r.id)) >= 1 for r in rels)
        n_ent = len(canon)
        n_rel = len(rels)
    assert graph_stage.run_entities(_ctx(vid, "entities")).ok  # idempotent
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Entity).where(
            Entity.document_version_id == vid, Entity.metadata_["stage"].astext == "entities")) == n_ent
        assert s.scalar(select(func.count()).select_from(Relationship).where(
            Relationship.document_version_id == vid, Relationship.attributes["stage"].astext == "entities")) == n_rel
        assert s.scalar(select(func.count()).select_from(EntityResolution).join(
            Entity, Entity.id == EntityResolution.candidate_entity_id).where(Entity.document_version_id == vid)) == 10
        # 9 = tagged VLM components (P-8213A/B, LT-101 x 3 regions) -> exact, 1 = unit-prefix variant
