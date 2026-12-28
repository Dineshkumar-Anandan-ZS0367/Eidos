"""Graph tab, sheet overlay and quality (coverage heatmap / review queue) data functions, review write path, the
overlay renderer, and AppTest smoke tests of the Graph / Quality / Workspace views. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

UI_DIR = Path(__file__).resolve().parents[2] / "ui"  # (not from conftest: module name is shared)
TIMEOUT = 90


# ------------------------------------------------------------------------------------- graph explorer
def test_search_nodes_by_tag_doc_number_and_view_label(data_db):
    from eidos.ui_data import graph_explorer as gx

    g = data_db["graph"]
    hits = gx.search_nodes(g["version_id"], "p-101a")
    kinds = {(h["kind"], h["id"]) for h in hits}
    assert ("entity", g["entity"]) in kinds and ("object", g["objects"]["tag"]) in kinds
    assert hits[0]["kind"] == "entity" and set(hits[0]) == {"kind", "id", "label", "detail", "page_number"}
    views = gx.search_nodes(g["version_id"], "section a-a")
    assert ("region", g["regions"]["section_aa"]) in {(h["kind"], h["id"]) for h in views}
    assert any(h["kind"] == "toc_node" for h in gx.search_nodes(g["version_id"], "DWG-100"))
    assert gx.search_nodes(g["version_id"], "  ") == []


def test_neighbourhood_shape_and_filters(data_db):
    from eidos.ui_data import graph_explorer as gx

    g = data_db["graph"]
    sect = g["regions"]["section_aa"]
    nb = gx.node_neighbourhood(g["version_id"], "region", sect, depth=1)
    assert nb["center"] == sect and not nb["truncated"]
    assert set(nb["nodes"][0]) >= {"id", "kind", "depth", "hub", "label", "detail", "page_number", "bbox"}
    assert set(nb["edges"][0]) >= {"id", "rel_type", "family", "src_id", "tgt_id", "tier", "status", "method",
                                   "confidence", "origin"}
    rels = {e["rel_type"] for e in nb["edges"]}
    assert {"REFERENCES_VIEW", "SECTION_CUT_IN", "IN_VIEW", "APPLIES_TO", "CHILD_REGION_OF"} <= rels
    center = next(n for n in nb["nodes"] if n["id"] == sect)
    assert center["label"] == "SECTION A-A" and center["page_number"] == 1
    drawing = gx.node_neighbourhood(g["version_id"], "region", sect, families=["drawing"])
    assert {e["family"] for e in drawing["edges"]} == {"drawing"}
    amb = gx.node_neighbourhood(g["version_id"], "region", sect, tiers=["AMBIGUOUS"])
    assert [e["rel_type"] for e in amb["edges"]] == ["APPLIES_TO"] and len(amb["nodes"]) == 2
    confirmed = gx.node_neighbourhood(g["version_id"], "region", sect, statuses=["confirmed"])
    assert "REFERENCES_VIEW" not in {e["rel_type"] for e in confirmed["edges"]}
    dot = gx.to_dot(nb)
    assert dot.startswith("digraph") and "style=dotted" in dot and "style=dashed" in dot
    fams = gx.edge_families()
    assert "IN_VIEW" in fams["drawing"] and "FRAGMENT_OF_TABLE" in fams["content"]


def test_edge_detail_with_evidence_and_structural_fallback(data_db):
    from eidos.ui_data import graph_explorer as gx

    g = data_db["graph"]
    d = gx.edge_detail(g["edges"]["callout_to_section"])
    assert d["rel_type"] == "REFERENCES_VIEW" and d["status"] == "candidate" and d["origin"] == "stored"
    ev = d["evidence"][0]
    assert ev["page_number"] == 1 and ev["bbox_normalized"]["x0"] == pytest.approx(.3)
    assert d["src"]["label"] == "SEE SECTION A-A" and d["tgt"]["label"] == "SECTION A-A"
    nb = gx.node_neighbourhood(g["version_id"], "region", g["regions"]["detail_1"], depth=1)
    child = next(e for e in nb["edges"] if e["rel_type"] == "CHILD_REGION_OF")
    sd = gx.edge_detail(child["id"])
    assert sd["origin"] == "structural" and {e["evidence_type"] for e in sd["evidence"]} == {"endpoint"}
    assert gx.edge_detail("00000000-0000-0000-0000-000000000000") is None


# ------------------------------------------------------------------------------------- sheet overlay
def test_sheet_tree_links_and_residuals(data_db):
    from eidos.ui_data import sheet

    g = data_db["graph"]
    p1 = g["pages"][1]
    tree = sheet.sheet_tree(p1)
    assert [n["label"] for n in tree] == ["DRAWING AREA"] and tree[0]["role"] == "sheet"
    views = {n["label"]: n for n in tree[0]["children"]}
    assert set(views) == {"PLAN", "SECTION A-A"} and all(v["role"] == "view" for v in views.values())
    det = views["SECTION A-A"]["children"]
    assert [(d["label"], d["role"], d["depth"]) for d in det] == [("DETAIL 1", "detail", 2)]
    flat = sheet.flatten_tree(tree)
    assert [n["depth"] for n in flat] == [0, 1, 1, 2] and "children" not in flat[0]
    links = {a["rel_type"]: a for a in sheet.view_links(p1)}
    assert set(links) == {"REFERENCES_VIEW", "SECTION_CUT_IN"}
    assert links["REFERENCES_VIEW"]["uncertain"] and not links["SECTION_CUT_IN"]["uncertain"]
    assert links["REFERENCES_VIEW"]["same_page"] and links["REFERENCES_VIEW"]["tgt_label"] == "SECTION A-A"
    res = sheet.residuals(p1)
    assert {(r["kind"], r["type"]) for r in res} == {("object", "residual_text"), ("region", "residual_ink")}
    assert sheet.sheet_tree(g["pages"][4]) == [] and sheet.view_links(g["pages"][5]) == []


def test_overlay_renders_view_styles_and_arrows():
    from PIL import Image

    from eidos.ui_data import overlay as ov

    img = Image.new("RGB", (400, 300), "white")
    boxes = [ov.Box("s", {"x0": .02, "y0": .02, "x1": .9, "y1": .9}, "drawing_area", "SHEET", style="sheet"),
             ov.Box("v", {"x0": .1, "y0": .1, "x1": .4, "y1": .4}, "view", "PLAN", style="view"),
             ov.Box("d", {"x0": .5, "y0": .5, "x1": .6, "y1": .6}, "view", "DETAIL", dashed=True, style="detail"),
             ov.Box("r", {"x0": .7, "y0": .1, "x1": .8, "y1": .2}, "residual_ink", "res", style="residual"),
             ov.Box("h", {"x0": .2, "y0": .6, "x1": .3, "y1": .7}, "highlight", "ev", style="highlight")]
    arrows = [ov.Arrow({"x0": .1, "y0": .1, "x1": .2, "y1": .2}, {"x0": .5, "y0": .5, "x1": .6, "y1": .6}, "ref"),
              ov.Arrow({"x0": .3, "y0": .3, "x1": .35, "y1": .35}, None, "→ p.4", uncertain=True)]
    out = ov.render_overlay(img, boxes, arrows=arrows)
    assert out.size == img.size and out.getpixel((390, 97)) != (255, 255, 255)  # off-page arrow at the edge
    plain = ov.render_overlay(img, boxes)
    assert out.tobytes() != plain.tobytes()


# ------------------------------------------------------------------------------------- quality
def test_coverage_heatmap_and_low_coverage(data_db):
    from eidos.ui_data import quality

    g = data_db["graph"]
    vid = g["version_id"]
    assert quality.coverage_stages(vid) == ["coverage", "drawing_extract"]
    assert {"word_coverage", "ink_coverage"} <= set(quality.coverage_metrics(vid))
    df = quality.coverage_heatmap(vid)
    assert list(df.columns) >= ["bin", "first_page", "last_page", "stage", "pages"] and len(df) == 10
    cov = df[df.stage == "coverage"].sort_values("bin")
    assert list(cov.worst_state) == ["partial", "complete", "complete", "failed", "complete"]
    assert cov.iloc[3].metric_mean == pytest.approx(0.3)
    de = df[df.stage == "drawing_extract"]
    assert de.missing.sum() == 4 and de.pages.sum() == 5
    binned = quality.coverage_heatmap(vid, max_columns=2)
    assert binned.attrs["bin_size"] == 3 and set(binned.bin) == {0, 1}
    assert binned[(binned.stage == "coverage") & (binned.bin == 1)].iloc[0].worst_state == "failed"
    low = quality.low_coverage_pages(vid, stage="coverage")
    assert [r["page_number"] for r in low] == [4, 1] and low[0]["state"] == "failed"
    assert [r["page_number"] for r in quality.low_coverage_pages(vid, threshold=0.98, stage="coverage")] == [4, 1, 3]
    assert quality.coverage_heatmap(data_db["version_id"]).empty  # main pack: no coverage rows


def test_review_queue_shape(data_db):
    from eidos.ui_data import quality

    g = data_db["graph"]
    f = quality.review_facets(g["version_id"])
    assert f["open"] >= 1 and "low_coverage" in f["issue_type"]
    rows = quality.review_queue(g["version_id"], "open")
    assert rows[0]["severity"] == "high" and rows[0]["issue_type"] == "low_coverage" and rows[0]["page_number"] == 4
    edge = next((r for r in rows if r["target_kind"] == "edge"), None)
    if edge:  # (another test may have resolved it already)
        assert edge["edge_rel_type"] == "APPLIES_TO" and edge["edge_tier"] == "AMBIGUOUS"
    assert quality.review_queue(g["version_id"], "open", severities=["low"]) == []


# ------------------------------------------------------------------------------------- review writes
@pytest.fixture()
def fresh_graph(data_db):
    from graph_synth import build_graph_version, delete_graph_version

    ids = build_graph_version("ui_write")
    yield ids
    delete_graph_version(ids)


def test_confirm_and_reject_edge_review(fresh_graph):
    from eidos.db.models import GraphEdge, ReviewAction, ReviewItem
    from eidos.db.session import session_scope
    from eidos.graph import add_edge
    from eidos.ui_data import write

    g = fresh_graph
    out = write.resolve_review_item(str(g["review_edge"]), "confirm", comment="checked on sheet", actor="qa")
    assert out["state"] == "resolved" and out["target"]["status"] == "confirmed"
    with session_scope() as s:
        e = s.get(GraphEdge, g["edges"]["note3_applies"])
        assert (e.status, e.method, e.tier) == ("confirmed", "human_review", "AMBIGUOUS")
        assert e.attributes["human_review"]["before"]["status"] == "needs_review"
        item = s.get(ReviewItem, g["review_edge"])
        assert item.state == "resolved" and item.resolution["actor"] == "qa"
        acts = s.query(ReviewAction).filter(ReviewAction.target_id.in_([g["review_edge"], e.id])).all()
        assert {a.target_table for a in acts} == {"review_items", "graph_edges"}
        # a machine re-run of the producing stage never downgrades the human decision
        add_edge(s, version_id=g["version_id"], rel_type="APPLIES_TO", src=("object", g["objects"]["note3"]),
                 tgt=("region", g["regions"]["section_aa"]), stage="other_stage", tier="AMBIGUOUS", confidence=0.2)
        assert s.get(GraphEdge, e.id).status == "confirmed"
    with pytest.raises(ValueError):
        write.resolve_review_item(str(g["review_edge"]), "reject")


def test_reject_and_dismiss(fresh_graph):
    from eidos.db.models import GraphEdge, Page, ReviewItem
    from eidos.db.session import session_scope
    from eidos.ui_data import write

    g = fresh_graph
    write.resolve_review_item(str(g["review_edge"]), "reject")
    out = write.resolve_review_item(str(g["review_low_cov"]), "dismiss", comment="known scan")
    assert out["state"] == "dismissed" and out["target"]["changed"] is False
    with session_scope() as s:
        assert s.get(GraphEdge, g["edges"]["note3_applies"]).status == "rejected"
        assert s.get(ReviewItem, g["review_low_cov"]).state == "dismissed"
        assert s.get(Page, g["pages"][4]) is not None
    with pytest.raises(ValueError):
        write.resolve_review_item(str(g["review_low_cov"]), "bogus")


# ------------------------------------------------------------------------------------- AppTest smoke
def _script(view: str) -> str:
    return f"""
import sys
sys.path.insert(0, {str(UI_DIR)!r})
import streamlit as st
st.set_page_config(layout="wide")
from uikit import widgets
from views import {view}
widgets.inject_css()
widgets.sidebar()
{view}.render()
"""


def _run(view: str, state: dict) -> AppTest:
    at = AppTest.from_string(_script(view), default_timeout=TIMEOUT)
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error, [e.value for e in at.error]
    return at


def _canvas(at, vid) -> dict:
    return at.session_state["kg_canvas"][str(vid)]


def test_graph_tab_incoming_node_builds_canvas(data_db):
    """"Explore in Graph" hands a node over: it lands on the canvas, selected, with its primary links loaded."""
    g = data_db["graph"]
    sec = str(g["regions"]["section_aa"])
    at = _run("graph", {"version_pick": g["version_id"], "gr_node": ("region", sec)})
    c = _canvas(at, g["version_id"])
    assert c["selected"] == ("node", sec) and sec in c["nodes"] and len(c["nodes"]) > 1
    assert c["nodes"][sec]["group"] == "View"
    assert any("SECTION A-A" in (h.proto.body if hasattr(h, "proto") else str(h)) for h in at.get("html"))
    assert any(b.label == "Open page" for b in at.button)


def test_graph_tab_start_from_toc_and_search(data_db):
    g = data_db["graph"]
    at = _run("graph", {"version_pick": g["version_id"]})
    assert any("Empty canvas" in i.value for i in at.info)
    next(b for b in at.button if b.label == "Start from TOC").click().run()
    c = _canvas(at, g["version_id"])
    groups = {n["group"] for n in c["nodes"].values()}
    assert "Pack" in groups and "Section" in groups
    at.text_input(key="kg_q").input("SECTION A-A").run()
    assert at.selectbox(key="kg_pick").options
    next(b for b in at.button if b.label == "Add to canvas").click().run()
    assert not at.exception
    assert _canvas(at, g["version_id"])["selected"][0] == "node"


def test_graph_tab_without_node(data_db):
    at = _run("graph", {"version_pick": data_db["graph"]["version_id"]})
    assert any("Empty canvas" in i.value for i in at.info)


def test_quality_tab_heatmap_and_review_queue(data_db):
    g = data_db["graph"]
    at = _run("quality", {"version_pick": g["version_id"], "q_hm_colour": "Metric"})
    assert at.get("vega_lite_chart")
    assert any(b.label.startswith("Confirm") for b in at.button)
    at = _run("quality", {"version_pick": data_db["version_id"]})  # pack without coverage / review rows


def test_workspace_sheet_views_layer_with_highlight(data_db):
    g = data_db["graph"]
    at = _run("workspace", {"version_pick": g["version_id"], "ws_page_in": 1, "ws_layer": "Sheet views",
                            "ws_highlight": {"page_number": 1, "bbox": {"x0": .3, "y0": .4, "x1": .38, "y1": .43},
                                             "label": "REFERENCES_VIEW"},
                            "ws_zoom": 2.0})
    assert len(at.get("image")) >= 1
    assert any("Highlighted evidence" in c.value for c in at.caption)
    assert any("DETAIL 1" in m.value for m in at.markdown)
