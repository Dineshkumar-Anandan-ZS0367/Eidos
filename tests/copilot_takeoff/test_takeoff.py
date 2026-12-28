"""Plan take-off: tagged plan symbols counted from the sheet's own legend (eidos.copilot.takeoff)."""

from __future__ import annotations

from pathlib import Path

import yaml

from eidos.copilot import takeoff as T
from eidos.copilot.contracts import EngineeringRequirementModel, QueryPlan

ROOT = Path(__file__).resolve().parents[2]
CFG = dict(T.DEFAULTS)


def page(tokens: list[str]) -> dict:
    """Words laid out left to right (positions only matter for the evidence boxes)."""
    return {"page_w": 1000, "page_h": 700, "words": [[10 * i, 10, 10 * i + 8, 18, t] for i, t in enumerate(tokens)]}


LEGEND = "LEGEND :- ALD - ALUMINIUM DOOR SD - STEEL DOOR WD - WOODEN DOOR PD - PVC DOOR = 200 THK AAC BLOCK WALL"


def sheet(building: str, drawing: str, tags: str = "PD PD WD PD SD PD ALD") -> list[str]:
    return f"GROUND FLOOR PLAN {building} {LEGEND} {tags} {drawing}".split()


GATE = sheet("GATE HOUSE", "B224-020-81-41- C 02161")


def req(desc="PVC doors (Sintex or equivalent)", label="GATE HOUSE", kind="location", **kw):
    base = {"id": "r1", "workbook_id": "wb", "sheet_name": "General Civil", "source_row": 103, "source_cells": {},
            "discipline": None, "item_code": None, "description_raw": desc, "description_normalized": None,
            "unit_raw": "Nos.", "unit_normalized": "nos", "dimension": {"kind": kind, "label": label, "column": "O"},
            "target": {"cell": "O103", "writable": True}}
    return EngineeringRequirementModel(**{**base, **kw})


def plan(**kw):
    base = {"requirement_id": "r1", "plan_key": "k", "intent": "count", "normalized_description": "x",
            "sub_questions": [], "expected_fields": ["count"], "strategy": ["lexical"]}
    return QueryPlan(**{**base, **kw})


def test_seed_matches_code_defaults():
    d = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "takeoff.yaml").read_text())
    latest = max(d["rulesets"], key=lambda r: r["version"])
    assert latest["ruleset_key"] == T.RULESET_KEY and latest["rules"][0]["then"] == T.DEFAULTS


def test_legend_entries_end_at_the_next_entry_a_tag_or_a_symbol():
    lg = T.legend_entries(GATE, CFG)
    assert lg == {"ALD": "ALUMINIUM DOOR", "SD": "STEEL DOOR", "WD": "WOODEN DOOR", "PD": "PVC DOOR"}
    # tags printed straight after the legend end the last description (real Substation sheet)
    sub = ["ALD", "-", "ALUMINIUM", "DOOR", "WD", "-", "WOODEN", "DOOR", "PD", "-", "PVC", "DOOR", "ALD", "ALD", "ALD"]
    assert T.legend_entries(sub, CFG)["PD"] == "PVC DOOR"


def test_tags_exclude_the_legend_line_and_carry_their_position():
    e = T.page_entry(page(GATE), CFG, 3259, "p1")
    assert len(e.tags["PD"]) == 4 and len(e.tags["WD"]) == 1 and e.drawing == "B224-020-81-41-02161"
    assert all(0 < b["x0"] < 1 and 0 < b["y0"] < 1 for b in e.tags["PD"])
    assert T.page_entry(page(["PD", "-", "PVC", "DOOR", "PD"]), CFG, 1) is None  # one entry is no legend


def test_row_matches_only_legend_items_named_by_its_own_words():
    lg = T.legend_entries(GATE, CFG)
    assert T.matching_codes("PVC doors (Sintex or equivalent)", lg, CFG) == ["PD"]
    assert T.matching_codes("Wooden flush doors 35 mm", lg, CFG) == ["WD"]
    assert T.matching_codes("Doors", lg, CFG) == []                     # a generic word matches no single item
    assert T.matching_codes("Rolling shutter", lg, CFG) == []


def test_takeoff_counts_the_location_plan_once_per_drawing():
    idx = T.LegendIndex("v1", [T.page_entry(page(GATE), CFG, 3259, "p1"),
                               T.page_entry(page(GATE), CFG, 9001, "p2"),    # the same drawing printed again
                               T.page_entry(page(sheet("FIRE STATION", "B224-020-81-41- F 12121")), CFG, 3256,
                                            "p3")])
    t = T.takeoff(req(), plan(location_constraints={"label": "GATE HOUSE"}), [idx], CFG)
    assert len(t.counted) == 4 and t.pages == [3259] and t.codes == ["PD"]
    adj, ev = T.to_adjudication(req(), t, ["v1"])
    assert sum(c["value"] for c in adj.candidates) == 4 and not adj.conflicts
    assert {e.retrieval_method for e in ev} == {"plan_takeoff"} and ev[0].page_number == 3259 and ev[0].bbox
    other = T.takeoff(req(label="CONTROL BLDG"), plan(), [idx], CFG)
    assert other.counted == [] and other.skipped


def test_two_drawings_of_one_location_are_flagged_for_review():
    a = T.page_entry(page(GATE), CFG, 3259, "p1")
    b = T.page_entry(page(sheet("GATE HOUSE", "B224-020-81-41- D 02171")), CFG, 3270, "p2")
    t = T.takeoff(req(), plan(), [T.LegendIndex("v1", [a, b])], CFG)
    adj, _ = T.to_adjudication(req(), t, ["v1"])
    assert len(t.counted) == 8 and adj.conflicts and adj.conflicts[0]["kind"] == "several_drawings"


def test_takeoff_applies_to_location_count_rows_only(monkeypatch):
    monkeypatch.setattr(T, "legend_index", lambda v: T.LegendIndex(v, []))
    assert T.takeoff_for(req(kind="area", label="COT Area"), plan(), ["v1"]) is None
    assert T.takeoff_for(req(), plan(intent="area"), ["v1"]) is None
    assert T.takeoff_for(req(), plan(), ["v1"]) is not None


def test_two_rows_matching_the_same_legend_code_become_a_conflict():
    """'Pressed steel door' and 'pressed steel hollow flush door' both match 'SD - STEEL DOOR'."""
    idx = T.LegendIndex("v1", [T.page_entry(page(GATE), CFG, 3259, "p1")])
    steel = req(desc="Providing and fixing Pressed Steel door inclusive of vision panel")
    flush = req(desc="Providing and fixing pressed steel hollow metal flush doors 40 mm thick", source_row=98,
                item_code="9.3")
    pvc = req(desc="PVC doors (Sintex or equivalent)", source_row=103, item_code="9.5")
    t = T.takeoff(steel, plan(), [idx], CFG)
    assert t.codes == ["SD"] and len(t.counted) == 1
    t.shared = T.shared_rows(steel, t, [idx], CFG, sibs=[flush, pvc])
    assert t.shared == [{"row": 98, "item": "9.3", "codes": ["SD"]}]  # the PVC door row shares nothing
    adj, _ = T.to_adjudication(steel, t, ["v1"])
    assert adj.conflicts[0]["kind"] == "shared_tags" and adj.conflicts[0]["row"] == 98


class _FakeVision:
    model_name = "fake-vlm"

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def chat(self, messages, **kw):
        self.calls.append(messages)
        d = self.replies.pop(0) if self.replies else {"count": 0, "boxes": [], "visible": True}
        return type("R", (), {"parsed": d, "content": ""})()


def test_untagged_fixtures_are_counted_by_vision_on_crops_and_always_reviewed(monkeypatch):
    """A water closet is drawn, not tagged: the vision count runs on crops around the location plan's toilet labels;
    each counted symbol must be located (a box per count), boxes map back to page fractions, and the value is a
    review case - never auto-accepted."""
    from eidos.copilot import caches

    monkeypatch.setattr(T, "plan_pages", lambda v, cfg: [(3259, "p-3259", {"PLAN", "HOUSE", "GATE", "TOILET"}, "D-1"),
                                                         (955, "p-955", {"PLAN", "GATE", "HOUSE"}, "D-2")])
    monkeypatch.setattr(T, "fixture_crops", lambda v, pn, vc: [{"x0": 0.2, "y0": 0.6, "x1": 0.4, "y1": 0.8}])
    store: dict = {}
    monkeypatch.setattr(caches, "get_plan", lambda k: store.get(k))
    monkeypatch.setattr(caches, "put_plan", lambda k, v, *a, **kw: store.__setitem__(k, v))
    cfg = dict(T.DEFAULTS)
    r = req(desc="European type water closet of 'Hindustan Sanitaryware' or equivalent")
    assert T.vision_item(r, cfg) == "European type water closet"
    assert T.vision_item(req(desc="PVC doors"), cfg) is None
    fake = _FakeVision([{"count": 2, "visible": True, "symbol": "bowl + cistern",
                         "boxes": [{"x0": 0.5, "y0": 0.5, "x1": 0.6, "y1": 0.6}, {"x0": 0.1, "y0": 0.1, "x1": 0.2, "y1": 0.2}]}])
    t = T.vision_count(r, plan(), ["v1"], cfg, client=fake, loader=lambda *a: b"png")
    assert len(t.counted) == 2 and t.pages == [3259] and len(fake.calls) == 1  # only the page that shows toilets
    assert t.counted[0]["bbox"] == {"x0": 0.3, "y0": 0.7, "x1": 0.32, "y1": 0.72}
    adj, ev = T.to_adjudication(r, t, ["v1"])
    assert adj.candidates[0]["review"] and ev[0].retrieval_method == "plan_vision_count"
    # a count without a box per symbol is not taken
    fake2 = _FakeVision([{"count": 3, "visible": True, "boxes": [{"x0": 0.5, "y0": 0.5, "x1": 0.6, "y1": 0.6}]}])
    t2 = T.vision_count(req(desc="Flat back lipped-front urinal"), plan(), ["v1"], cfg, client=fake2,
                        loader=lambda *a: b"png")
    assert not t2.counted and t2.skipped
