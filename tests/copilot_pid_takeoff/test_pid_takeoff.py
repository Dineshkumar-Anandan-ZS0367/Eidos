"""P&ID take-off (eidos.copilot.pid_takeoff) on synthetic vector drawings."""

from __future__ import annotations

import math
from pathlib import Path

import yaml

from eidos.copilot import pid_takeoff as T
from eidos.copilot.contracts import EngineeringRequirementModel, QueryPlan

ROOT = Path(__file__).resolve().parents[2]
P = T.P


def line(a, b):
    return {"segs": [("l", [P(*a), P(*b)])]}


def bezier_circle(cx, cy, r):
    k = 0.5523 * r
    pts = [((cx + r, cy), (cx + r, cy + k), (cx + k, cy + r), (cx, cy + r)),
           ((cx, cy + r), (cx - k, cy + r), (cx - r, cy + k), (cx - r, cy)),
           ((cx - r, cy), (cx - r, cy - k), (cx - k, cy - r), (cx, cy - r)),
           ((cx, cy - r), (cx + k, cy - r), (cx + r, cy - k), (cx + r, cy))]
    return {"segs": [("c", [P(*q) for q in seg]) for seg in pts]}


def polygon_circle(cx, cy, r, n=20, stem=None):
    segs = []
    for i in range(n):
        a, b = 2 * math.pi * i / n, 2 * math.pi * (i + 1) / n
        segs.append(("l", [P(cx + r * math.cos(a), cy + r * math.sin(a)), P(cx + r * math.cos(b), cy + r * math.sin(b))]))
    if stem:
        segs.append(("l", [P(*stem[0]), P(*stem[1])]))
    return {"segs": segs}


def vlabel(x0, y0, n=12):
    """A vertical label: n rotated characters (8.5 pt across, 4.5 pt along), one every 6.5 pt."""
    out = []
    for i in range(n):
        y = y0 + i * 6.5
        out.append({"segs": [("l", [P(x0, y), P(x0 + 8.5, y)]), ("l", [P(x0, y), P(x0, y + 4.5)])]})
    return out


def hlabel(x0, y0, n=12):
    out = []
    for i in range(n):
        x = x0 + i * 6.5
        out.append({"segs": [("l", [P(x, y0), P(x, y0 + 8.5)]), ("l", [P(x, y0), P(x + 4.5, y0)])]})
    return out


def scene():
    """A vertical pipe at x=100 interrupted at a figure-8 blind (y=100), a continuous pipe passing at x=70, and
    one vertical label beside each pipe."""
    paths = [line((100, 0), (100, 90)), line((100, 110), (100, 300)), line((70, 0), (70, 300)),
             bezier_circle(85.5, 100, 3.5), bezier_circle(78.5, 100, 3.5)]
    paths += vlabel(88, 150)  # beside the x=100 pipe (offset ~7.75)
    paths += vlabel(57, 150)  # beside the x=70 pipe
    return paths


def req(item="SB (FIG 8) FLANGE", size="2", cls="A1A", rating="150#", **kw):
    base = {"id": "r1", "workbook_id": "00000000-0000-0000-0000-000000000001", "sheet_name": "COT", "source_row": 303,
            "source_cells": {}, "discipline": "piping", "item_code": "10.3", "description_raw": item,
            "description_normalized": None, "unit_raw": "NOS", "unit_normalized": "nos",
            "dimension": {"kind": "revision", "label": "R-0", "column": "AQ"},
            "attributes": {"item": item, "size_inch": size, "pipe_class": cls, "rating": rating},
            "target": {"cell": "AQ303", "writable": True}}
    return EngineeringRequirementModel(**{**base, **kw})


def plan(intent="count"):
    return QueryPlan(requirement_id="r1", plan_key="k", intent=intent, normalized_description="x", sub_questions=[],
                     expected_fields=["count"], strategy=["lexical"])


def test_seed_matches_code_defaults():
    d = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "pid_takeoff.yaml").read_text())
    latest = max(d["rulesets"], key=lambda r: r["version"])
    assert latest["ruleset_key"] == T.RULESET_KEY and latest["rules"][0]["then"] == T.DEFAULTS


def test_circles_drawn_with_curves_or_as_polygons_with_a_stem():
    g = T.PageGeom([bezier_circle(50, 50, 3.5), polygon_circle(150, 50, 3.5, stem=((153.5, 50), (160, 50)))], 400, 400)
    found = sorted((round(c.x), round(d, 1)) for c, d in g._circles)
    assert found == [(50, 7.0), (150, 7.0)]


def test_figure8_blind_drawn_twice_counts_once_and_a_spacer_needs_a_stem():
    paths = [bezier_circle(50, 50, 3.5), bezier_circle(57, 50, 3.5), bezier_circle(50, 50, 3.5),  # a duplicate
             bezier_circle(57, 50, 3.5),
             polygon_circle(150, 50, 3.5, stem=((153.5, 50), (160, 50))),  # spacer
             bezier_circle(250, 50, 3.5)]  # a lone circle without a stem: not a spacer
    g = T.PageGeom(paths, 400, 400)
    assert len(g.blinds) == 1 and [round(s["c"].x) for s in g.spacers] == [150]


def test_the_symbol_belongs_to_the_pipe_it_interrupts_not_the_nearer_one_passing_by():
    g = T.PageGeom(scene(), 400, 400)
    sym = g.blinds[0]
    assert [round(ch[1]) for ch in g.own_pipes(sym)] == [100]
    cands = g.label_candidates(sym)
    assert cands and cands[0][0] == "v" and cands[0][1].x0 >= 87 and cands[0][2] == 0  # the label beside x=100


def arrowhead(x, y):
    return {"segs": [("l", [P(x, y), P(x - 3, y - 2)]), ("l", [P(x - 3, y - 2), P(x - 2, y - 4)]),
                     ("l", [P(x - 2, y - 4), P(x, y)])], "fill": True}


def test_a_leader_attaches_a_label_to_the_pipe_it_points_at():
    paths = [line((140, 100), (140, 200)), *hlabel(10, 50), line((90, 54), (140, 120)), arrowhead(140, 120)]
    g = T.PageGeom(paths, 400, 400)
    box, tip = g._label_leader(("v", 140.0, 100.0, 200.0))
    assert box is not None and box.x0 == 10 and round(tip.y) == 120
    assert g._label_along(("v", 140.0, 100.0, 200.0)) is None


def test_a_diagonal_without_an_arrowhead_is_not_a_leader():
    """The arms of a drain funnel ("Y") end next to a label but are not leaders."""
    paths = [line((140, 100), (140, 200)), *hlabel(10, 50), line((90, 54), (140, 120))]
    g = T.PageGeom(paths, 400, 400)
    assert g.leaders == [] and g._label_leader(("v", 140.0, 100.0, 200.0))[0] is None


def test_line_numbers_are_parsed_from_imperfect_transcriptions():
    cfg = T.DEFAULTS
    assert T.parse_line_number('2"-BD-020-1601-A1A', cfg)["size"] == 2.0
    assert T.parse_line_number("2''-P-020-1649-A1A", cfg)["class"] == "A1A"
    assert T.parse_line_number('-2"-P-020-\n1648-A1A', cfg)["number"] == "1648"  # a label wrapped on two lines
    assert T.parse_line_number('8"-P-020-1901-A1A7', cfg)["class"] == "A1A"     # a revision mark next to it
    assert T.parse_line_number('3/4"-P-020-2016-A1A', cfg)["size"] == 0.75
    assert T.parse_line_number("NOTE-4", cfg) is None
    assert T.size_value("1 1/2") == 1.5


def test_row_items_map_to_symbols_by_configured_words():
    assert T.symbol_of(req("SB (FIG 8) FLANGE"), T.DEFAULTS) == "figure8"
    assert T.symbol_of(req("SPCR & BLIND"), T.DEFAULTS) == "spacer"
    assert T.symbol_of(req("GASKET"), T.DEFAULTS) is None


def _index(monkeypatch, symbols, ratings=None, units=None):
    monkeypatch.setattr(T, "load_index", lambda v, cfg: symbols)
    monkeypatch.setattr(T, "_ratings_for", lambda r, v, cfg: ratings if ratings is not None else {"A1A": 150})
    monkeypatch.setattr(T, "scope_units", lambda r: units)


def sym(kind, size, cls="A1A", unit="020", hops=0, page=7383):
    return {"kind": kind, "page_number": page, "page_id": "p", "bbox": {"x0": 0.1, "y0": 0.1, "x1": 0.11, "y1": 0.11},
            "hops": hops, "label": {"size": size, "class": cls, "unit": unit,
                                    "line_number": f'{size}"-P-{unit}-1601-{cls}'}}


def test_a_row_counts_its_own_symbols_by_kind_size_class_and_unit(monkeypatch):
    _index(monkeypatch, [sym("figure8", 2.0), sym("figure8", 2.0), sym("figure8", 1.0), sym("spacer", 2.0),
                         sym("figure8", 2.0, cls="A3K"), sym("figure8", 2.0, unit="010"),
                         {"kind": "figure8", "page_number": 1, "label": None}], units=["020"])
    t = T.takeoff_for(req(), plan(), ["v1"])
    assert len(t.counted) == 2 and any("no readable line number" in m for m in t.review)
    adj, ev = T.to_adjudication(req(), t, ["v1"])
    assert sum(c["value"] for c in adj.candidates) == 2
    assert [c["kind"] for c in adj.conflicts] == ["pid_review"]  # figure-8 counts always go to review
    assert {e.retrieval_method for e in ev} == {"pid_takeoff"} and ev[0].bbox


def test_the_pms_rating_of_the_class_decides_150_vs_300_rows(monkeypatch):
    _index(monkeypatch, [sym("spacer", 30.0)])
    assert len(T.takeoff_for(req("SPCR & BLIND", "30", rating="150#"), plan(), ["v1"]).counted) == 1
    t300 = T.takeoff_for(req("SPCR & BLIND", "30", rating="300#"), plan(), ["v1"])
    assert not t300.counted and "300#" in t300.skipped
    _index(monkeypatch, [sym("spacer", 30.0)], ratings={})  # no PMS: counted, rating flagged for review
    t = T.takeoff_for(req("SPCR & BLIND", "30"), plan(), ["v1"])
    assert len(t.counted) == 1 and any("not verified" in m for m in t.review)


def test_labels_found_far_away_are_a_review_conflict_and_absence_is_never_zero(monkeypatch):
    _index(monkeypatch, [sym("figure8", 2.0, hops=3)])
    t = T.takeoff_for(req(), plan(), ["v1"])
    adj, _ = T.to_adjudication(req(), t, ["v1"])
    assert adj.conflicts and adj.conflicts[0]["kind"] == "pid_review"
    _index(monkeypatch, [])
    none = T.takeoff_for(req(), plan(), ["v1"])
    assert none.counted == [] and none.skipped and T.to_adjudication(req(), none, ["v1"]) is None


def test_no_index_means_not_applied_and_other_items_are_left_alone(monkeypatch):
    monkeypatch.setattr(T, "load_index", lambda v, cfg: None)
    t = T.takeoff_for(req(), plan(), ["v1"])
    assert t.counted == [] and "not built" in t.skipped
    assert T.takeoff_for(req("GASKET"), plan(), ["v1"]) is None
    assert T.takeoff_for(req(), plan("length"), ["v1"]) is None


def test_index_page_reads_each_symbols_own_label(monkeypatch):
    monkeypatch.setattr(T, "page_paths", lambda v, p: (scene(), 400, 400, "page-1"))
    rec = T.index_page("v1", 7383, T.DEFAULTS, reader=lambda orient, box: '2"-BD-020-1601-A1A' if box.x0 > 85
                       else '1"-BD-020-1616-A1A')
    s = rec["symbols"][0]
    assert rec["counts"] == {"figure8": 1, "spacer": 0} and s["label"]["size"] == 2.0 and s["hops"] == 0


def test_cache_keys_fit_the_64_character_key_column():
    assert len(T._page_key("38ef30e8-9839-44bf-90df-b5f2e2d86748", 7383, T.DEFAULTS)) <= 64
    assert len(T._index_key("38ef30e8-9839-44bf-90df-b5f2e2d86748", T.DEFAULTS)) <= 64
    assert T._page_key("v", 1, T.DEFAULTS) != T._page_key("v", 2, T.DEFAULTS)


def test_spacer_counts_are_not_flagged_when_spacers_are_validated(monkeypatch):
    _index(monkeypatch, [sym("spacer", 30.0)])
    t = T.takeoff_for(req("SPCR & BLIND", "30"), plan(), ["v1"])
    adj, _ = T.to_adjudication(req("SPCR & BLIND", "30"), t, ["v1"])
    assert len(adj.candidates) == 1 and not adj.conflicts


def test_a_label_listing_several_lines_counts_each_symbol_once_per_line(monkeypatch):
    s = sym("figure8", 4.0)
    s["label"].update(lines=4, numbers=["1128", "1129", "1130", "1131"])
    _index(monkeypatch, [s])
    t = T.takeoff_for(req(size="4"), plan(), ["v1"])
    adj, ev = T.to_adjudication(req(size="4"), t, ["v1"])
    assert sum(c["value"] for c in adj.candidates) == 4 and ev[0].extracted["lines"] == 4
    assert any("several lines" in m for m in t.review)


def test_detail_sketch_symbols_at_another_scale_are_not_counted():
    paths = [bezier_circle(50, 50, 3.5), bezier_circle(57, 50, 3.5), bezier_circle(150, 50, 3.5),
             bezier_circle(157, 50, 3.5), bezier_circle(250, 50, 1.6), bezier_circle(253.2, 50, 1.6)]  # small sketch
    g = T.PageGeom(paths, 400, 400)
    assert sorted(round(b["c"].x) for b in g.blinds) == [54, 154]


def test_parse_line_number_lists_and_stray_marks():
    lab = T.parse_line_number('4"-P-020-1128/1129/1130/1131-A1A', T.DEFAULTS)
    assert lab["size"] == 4.0 and lab["lines"] == 4 and lab["numbers"][-1] == "1131"
    assert T.parse_line_number('2"}-P-020-1116-A1A', T.DEFAULTS)["size"] == 2.0
    assert T.parse_line_number('1 1/2"-BD-020-1601-A1A', T.DEFAULTS)["size"] == 1.5


def test_an_arrowhead_drawn_as_hatching_strokes_marks_a_leader():
    hatch = [line((140, 120), (136, 118 + i * 0.5)) for i in range(4)]  # short strokes from the tip
    paths = [line((140, 100), (140, 200)), *hlabel(10, 50), line((90, 54), (140, 120)), *hatch]
    g = T.PageGeom(paths, 400, 400)
    assert g._label_leader(("v", 140.0, 100.0, 200.0))[0] is not None


def test_a_zigzag_break_leader_attaches_its_label():
    """Siphon-drain labels on tank sheets point at their pipe with a zig-zag 'break' leader ending in an arrow."""
    zig = [line((90, 54), (105, 58)), line((105, 58), (100, 64)), line((100, 64), (140, 120))]
    paths = [line((140, 100), (140, 200)), *hlabel(10, 50), *zig, arrowhead(140, 120)]
    g = T.PageGeom(paths, 400, 400)
    box, _tip = g._label_leader(("v", 140.0, 100.0, 200.0))
    assert box is not None and box.x0 == 10


def test_backslash_separated_line_numbers_are_a_list():
    lab = T.parse_line_number(r'4"-P-020-1245\1246\1247\1248-A1A', T.DEFAULTS)
    assert lab["lines"] == 4 and lab["size"] == 4.0


def outline_eight(cx, cy, r=1.5, filled=True, n=12):
    """A figure-8 drawn as ONE outline (two lobes stacked vertically) with the lower lobe filled by strips."""
    segs = []
    for oy in (-r, r):
        for i in range(n):
            a, b = 2 * math.pi * i / n, 2 * math.pi * (i + 1) / n
            segs.append(("l", [P(cx + r * math.cos(a), cy + oy + r * math.sin(a)),
                               P(cx + r * math.cos(b), cy + oy + r * math.sin(b))]))
    out = [{"segs": segs}]
    if filled:
        out += [{"segs": [("l", [P(cx - 0.8, cy + r + dy), P(cx + 0.8, cy + r + dy)])], "fill": True}
                for dy in (-0.6, 0.0, 0.6)]
    return out


def test_a_figure8_drawn_as_one_filled_eight_outline_is_a_blind_but_a_digit_eight_is_not():
    g = T.PageGeom(outline_eight(100, 100), 400, 400)
    assert [(round(b["c"].x), round(b["c"].y), b["style"]) for b in g.blinds] == [(100, 100, "outline")]
    assert T.PageGeom(outline_eight(100, 100, filled=False), 400, 400).blinds == []


def test_sheets_lettered_smaller_are_read_at_their_own_scale():
    small = [{"segs": [("l", [P(x, 50), P(x, 54)]), ("l", [P(x, 50), P(x + 2.2, 50)])]} for x in
             [10 + i * 3.3 for i in range(14)]]
    g = T.PageGeom(small, 1191, 842)
    assert abs(g.scale - 4.0 / 7.8) < 0.01 and len(g.text_runs) == 1
    assert T.PageGeom(hlabel(10, 50), 400, 400).scale == 1.0  # lettering in text_height: unchanged


def test_reference_labels_and_table_cells_are_parsed():
    assert T.parse_reference("LINE SIZE ⑤", T.DEFAULTS) == "LINE SIZE 5"
    assert T.parse_reference("line size (5)", T.DEFAULTS) == "LINE SIZE 5"
    assert T.parse_reference('3"-OWS-020-1305-A93A', T.DEFAULTS) is None
    cell = 'LINE SIZE ⑤\n3"-OWS-020-1305-A93A'
    assert T.parse_line_number(T._after_reference(cell, T.DEFAULTS), T.DEFAULTS)["size"] == 3.0


def test_a_reference_label_on_the_own_pipe_resolves_through_the_sheets_table(monkeypatch):
    """A blind on a valve stem above its pipe; the pipe says only "LINE SIZE (5)"; the table below the drawing has
    that reference above the full line number."""
    paths = [line((0, 100), (195, 100)), line((205, 100), (400, 100)), *outline_eight(200, 92)]
    paths += hlabel(120, 85, n=9)  # "LINE SIZE (5)" along the pipe
    paths += [line((290, 275), (290, 312)), line((400, 275), (400, 312))]  # table cell borders
    paths += hlabel(300, 280, n=9) + hlabel(300, 295, n=14)  # header above value
    monkeypatch.setattr(T, "page_paths", lambda v, p: (paths, 420, 420, "page-1"))

    def reader(orient, box):
        if box.y0 >= 270:
            return 'LINE SIZE ⑤\n3"-OWS-020-1305-A93A'
        return "LINE SIZE ⑤" if box.x0 >= 110 and box.y1 <= 100 else ""

    rec = T.index_page("v1", 1000, T.DEFAULTS, reader=reader)
    s = rec["symbols"][0]
    assert s["kind"] == "figure8" and s["reference"] == "LINE SIZE 5"
    assert s["label"]["line_number"] == '3"-OWS-020-1305-A93A' and s["label"]["class"] == "A93A"
