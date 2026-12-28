"""Cross-model confirmation in vlm_diagrams with fake clients: confirmed items get confirmed_by and confirmed /
candidate edges; rejected items become AMBIGUOUS edges with a review item; unjudged items are unchanged; the
profile toggle and the verifier provider gate the hook. Synthetic version (tests/export/graph_synth)."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from eidos.db.models import ExtractionRun, GraphEdge, InformationObject, Region, ReviewItem
from eidos.db.session import session_scope
from eidos.extract import vlm_stage
from eidos.providers.openai_compat import ChatResult

MERGED = {
    "diagram_type": "pid", "diagram_type_confidence": 0.9, "summary": "Two pumps and a transmitter.",
    "uncertainties": [], "tiles": 1,
    "components": [
        {"id": "c1", "type": "pump", "tag": "P-1A", "label": "pump A", "confidence": 0.9, "evidence": "observed",
         "crop_bbox": {"x0": .1, "y0": .2, "x1": .3, "y1": .4}, "page_bbox": {"x0": .1, "y0": .1, "x1": .15, "y1": .2}},
        {"id": "c2", "type": "pump", "tag": "P-1B", "label": "pump B", "confidence": 0.85, "evidence": "observed",
         "crop_bbox": {"x0": .4, "y0": .2, "x1": .6, "y1": .4}, "page_bbox": {"x0": .2, "y0": .1, "x1": .25, "y1": .2}},
        {"id": "c3", "type": "transmitter", "tag": "LT-9", "label": None, "confidence": 0.7, "evidence": "observed",
         "crop_bbox": {"x0": .7, "y0": .1, "x1": .8, "y1": .2}, "page_bbox": {"x0": .3, "y0": .1, "x1": .32, "y1": .15}},
    ],
    "connections": [
        {"source_id": "c1", "target_id": "c2", "relationship_type": "FEEDS", "direction": "forward",
         "line_label": "6in", "confidence": 0.8, "evidence": "observed"},             # confirmed -> confirmed
        {"source_id": "c3", "target_id": "c2", "relationship_type": "SIGNALS_TO", "direction": "forward",
         "confidence": 0.8, "evidence": "observed"},                                    # rejected -> AMBIGUOUS
        {"source_id": "c3", "target_id": "c1", "relationship_type": "SIGNALS_TO", "direction": "forward",
         "confidence": 0.6, "evidence": "inferred"},                                    # ambiguous, confirmed -> candidate
        {"source_id": "c2", "target_id": "c1", "relationship_type": "FEEDS", "direction": "forward",
         "confidence": 0.8, "evidence": "observed"},                                    # unjudged -> unchanged
    ],
}
VERDICTS = {"components": [{"id": "c1", "verdict": "confirmed"}, {"id": "c2", "verdict": "rejected",
                                                                   "reason": "no pump symbol there"},
                           {"id": "c3", "verdict": "unsure", "reason": "cut off"}],
            "connections": [{"index": 0, "verdict": "confirmed"}, {"index": 1, "verdict": "rejected",
                                                                     "reason": "no line"},
                            {"index": 2, "verdict": "confirmed"}, {"index": 3, "verdict": "unsure"}]}


class FakeVerifier:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        self.calls.append({"messages": messages, "schema": json_schema, "schema_name": schema_name})
        if isinstance(self.reply, Exception):
            raise self.reply
        content = json.dumps(self.reply)
        return ChatResult(content, self.reply, {}, "verifier-x", 0.01, 1)


@pytest.fixture()
def synth(ws_db):
    from graph_synth import build_graph_version, delete_graph_version

    ids = build_graph_version("vlmconf")
    with session_scope() as s:
        p1 = ids["pages"][1]
        reg = Region(id=uuid.uuid4(), page_id=p1, document_version_id=ids["version_id"], region_type="diagram",
                     region_subtype="view", bbox_source={}, bbox_normalized={"x0": .05, "y0": .05, "x1": .4, "y1": .5},
                     detector="test", route="vlm", metadata_={"stage": vlm_stage.STAGE})
        s.add(reg)
        run = ExtractionRun(document_id=ids["document_id"], document_version_id=ids["version_id"], page_id=p1,
                            stage=vlm_stage.STAGE, provider="vlm:default_vlm", status="running")
        s.add(run)
        s.flush()
        ids.update(diagram_region=reg.id, run_id=run.id)
    yield ids
    delete_graph_version(ids)


def _cfg(verifier=None):
    from eidos.registry import get_taxonomy

    tax_ent = get_taxonomy("entity_type")
    tax_rel = get_taxonomy("relationship_type")
    return {"p": {"bbox_scale": 1000, "connection_min_confidence": 0.5, "connection_ambiguous_evidence": ["inferred"]},
            "entity_types": {t["key"] for t in tax_ent} | {"pump", "transmitter"},
            "rel_tax": {t["key"]: t for t in tax_rel}, "legend_pages": set(),
            "verifier": verifier, "verifier_model": "verifier-x"}


def _persist(ids, merged, cfg):
    from eidos.db.models import Page

    with session_scope() as s:
        page = s.get(Page, ids["pages"][1])
        return vlm_stage.persist_diagram(
            s, page, cfg, merged, region_id=ids["diagram_region"], run_id=ids["run_id"],
            crop_bn={"x0": .05, "y0": .05, "x1": .4, "y1": .5}, crop_uri="file://crop.png", label="PLAN",
            cand={"id": ids["regions"]["plan"], "region_type": "view", "route_rule": "test"})


def _edges(ids):
    with session_scope() as s:
        objs = {o.id: o for o in s.scalars(select(InformationObject).where(
            InformationObject.document_version_id == ids["version_id"],
            InformationObject.object_type == "diagram_component"))}
        tag = {oid: o.structured_content["tag"] for oid, o in objs.items()}
        edges = list(s.scalars(select(GraphEdge).where(GraphEdge.document_version_id == ids["version_id"],
                                                       GraphEdge.stage == vlm_stage.STAGE)))
        conn = {(tag[e.src_id], tag[e.tgt_id]): e for e in edges if e.rel_type == "CONNECTED_TO"}
        in_view = {tag[e.src_id]: e for e in edges if e.rel_type == "IN_VIEW"}
        reviews = list(s.scalars(select(ReviewItem).where(ReviewItem.document_version_id == ids["version_id"],
                                                          ReviewItem.stage == vlm_stage.STAGE)))
        return objs, tag, conn, in_view, reviews


def test_confirmation_hook_confirmed_and_rejected(synth):
    merged = json.loads(json.dumps(MERGED))
    fake = FakeVerifier(VERDICTS)
    cfg = _cfg(fake)
    base_vars = {"doc_number": "DWG-100", "doc_title": "GA", "drawing_type": "pid", "page_number": 1,
                 "region_type": "view"}
    info = vlm_stage.confirm_diagram(cfg, merged, b"\x89PNGfake", base_vars, "PLAN", synth["run_id"])
    assert (info["confirmed"], info["rejected"], info["unjudged"]) == (3, 2, 2) and info["model"] == "verifier-x"
    call = fake.calls[0]
    assert call["schema_name"] == "cross_model_confirmation" and call["schema"]["required"] == ["components",
                                                                                                "connections"]
    user = call["messages"][1]["content"]
    assert user[1]["type"] == "image_url" and "P-1A" in user[0]["text"] and '"index": 1' in user[0]["text"]
    assert '"bbox": [100, 200, 300, 400]' in user[0]["text"]  # crop coordinates in bbox_scale
    assert "_verification" not in merged["components"][2] and "_verification" not in merged["connections"][3]

    _persist(synth, merged, cfg)
    objs, _tag, conn, in_view, reviews = _edges(synth)
    by_tag = {o.structured_content["tag"]: o for o in objs.values()}
    assert by_tag["P-1A"].structured_content["confirmed_by"] == "verifier-x"
    assert by_tag["P-1B"].structured_content["rejected_by"] == "verifier-x"
    assert "confirmed_by" not in by_tag["LT-9"].structured_content and "rejected_by" not in by_tag["LT-9"].structured_content
    # components: rejected -> AMBIGUOUS IN_VIEW + review item; confirmed / unjudged IN_VIEW unchanged
    assert in_view["P-1B"].tier == "AMBIGUOUS" and in_view["P-1B"].attributes["rejected_by"] == "verifier-x"
    assert in_view["P-1A"].tier == "EXTRACTED" and in_view["P-1A"].attributes["confirmed_by"] == "verifier-x"
    assert in_view["LT-9"].tier == "EXTRACTED" and "confirmed_by" not in in_view["LT-9"].attributes
    # connections
    e = conn[("P-1A", "P-1B")]
    assert (e.tier, e.status, e.attributes["confirmed_by"]) == ("INFERRED", "confirmed", "verifier-x")
    e = conn[("LT-9", "P-1B")]
    assert (e.tier, e.status, e.attributes["rejected_by"]) == ("AMBIGUOUS", "needs_review", "verifier-x")
    e = conn[("LT-9", "P-1A")]
    assert (e.tier, e.status) == ("INFERRED", "candidate")  # was ambiguous (inferred evidence); confirmed
    e = conn[("P-1B", "P-1A")]
    assert (e.tier, e.status) == ("INFERRED", "candidate") and "confirmed_by" not in e.attributes
    # review items for the rejected connection and the rejected component
    targets = {(r.target_kind, r.target_id): r for r in reviews}
    assert ("edge", conn[("LT-9", "P-1B")].id) in targets
    assert "rejected" in targets[("edge", conn[("LT-9", "P-1B")].id)].summary
    assert ("object", by_tag["P-1B"].id) in targets
    assert targets[("object", by_tag["P-1B"].id)].issue_type == "cross_model_rejected"
    assert ("edge", conn[("P-1A", "P-1B")].id) not in targets


def test_confirmation_failure_or_invalid_leaves_items_unchanged(synth):
    for reply in (RuntimeError("verifier down"), {"components": "nope"}):
        merged = json.loads(json.dumps(MERGED))
        info = vlm_stage.confirm_diagram(_cfg(FakeVerifier(reply)), merged, b"png", {"page_number": 1}, "PLAN",
                                         synth["run_id"])
        assert info["confirmed"] == info["rejected"] == 0 and info["unjudged"] == 7 and info["error"]
        assert not any("_verification" in c for c in merged["components"] + merged["connections"])


def test_setup_confirmation_gates(restore_config, monkeypatch):
    cfg: dict = {}
    assert vlm_stage.setup_confirmation(cfg, {}) is None and cfg["verifier"] is None
    note = vlm_stage.setup_confirmation(cfg, {"cross_model_confirmation": {"extraction": True}})
    assert "not enabled" in note and cfg["verifier"] is None  # seed: verifier_llm inactive
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        c.put("/api/admin/models/verifier", json={"enabled": True})
        note = vlm_stage.setup_confirmation(cfg, {"cross_model_confirmation": {"extraction": True}})
        assert "no vision" in note and cfg["verifier"] is None
        c.put("/api/admin/models/verifier", json={"supports_vision": True})
    assert vlm_stage.setup_confirmation(cfg, {"cross_model_confirmation": {"extraction": True}}) is None
    assert cfg["verifier"] is not None and cfg["verifier_key"] == "verifier_llm"
