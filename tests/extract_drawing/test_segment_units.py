"""Sheet segmentation as pure functions (rules straight from the seed YAML, synthetic pymupdf sheets)."""

from __future__ import annotations

import pymupdf as fitz
import pytest
import yaml
from sheet_fixtures import A1, A3, STRAY_TEXT, draw_multiview_sheet, draw_raster_copy, page_input

from eidos.extract.readers import analyze_page
from eidos.extract.readers._layout import params
from eidos.extract.segment.fuse import fuse
from eidos.extract.segment.raster import xy_cut
from eidos.extract.segment.signals import Candidate, needs_vlm_layout, parse_vlm_layout
from eidos.registry import SEED_DIR


@pytest.fixture(scope="module")
def rules() -> dict:
    out = {}
    for f in ("extract/drawing.yaml", "extract/graph.yaml"):
        for rs in yaml.safe_load((SEED_DIR / f).read_text())["rulesets"]:
            out[rs["ruleset_key"]] = rs["rules"]
    return out


def _sheet(raster_only: bool = False):
    doc = fitz.open()
    pg = doc.new_page(width=A1[0], height=A1[1])
    draw_multiview_sheet(pg)
    if raster_only:
        d2 = fitz.open()
        p2 = d2.new_page(width=A1[0], height=A1[1])
        draw_raster_copy(p2, pg)
        return d2, p2
    return doc, pg


def _views(a):
    return {z.label: z for z in a.zones if z.kind == "view"}


def test_multiview_sheet_tree_labels_and_bindings(rules):
    _doc, pg = _sheet()
    a = analyze_page(page_input(pg, rules), rules, "drawing")
    v = _views(a)
    assert set(v) == {"GROUND FLOOR PLAN", "TERRACE PLAN", "FRONT ELEVATION", "DETAIL 2", "KEY PLAN",
                      "SECTION A-A", "Panel 1", "FINISHES SCHEDULE", "DETAIL 1"}
    subtypes = {k: z.subtype for k, z in v.items()}
    assert subtypes == {"GROUND FLOOR PLAN": "plan", "TERRACE PLAN": "plan", "FRONT ELEVATION": "elevation",
                        "DETAIL 2": "detail", "KEY PLAN": "key_plan", "SECTION A-A": "section", "Panel 1": "panel",
                        "FINISHES SCHEDULE": "schedule", "DETAIL 1": "detail"}
    # containment tree: everything under the drawing area, DETAIL 2 nested in TERRACE PLAN
    assert v["DETAIL 2"].parent == v["TERRACE PLAN"].key
    assert all(z.parent == "drawing_area" for k, z in v.items() if k != "DETAIL 2")
    da = next(z for z in a.zones if z.kind == "drawing_area")
    assert all(da.bbox[0] <= z.bbox[0] and z.bbox[2] <= da.bbox[2] for z in v.values())  # key plan included
    # labels: ids, scales, underline, status
    assert v["SECTION A-A"].meta["view_id"] == "A-A" and v["SECTION A-A"].meta["cut_id"] == "A"
    assert v["DETAIL 1"].meta["view_id"] == "1" and v["DETAIL 1"].meta["scale"] == "1:20"
    assert v["GROUND FLOOR PLAN"].meta["scale"] == "1:100" and v["GROUND FLOOR PLAN"].meta["underline"]
    assert v["Panel 1"].meta["status"] == "candidate" and v["GROUND FLOOR PLAN"].meta["status"] == "observed"
    # DETAIL 1 has no frame: found by ink clusters, its two pieces joined, the label attached below
    assert "frame" not in v["DETAIL 1"].meta["signals"] and v["DETAIL 1"].meta["signals"]["ink"] == 1.0
    assert v["DETAIL 1"].bbox[1] < 770 and v["DETAIL 1"].bbox[3] > 1180
    assert v["GROUND FLOOR PLAN"].meta["signals"].keys() >= {"frame", "ink", "label"}
    # drawing_view objects
    dv = {i.title: i for i in a.items if i.object_type == "drawing_view"}
    assert dv["SECTION A-A"].structured["view_id"] == "A-A" and dv["Panel 1"].meta["status"] == "candidate"
    # callouts
    co = {(i.subtype, i.text) for i in a.items if i.object_type == "callout"}
    assert {("section_cut", "A"), ("view_ref", "SEE DETAIL 1"), ("view_ref", "1"), ("note_ref", "AS PER NOTE 3")} <= co
    # same-sheet bindings
    edges = {(e.rel_type, e.tier) for e in a.edges}
    assert {("HAS_VIEW", "EXTRACTED"), ("CHILD_VIEW_OF", "EXTRACTED"), ("IN_VIEW", "EXTRACTED"),
            ("APPLIES_TO", "EXTRACTED"), ("REFERENCES_NOTE", "EXTRACTED"), ("SECTION_CUT_IN", "INFERRED"),
            ("LOCATES", "INFERRED")} <= edges
    cut = next(e for e in a.edges if e.rel_type == "SECTION_CUT_IN")
    assert cut.src == ("zone", v["SECTION A-A"].key) and cut.tgt == ("zone", v["GROUND FLOOR PLAN"].key)
    note = next(e for e in a.edges if e.rel_type == "REFERENCES_NOTE")
    assert note.tgt[1].structured["number"] == "3"
    fcu = next(e for e in a.edges if e.rel_type == "IN_VIEW" and e.src[1].title == "FCU-101")
    assert fcu.tgt == ("zone", v["GROUND FLOOR PLAN"].key)
    applies = [e for e in a.edges if e.rel_type == "APPLIES_TO"]
    assert len(applies) == 4 * len(v) and all(e.attributes == {"scope": "sheet"} for e in applies)
    # accounting: every word in exactly one leaf zone (the stray line is residual), ink well below the threshold
    m = a.coverage["metrics"]
    assert m["word_coverage"] == 1.0 and m["residual_words"] == len(STRAY_TEXT.split())
    thr = params(rules["sheet_segmentation"])["residual_ink_review_share"]
    assert m["residual_ink_share"] < thr and m["ink_coverage"] > 0.98 and not a.coverage["review"]
    res = [i for i in a.items if i.object_type == "residual_text"]
    assert len(res) == 1 and res[0].text == STRAY_TEXT
    assert sum(a.coverage["by_zone_words"].values()) + m["residual_words"] == m["n_words"]


def test_image_only_sheet_uses_the_raster_path(rules):
    _doc, pg = _sheet(raster_only=True)
    pi = page_input(pg, rules)
    assert not pi.words and not pi.rects
    a = analyze_page(pi, rules, "drawing")
    v = [z for z in a.zones if z.kind == "view"]
    assert len(v) >= 8 and all(z.meta["signals"] == {"ink": 1.0} and z.meta["status"] == "candidate" for z in v)
    m = a.coverage["metrics"]
    assert m["word_coverage"] == 1.0 and m["n_words"] == 0
    assert 0.0 <= m["residual_ink_share"] < 0.2 and m["ink_coverage"] == pytest.approx(1 - m["residual_ink_share"])
    # the big framed views are found without a text or vector layer
    big = [z for z in v if (z.bbox[2] - z.bbox[0]) > 400 and (z.bbox[3] - z.bbox[1]) > 400]
    assert len(big) >= 4


def test_labels_split_one_ink_cluster(rules):
    """Two unframed sketches closer than the XY-cut gutter, each with its label: one cluster, two views."""
    doc = fitz.open()
    pg = doc.new_page(width=A3[0], height=A3[1])
    for x in (100, 300):
        pg.draw_polyline([(x, 200), (x + 150, 200), (x + 150, 350), (x, 200)], width=1.0)
        pg.draw_line((x, 360), (x + 200, 360), width=0.6)  # dimension lines bridge the gap
    pg.insert_text((140, 385), "SECTION B-B", fontsize=9)
    pg.insert_text((340, 385), "SECTION C-C", fontsize=9)
    a = analyze_page(page_input(pg, rules), rules, "drawing")
    v = _views(a)
    assert {"SECTION B-B", "SECTION C-C"} <= set(v)
    assert v["SECTION B-B"].bbox[2] <= v["SECTION C-C"].bbox[0] + 1
    assert "split" in v["SECTION B-B"].meta["attach"]


def test_xy_cut_and_vlm_layout_fusion(rules):
    boxes = [(0, 0, 10, 10), (12, 0, 20, 10), (60, 0, 70, 10), (0, 50, 10, 60)]
    assert xy_cut(boxes, 20, 20) == [[0, 1], [2], [3]]
    p = {**params(rules["view_labels"]), **params(rules["sheet_segmentation"])}
    W, H = A3
    data = {"panels": [{"bbox": [100, 100, 500, 500], "label": "DETAIL 7"}, {"bbox": [600, 100, 900, 400],
                                                                         "label": None}, {"bbox": "bad"}]}
    vc = parse_vlm_layout(data, W, H, 1000)
    assert [c.label_text for c in vc] == ["DETAIL 7", None]
    assert vc[0].bbox == pytest.approx((119.1, 84.2, 595.5, 421.0))
    ink = Candidate((122, 86, 590, 418), {"ink": 1.0})
    panels = fuse([ink, *vc], [], p, W, H, (0, 0, W, H))
    assert len(panels) == 2
    agreed = next(pn for pn in panels if "ink" in pn.signals)
    assert agreed.signals.keys() == {"ink", "vlm"} and agreed.name == "DETAIL 7" and agreed.score > 0.6
    lone = next(pn for pn in panels if "ink" not in pn.signals)
    assert lone.name == "Panel 1" and lone.status == "candidate"
    on = {"vlm_layout": {"enabled": True, "min_ink_coverage": 0.85, "disagreement": 0.5}}
    assert not needs_vlm_layout(3, 3, 0.95, p)  # off by default
    assert needs_vlm_layout(3, 3, 0.5, on) and needs_vlm_layout(1, 6, 0.95, on) and not needs_vlm_layout(3, 3, 0.95, on)


def test_unframed_views_with_repeated_titles_are_split(rules):
    """Views separated only by whitespace, titled below; the titles repeat across the drawing set, so triage
    lists them as boilerplate. Every titled view must still become its own view."""
    from sheet_fixtures import UNFRAMED_BOILERPLATE, UNFRAMED_VIEWS, draw_unframed_views_sheet

    doc = fitz.open()
    pg = doc.new_page(width=A1[0], height=A1[1])
    draw_unframed_views_sheet(pg)
    pi = page_input(pg, rules)
    pi.boilerplate = list(UNFRAMED_BOILERPLATE)
    a = analyze_page(pi, rules, "drawing")
    v = _views(a)
    assert set(UNFRAMED_VIEWS) <= set(v), sorted(v)
    for name, (x0, y0, x1, y1) in UNFRAMED_VIEWS.items():  # each view holds its own drawing, not its neighbours'
        b, dx, dy = v[name].bbox, 0.12 * (x1 - x0), 0.12 * (y1 - y0)  # small details are drawn 10% inset
        assert b[0] <= x0 + dx and b[2] >= x1 - dx and b[1] <= y0 + dy and b[3] >= y1 - dy, (name, b)
        others = [o for n, o in UNFRAMED_VIEWS.items() if n != name]
        assert not any(b[0] < (o[0] + o[2]) / 2 < b[2] and b[1] < (o[1] + o[3]) / 2 < b[3] for o in others), name
    assert v["SECTION X-X (TYP)"].subtype == "section" and v["SECTION X-X (TYP)"].meta["view_id"] == "X-X"
    assert v["R/F DETAIL FOR PILE CAP"].subtype == "detail"
    assert v["PILE LAYOUT FOR CRUDE OIL TANKS"].subtype == "plan"
    bp = [z for z in a.zones if z.kind == "boilerplate"]
    assert not bp or not any("NOTES" in ln or "SECTION" in ln for ln in bp[0].meta["lines"])  # titles stay free
    assert any(z.kind == "notes" for z in a.zones)
