"""vlm_diagrams per view: tiling with exact tile -> page mapping, tile merge, CROPPED_FROM / IN_VIEW /
CONNECTED_TO / EXPLAINS_SYMBOL_TYPE edges, Docling figure candidates, the optional sheet_panel_layout pass.
Fake chat client only (no network)."""

from __future__ import annotations

import types

import pymupdf as fitz
import pytest
from drawing_vlm_fakes import VALID, FakeChat
from sheet_fixtures import A1, draw_sld_sheet, page_input
from sqlalchemy import select

from eidos.db.models import GraphEdge, InformationObject, Page, Region, RegionAsset, ReviewItem
from eidos.db.session import session_scope
from eidos.extract import vlm_stage
from eidos.extract.common import add_region as common_add_region
from eidos.extract.drawing_stage import load_rules, seg_params, vlm_layout_candidates
from eidos.extract.drawing_stage import run as run_drawing
from eidos.extract.vlm_stage import STAGE, plan_tiles
from eidos.geometry import crop_to_page
from eidos.pipeline.stages import StageContext

SLD_TOC = {"sld": {"doc_number": "E-SLD-0001", "title": "KEY SINGLE LINE DIAGRAM", "doc_kind": "sld",
                   "discipline": "electrical", "start_page": 1, "end_page": 1}}
W, H = A1


def _inner(page_box, tile):
    """page points -> 0..1000 inside a tile (tile: page-normalized)."""
    tx0, ty0 = tile["x0"] * W, tile["y0"] * H
    tw, th = (tile["x1"] - tile["x0"]) * W, (tile["y1"] - tile["y0"]) * H
    x0, y0, x1, y1 = page_box
    return [(x0 - tx0) / tw * 1000, (y0 - ty0) / th * 1000, (x1 - tx0) / tw * 1000, (y1 - ty0) / th * 1000]


def _comp(cid, typ, tag, box, tile, conf=0.9):
    return {"id": cid, "type": typ, "tag": tag, "label": None, "bbox": _inner(box, tile), "confidence": conf,
            "evidence": "observed"}


P101, LT101, P102 = (300, 900, 500, 1000), (1000, 900, 1100, 1000), (1700, 900, 1900, 1000)


def test_tiled_view_maps_back_to_page_and_binds(make_version, monkeypatch, job_errors):
    ids = make_version([{"kind": "sld", "toc": "sld"}], SLD_TOC, render=True)
    vid, pid = ids["version_id"], ids["page_ids"][0]
    assert run_drawing(StageContext(vid, "drawing_extract")).ok
    with session_scope() as s:
        view = s.scalar(select(Region).where(Region.page_id == pid, Region.region_type == "view"))
        assert view.label == "SINGLE LINE DIAGRAM" and view.region_subtype == "sld"
        bn = view.bbox_normalized
    dpi, tiles = plan_tiles(bn, W, H, 150, 2048, 100, 0.1, 16)
    assert dpi == 100 and len(tiles) == 2  # 2000 pt wide: 150 dpi would need 4166 px -> two 2048 px tiles
    assert tiles[0]["x0"] == pytest.approx(bn["x0"]) and tiles[1]["x1"] == pytest.approx(bn["x1"])
    assert tiles[0]["x1"] > tiles[1]["x0"]  # overlap
    t0 = {"diagram_type": "sld", "diagram_type_confidence": 0.8, "summary": "Left half.", "uncertainties": [],
          "components": [_comp("c1", "pump", "P-101", P101, tiles[0]), _comp("c2", "transmitter", "LT-101", LT101, tiles[0])],
          "connections": [{"source_id": "c1", "target_id": "c2", "relationship_type": "FEEDS", "direction": "forward",
                           "confidence": 0.9, "evidence": "observed"},
                          {"source_id": "c1", "target_id": "c9", "relationship_type": "FEEDS", "confidence": 0.9,
                           "evidence": "observed"}]}
    t1 = {"diagram_type": "sld", "summary": "Right half.", "uncertainties": ["c1 to c2 line is faint"],
          "components": [_comp("c1", "transmitter", "LT-101", LT101, tiles[1], 0.7), _comp("c2", "pump", "P-102", P102, tiles[1])],
          "connections": [{"source_id": "c1", "target_id": "c2", "relationship_type": "SIGNALS_TO",
                           "direction": "forward", "confidence": 0.4, "evidence": "inferred"}]}
    fake = FakeChat(initial=[t0, t1], repair=[], by_tile=True)
    fake.install(monkeypatch)
    res = vlm_stage.run(StageContext(vid, STAGE, workers=1))
    assert res.ok and not res.failed_pages, job_errors(vid, STAGE)
    assert res.counts["regions"] == 1 and res.counts["tiles"] == 2 and res.counts["components"] == 3
    assert len(fake.calls) == 2 and {"tile 1 of 2" in c["user"][0]["text"] for c in fake.calls} == {True, False}
    with session_scope() as s:
        diag = s.scalar(select(Region).where(Region.page_id == pid, Region.region_type == "diagram"))
        assert diag.parent_region_id == view.id and diag.metadata_["tiles"] == 2
        assets = sorted(s.scalars(select(RegionAsset).where(RegionAsset.region_id == diag.id)),
                        key=lambda a: a.transformation_metadata["tile_index"])
        assert [a.asset_type for a in assets] == ["tile", "tile"]
        assert assets[1].transformation_metadata["crop_box_norm"] == pytest.approx(tiles[1])
        comps = {o.title: o for o in s.scalars(select(InformationObject).where(
            InformationObject.page_id == pid, InformationObject.object_type == "diagram_component"))}
        assert set(comps) == {"P-101", "LT-101", "P-102"}  # LT-101 seen in both tiles -> merged
        assert comps["LT-101"].structured_content["tiles"] == [0, 1]
        for tag, box, tile in (("P-101", P101, tiles[0]), ("P-102", P102, tiles[1])):
            inner = {k: v / 1000 for k, v in zip(("x0", "y0", "x1", "y1"), _inner(box, tile), strict=True)}
            assert comps[tag].bbox_normalized == pytest.approx(crop_to_page(tile, inner), abs=1e-4)
            assert comps[tag].bbox_normalized == pytest.approx(
                {"x0": box[0] / W, "y0": box[1] / H, "x1": box[2] / W, "y1": box[3] / H}, abs=1e-4)
        assert comps["LT-101"].bbox_normalized == pytest.approx(
            {"x0": LT101[0] / W, "y0": LT101[1] / H, "x1": LT101[2] / W, "y1": LT101[3] / H}, abs=1e-4)
        edges = list(s.scalars(select(GraphEdge).where(GraphEdge.page_id == pid, GraphEdge.stage == STAGE)))
        cropped = [e for e in edges if e.rel_type == "CROPPED_FROM"]
        assert [(e.src_id, e.tgt_id) for e in cropped] == [(diag.id, view.id)]
        in_view = {e.src_id for e in edges if e.rel_type == "IN_VIEW" and e.tgt_id == view.id}
        assert in_view == {o.id for o in comps.values()}
        conn = {(e.src_id, e.tgt_id): e for e in edges if e.rel_type == "CONNECTED_TO"}
        assert len(conn) == 2  # the dangling c1 -> c9 is never invented
        sure = conn[(comps["P-101"].id, comps["LT-101"].id)]
        assert (sure.tier, sure.status, sure.method) == ("INFERRED", "candidate", "vlm")
        unsure = conn[(comps["LT-101"].id, comps["P-102"].id)]
        assert (unsure.tier, unsure.status) == ("AMBIGUOUS", "needs_review") and unsure.confidence <= 0.3
        assert s.scalar(select(ReviewItem).where(ReviewItem.target_id == unsure.id)) is not None
        legend = {o.content_text: o for o in s.scalars(select(InformationObject).where(
            InformationObject.page_id == pid, InformationObject.object_type == "legend_entry"))}
        explains = {(e.src_id, e.tgt_id): e for e in edges if e.rel_type == "EXPLAINS_SYMBOL_TYPE"}
        pump = legend["CENTRIFUGAL PUMP"].id
        lt = legend["LT LEVEL TRANSMITTER"].id
        assert set(explains) == {(pump, comps["P-101"].id), (pump, comps["P-102"].id), (lt, comps["LT-101"].id)}
        assert all(e.tier == "INFERRED" and e.attributes["same_sheet"] for e in explains.values())
        ids1 = {o.id for o in comps.values()} | {e.id for e in edges}
    FakeChat(initial=[t0, t1], repair=[], by_tile=True).install(monkeypatch)
    assert vlm_stage.run(StageContext(vid, STAGE, workers=1, force=True)).ok
    with session_scope() as s:
        ids2 = {o.id for o in s.scalars(select(InformationObject).where(
            InformationObject.page_id == pid, InformationObject.object_type == "diagram_component"))}
        ids2 |= {e.id for e in s.scalars(select(GraphEdge).where(GraphEdge.page_id == pid, GraphEdge.stage == STAGE))}
        assert ids2 == ids1  # deterministic ids


def test_docling_figure_on_text_page_is_a_candidate(make_version, monkeypatch, job_errors):
    ids = make_version([{"kind": "text", "toc": "spec", "text": "1.0 SCOPE\nFigure 1 shows the flow."}],
                       {"spec": {"doc_number": "SP-1", "title": "SPEC", "doc_kind": "specification",
                                 "start_page": 1, "end_page": 1}}, render=True)
    vid, pid = ids["version_id"], ids["page_ids"][0]
    with session_scope() as s:
        page = s.get(Page, pid)
        fig = common_add_region(s, page, stage="docling_extract", region_type="figure", detector="docling",
                                bbox={"x0": 0.1, "y0": 0.3, "x1": 0.9, "y1": 0.8}, route="vlm_candidate",
                                metadata={"picture_class": "flow_chart", "picture_confidence": 0.9})
        common_add_region(s, page, stage="docling_extract", region_type="figure", detector="docling",
                          bbox={"x0": 0.1, "y0": 0.05, "x1": 0.5, "y1": 0.25}, route=None,
                          metadata={"picture_class": "logo"})
        fig_id = fig.id
    FakeChat(initial=[VALID], repair=[]).install(monkeypatch)
    res = vlm_stage.run(StageContext(vid, STAGE, workers=1))
    assert res.ok and res.counts["regions"] == 1, job_errors(vid, STAGE)
    with session_scope() as s:
        diag = s.scalar(select(Region).where(Region.page_id == pid, Region.region_type == "diagram"))
        assert diag.parent_region_id == fig_id and diag.region_subtype == "figure"
        edges = list(s.scalars(select(GraphEdge).where(GraphEdge.page_id == pid, GraphEdge.stage == STAGE)))
        assert [(e.rel_type, e.tgt_id) for e in edges if e.rel_type == "CROPPED_FROM"] == [("CROPPED_FROM", fig_id)]
        assert not [e for e in edges if e.rel_type == "IN_VIEW"]  # a figure is not a view
        assert len([e for e in edges if e.rel_type == "CONNECTED_TO"]) == 3


def test_sheet_panel_layout_pass_with_fake(monkeypatch):
    with session_scope() as s:
        rules = load_rules(s)
    doc = fitz.open()
    pg = doc.new_page(width=A1[0], height=A1[1])
    draw_sld_sheet(pg)
    pi = page_input(pg, rules)
    fake = FakeChat(initial=[{"panels": [{"bbox": [25, 36, 864, 867], "label": "SINGLE LINE DIAGRAM"},
                                         {"bbox": [880, 30, 990, 120], "label": None}]}], repair=[])
    fake.install(monkeypatch)
    seg = {**seg_params(rules), "vlm_layout": {"enabled": True, "max_px": 800, "bbox_scale": 1000}}
    cands, info = vlm_layout_candidates(types.SimpleNamespace(page_number=1), pi, seg, {"provider_key": "default_vlm"})
    assert info["called"] and len(fake.calls) == 1 and fake.calls[0]["schema_name"] == "sheet_panel_layout"
    assert "separate drawing" in fake.calls[0]["system"] and fake.calls[0]["user"][1]["type"] == "image_url"
    assert [c.label_text for c in cands] == ["SINGLE LINE DIAGRAM", None]
    assert cands[0].bbox == pytest.approx((25 * W / 1000, 36 * H / 1000, 864 * W / 1000, 867 * H / 1000))
    # the boxes join the other signals: the framed SLD view now has frame + ink + vlm + label agreement
    from eidos.extract.readers import analyze_page

    pi.extra_candidates = cands
    a = analyze_page(pi, rules, "drawing")
    sld = next(z for z in a.zones if z.kind == "view" and z.label == "SINGLE LINE DIAGRAM")
    assert sld.meta["signals"].keys() >= {"frame", "ink", "vlm", "label"}
