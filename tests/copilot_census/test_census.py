"""Census (fixes F1-F4): tag grammar, DELETED columns, wrapped tags, per-data-sheet context, dedupe by instrument,
sibling allocation, the hand-off to calc and the graph route. Synthetic data-sheet words modelled on the layout of
real EIL process data sheets (tag columns in bands, DELETED under a deleted column, the sheet number printed)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from eidos.copilot import census as C
from eidos.copilot.contracts import EngineeringRequirementModel, QueryPlan

CFG = dict(C.DEFAULTS)
ROOT = Path(__file__).resolve().parents[2]


def w(x0, y0, text, block, line=0, width=40, h=7):
    return [x0, y0, x0 + width, y0 + h, text, block, line, 0]


def sheet(number: str, columns: list[tuple[str, list[str]]], extra: list[str] = (), page_w=595, page_h=841) -> dict:
    """A data-sheet page: a row of tag columns (x 225 / 343 / 449), each with the words printed below it."""
    words = [w(400, 40, number, 1, width=110)]
    for i, phrase in enumerate(extra):
        words.append(w(60, 700 + 12 * i, phrase, 2 + i, width=300))
    for c, (tag, below) in enumerate(columns):
        x = 225 + 118 * c
        words.append(w(x, 113, tag, 40 + c * 10, width=45))
        for k, txt in enumerate(below):
            words.append(w(x, 125 + 12 * k, txt, 41 + c * 10 + k))
    return {"page_w": page_w, "page_h": page_h, "coord": "pt_topleft_displayed", "words": words}


def req(**kw) -> EngineeringRequirementModel:
    base = {"id": "r1", "workbook_id": "wb", "sheet_name": "S", "source_row": 6, "source_cells": {}, "discipline": None,
            "item_code": "1.1", "description_raw": "PRESSURE GAUGES", "description_normalized": None,
            "unit_raw": "Nos.", "unit_normalized": "nos", "dimension": {"kind": "area", "label": "COT Area"},
            "parent_context": ["FIELD INSTRUMENTS"], "target": {"cell": "F6", "writable": True}}
    return EngineeringRequirementModel(**{**base, **kw})


def plan(intent="count") -> QueryPlan:
    return QueryPlan(requirement_id="r1", plan_key="k", intent=intent, normalized_description="x", sub_questions=[],
                     expected_fields=["count"], strategy=["lexical"])


# ------------------------------------------------------------------------------------------------ grammar
@pytest.mark.parametrize("func,device,variable,diff", [
    ("PI", "indicator", "P", False),          # local pressure gauge
    ("PT/PI", "transmitter", "P", False),     # composite tag = ONE transmitter, never a gauge
    ("PT/PI/PAL", "transmitter", "P", False),
    ("PDT/PDI/PDAH", "transmitter", "P", True),
    ("PDI", "indicator", "P", True),
    ("TE/TI", "element", "T", False),
    ("TT/TE/TI", "transmitter", "T", False),
    ("FE/FT/FIC", "transmitter", "F", False),
    ("AE/AT", "transmitter", "A", False),
    ("LSHHH", "switch", "L", False),
    ("LAHH", "alarm", "L", False),
    ("MOV", "motor_operated_valve", None, False),
    ("ROSOV", "shutdown_valve", None, False),
    ("PSV", "safety_valve", "P", False),
    ("FV", "control_valve", "F", False),
    ("LG", "gauge", "L", False),
])
def test_classify_composite_tags_as_one_instrument(func, device, variable, diff):
    c = C.classify(func, CFG)
    assert (c.device, c.variable, c.differential) == (device, variable, diff)


def test_deleted_column_wrapped_tag_and_detail():
    page = sheet("B068-020-02-DS-2016", [
        ("020-PT/PI-1601", ["CRUDE", "P-020-1602"]),
        ("020-PI-1609", ["DELETED", "DELETED"]),
        ("020-LT/LI/LAL/LAH/LAHH/ILT/I", ["LI-1101", "TANK T-1001"]),
    ])
    hits = C.page_tags(page, CFG, 7396)
    by = {h.tag: h for h in hits}
    assert set(by) == {"020-PT/PI-1601", "020-PI-1609", "020-LT/LI/LAL/LAH/LAHH/ILT/ILI-1101"}
    assert by["020-PI-1609"].status == "deleted" and by["020-PT/PI-1601"].status is None
    assert by["020-LT/LI/LAL/LAH/LAHH/ILT/ILI-1101"].device == "transmitter"
    assert by["020-PT/PI-1601"].detail.startswith("CRUDE")
    assert all(0 < h.bbox["x0"] < 1 for h in hits)


def test_hold_is_a_value_not_a_deleted_instrument():
    hits = C.page_tags(sheet("B068-020-02-DS-2511", [("020-PSV-1101", ["HOLD", "CRUDE"])]), CFG, 1)
    assert hits[0].status is None


def _index(pages: dict[int, dict], toc="t1") -> C.TagIndex:
    """A TagIndex built like tag_index() from synthetic pages."""
    idx = C.TagIndex(version_id="v1")
    import re

    rx = re.compile(CFG["sheet_number_pattern"])
    texts: dict[str, list[str]] = {}
    for pn, words in pages.items():
        idx.pages_read += 1
        text = " ".join(str(x[4]) for x in words["words"])
        m = rx.search(text)
        sh = m.group(0) if m else f"toc:{toc}"
        texts.setdefault(sh, []).append(text)
        for h in C.page_tags(words, CFG, pn):
            h.page_id, h.toc_node_id, h.sheet = f"p{pn}", toc, sh
            idx.hits.append(h)
    idx.doc_text = {k: C._norm_text(" ".join(v)) for k, v in texts.items()}
    return idx


def spec(**kw) -> dict:
    return {"countable": True, "devices": [], "variables": [], "codes": [], "differential": None,
            "context_all": [], "context_any": [], "context_none": [], **kw}


def test_select_dedupes_duplicate_pages_and_excludes_deleted_everywhere():
    p1 = sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"]), ("020-PI-1610", ["AIR"]),
                                       ("020-PT/PI-1601", ["CRUDE"])])
    dup = sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"]), ("020-PI-1610", ["AIR"])])  # printed twice
    deleted_elsewhere = sheet("B068-020-02-DS-2017", [("020-PI-1610", ["DELETED"]), ("010-PI-1101", ["CRUDE"])])
    idx = _index({1: p1, 2: dup, 3: deleted_elsewhere})
    o = C.select(idx, spec(devices=["indicator", "gauge"], variables=["P"], differential=False), ["020"], CFG)
    assert [h.tag for h in o.counted] == ["020-PI-1609"]  # 1610 deleted on another sheet; PT/PI not a gauge
    assert len(o.occurrences[o.counted[0].key]) == 2  # both printings kept as evidence
    assert o.excluded == [{"tag": "020-PI-1610", "status": "deleted", "page_number": 1}] or \
        o.excluded[0]["tag"] == "020-PI-1610"
    rt = C.select(idx, spec(devices=["indicator"], variables=["P"]), ["010"], CFG)
    assert [h.tag for h in rt.counted] == ["010-PI-1101"]


def test_context_is_matched_per_data_sheet_not_per_document():
    orifice = sheet("B068-020-02-DS-2316", [("020-FE/FT/FIC-1601", ["CRUDE"]), ("020-FE/FT/FIC-1602", ["CRUDE"])],
                    extra=["TYPE OF METER : ORIFICE"])
    ultra = sheet("B068-020-02-DS-2318", [("020-FE/FT/FIC-1801", ["CRUDE"])], extra=["ULTRASONIC FLOW METER"])
    idx = _index({7543: orifice, 7544: ultra})  # same TOC document, two data sheets
    o = C.select(idx, spec(devices=["transmitter"], variables=["F"], context_any=["ORIFICE"]), ["020"], CFG)
    u = C.select(idx, spec(devices=["transmitter"], variables=["F"], context_any=["ULTRASONIC"]), ["020"], CFG)
    assert [h.number for h in o.counted] == ["1601", "1602"] and [h.number for h in u.counted] == ["1801"]
    assert o.context_rejected == 1


def test_codes_and_clean_spec():
    assert C.clean_spec({"countable": False}, CFG) is None
    assert C.clean_spec({"countable": True, "devices": [], "variables": []}, CFG) is None  # never "every tag"
    s = C.clean_spec({"countable": True, "devices": ["motor_operated_valve", "bogus"], "variables": ["p", "xx"],
                      "codes": ["MOV"], "context_any": ["gate valve", "x" * 99], "reason": "r"}, CFG)
    assert s["devices"] == ["motor_operated_valve"] and s["variables"] == ["P"] and s["context_any"] == ["GATE VALVE"]


# ------------------------------------------------------------------------------------------------ area units
def test_area_units_never_guessed(monkeypatch):
    import eidos.copilot.workbook as wbk

    monkeypatch.setattr(wbk, "rule_block", lambda key, block: {"entries": [
        {"label": "COT Area", "aliases": ["COT"], "units": ["020"]}]} if block == "tag_units" else {})
    assert C.area_units(req()) == (["020"], None)
    units, why = C.area_units(req(dimension={"kind": "area", "label": "RT Area"}))
    assert units is None and "RT Area" in why
    assert C.area_units(req(dimension={})) == ([], None)


# ------------------------------------------------------------------------------------------------ census_for
class FakeClient:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def chat(self, messages, **kw):
        self.calls.append(kw.get("schema_name"))
        a = self.answers.pop(0)
        return SimpleNamespace(parsed=a, content=json.dumps(a), model="fake")


def _patch_scope(monkeypatch, idx, sibs=()):
    monkeypatch.setattr(C, "area_units", lambda r: (["020"], None))
    monkeypatch.setattr(C, "tag_index", lambda v, g: idx)
    monkeypatch.setattr(C, "siblings", lambda r: list(sibs))


def _gauge_idx():
    return _index({1: sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"]), ("020-PI-1610", ["AIR"]),
                                                     ("020-PT/PI-1601", ["CRUDE"])])})


def test_census_for_counts_and_hands_calc_one_record_per_instrument(monkeypatch):
    _patch_scope(monkeypatch, _gauge_idx())
    fc = FakeClient({"countable": True, "devices": ["indicator", "gauge"], "variables": ["P"], "differential": False,
                     "reason": "local pressure gauges"})
    out = C.census_for(req(), plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=fc)
    assert [h.tag for h in out.counted] == ["020-PI-1609", "020-PI-1610"] and fc.calls == ["census_spec"]
    adj, ev = C.to_adjudication(req(), out, ["v1"])
    assert len(adj.candidates) == 2 and all(c["basis"] == "aggregated" and c["value"] == 1 for c in adj.candidates)
    assert {e.retrieval_method for e in ev} == {"census"} and ev[0].page_number == 1

    from eidos.copilot import calc

    ans = calc.compute(req(), adj)
    assert ans.value["value"] == 2 and ans.basis == "aggregated" and len(ans.calculation["inputs"]) == 2


def test_census_skips_without_tags_or_for_non_counts(monkeypatch):
    _patch_scope(monkeypatch, C.TagIndex(version_id="v1"))
    fc = FakeClient()
    out = C.census_for(req(), plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=fc)
    assert out.skipped and not out.counted and fc.calls == []  # no model call when the scope has no tags
    assert C.census_for(req(), plan("length"), ["v1"], options={"force": True, "refresh_specs": True}, client=fc) is None
    assert C.to_adjudication(req(), out, ["v1"]) is None  # zero counted decides nothing (blank is never zero)


def test_not_countable_requirement(monkeypatch):
    _patch_scope(monkeypatch, _gauge_idx())
    out = C.census_for(req(description_raw="INSTRUMENT CABLE 1P x 1.5"), plan(), ["v1"],
                       client=FakeClient({"countable": False, "devices": [], "variables": [], "reason": "bulk"}))
    assert out.skipped == "not a count of tagged items" and not out.counted


def _tfms_idx():
    field_pt = sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE", "P-020-1602"]),
                                             ("020-PT/PI-1602", ["CRUDE", "P-020-1609"])])
    tank_pt = sheet("B068-020-02-DS-2011", [("020-PT-1101", ["CRUDE", "020-T-1001"]),
                                            ("020-PT-1201", ["CRUDE", "020-T-1002"])])
    return _index({7391: tank_pt, 7396: field_pt})


def test_sibling_allocation_splits_shared_tags_by_data_sheet(monkeypatch):
    sib = req(id="r2", source_row=25, item_code="1.14.2", description_raw="PRESSURE INSTRUMENTS",
              parent_context=["TANK FARM MANAGEMENT SYSTEM"])
    _patch_scope(monkeypatch, _tfms_idx(), [sib])
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "PT"}
    fc = FakeClient(pt, pt, {"assignments": [{"sheet": "B068-020-02-DS-2016 (PT)", "row": "R6"},
                                             {"sheet": "B068-020-02-DS-2011 (PT)", "row": "R25"}],
                             "reason": "tank PTs belong to the TFMS row"})
    out = C.census_for(req(item_code="1.2", description_raw="PRESSURE INSTRUMENTS"), plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=fc)
    assert fc.calls == ["census_spec", "census_spec", "census_allocation"]
    assert sorted(h.number for h in out.counted) == ["1601", "1602"]
    assert out.allocation["resolved"] and out.allocation["before"] == 4 and out.allocation["after"] == 2


def test_unresolved_sharing_becomes_a_conflict(monkeypatch):
    sib = req(id="r2", source_row=25, item_code="1.14.2", parent_context=["TANK FARM MANAGEMENT SYSTEM"])
    _patch_scope(monkeypatch, _tfms_idx(), [sib])
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "PT"}

    class Failing(FakeClient):
        def chat(self, messages, **kw):
            if kw.get("schema_name") == "census_allocation":
                raise RuntimeError("model down")
            return super().chat(messages, **kw)

    out = C.census_for(req(item_code="1.2"), plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=Failing(pt, pt))
    assert len(out.counted) == 4 and out.overlaps and out.overlaps[0]["kind"] == "shared_tags"
    adj, _ = C.to_adjudication(req(), out, ["v1"])
    assert adj.conflicts and adj.conflicts[0]["item"] == "1.14.2"


# ------------------------------------------------------------------------------------------------ graph route
def test_graph_routes_a_census_count_to_compute_without_adjudication(monkeypatch):
    from eidos.copilot import graph

    out = C.CensusOutcome(spec=spec(devices=["indicator"]), units=["020"])
    hit = C.page_tags(sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"])]), CFG, 3)[0]
    hit.page_id, hit.sheet = "p3", "B068-020-02-DS-2016"
    out.counted, out.occurrences = [hit], {hit.key: [hit]}
    state = {"req": req(), "plan": plan(), "version_ids": ["v1"], "options": {}, "clients": {}, "evidence": []}
    monkeypatch.setitem(graph.OVERRIDES, "census", lambda r, p, v, **k: out)
    upd = graph.n_census(state)
    assert upd["census"]["count"] == 1 and upd["census_adjudication"] is not None
    state.update(upd)
    assert graph._after_cache({**state, "cached": False}) == "compute"
    monkeypatch.setitem(graph.OVERRIDES, "census", lambda r, p, v, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert "error" in graph.n_census(state)["census"]  # a census failure never fails the requirement
    assert graph._after_cache({"cached": False}) == "adjudicate"


def test_seed_matches_code_defaults():
    d = yaml.safe_load((ROOT / "config" / "seed" / "copilot" / "census.yaml").read_text())
    latest = max((r for r in d["rulesets"] if r["ruleset_key"] == "copilot_census"), key=lambda r: r["version"])
    assert latest["rules"][0]["then"] == C.DEFAULTS
    p = max((x for x in d["prompts"] if x["prompt_key"] == C.PROMPT_KEY), key=lambda x: x["version"])
    assert p["version"] == 8 and p["system_prompt"].strip() == C.SYSTEM.strip()  # latest seed = code fallback
    assert p["user_prompt_template"] == C.USER


def test_tag_cut_by_the_cell_width_continues_in_the_same_text_block():
    """Real layout (p.7424): the loop number wraps onto line 1 of the tag's own text block; the service below is
    another block. "…LAHH-110" + "6" must become loop 1106, never loop 110."""
    words = [w(214, 107, "020-LT/LI/LAH/LALL/LAHH-11", 43, 0, width=84), w(214, 116, "04", 43, 1, width=7),
             w(214, 128, "CRUDE", 44, 0), w(334, 107, "020-LT/LI/LAL/LAH/LAHH/IL", 62, 0, width=79),
             w(334, 116, "T/ILI-1105", 62, 1, width=28), w(449, 107, "020-LT/LI/LAH/LALL/LAHH-110", 77, 0, width=88),
             w(449, 116, "6", 77, 1, width=4), w(449, 128, "DELETED", 78, 0)]
    page = {"page_w": 595, "page_h": 841, "coord": "pt_topleft_displayed", "words": words}
    hits = {h.number: h for h in C.page_tags(page, CFG, 7424)}
    assert set(hits) == {"1104", "1105", "1106"}
    assert hits["1105"].func == "LT/LI/LAL/LAH/LAHH/ILT/ILI" and hits["1104"].device == "transmitter"
    assert hits["1106"].status == "deleted" and hits["1104"].status is None
    assert hits["1104"].detail.startswith("CRUDE")


def test_ground_spec_drops_requirement_phrases_and_invented_codes():
    """Pilot run A (qwen9b) copied installation-scope phrases into context_all and invented code "DP": every tag
    was filtered out. Grounding keeps only what the data sheets support and records each change."""
    idx = _index({1: sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"]), ("020-PI-1610", ["AIR"]),
                                                     ("020-PDT/PDI/PDAH-1627", ["CRUDE"])],
                           extra=["DIAPHRAGM SEAL TYPE INSTRUMENT SHALL BE PROVIDED"])})
    bad = spec(devices=["indicator"], variables=["P"], differential=False,
               context_all=["PRESSURE GAUGES", "LINE MOUNTED", "YOKE"], context_any=["PULSATION DAMPENER"])
    assert len(C.select(idx, bad, ["020"], CFG).counted) == 0  # the failure seen in the pilot
    g = C.ground_spec([idx], bad, ["020"], CFG)
    assert g["context_all"] == [] and g["context_any"] == [] and g["grounding"]
    assert [h.tag for h in C.select(idx, g, ["020"], CFG).counted] == ["020-PI-1609", "020-PI-1610"]
    dp = C.ground_spec([idx], spec(devices=["transmitter"], variables=["P"], codes=["DP"]), ["020"], CFG)
    assert dp["codes"] == [] and any("codes" in n for n in dp["grounding"])
    keep = C.ground_spec([idx], spec(devices=["indicator", "transmitter"], variables=["P"],
                                     context_any=["DIAPHRAGM SEAL"]), ["020"], CFG)
    assert keep["context_any"] == ["DIAPHRAGM SEAL"]  # printed on the sheet: a real discriminator is kept


def test_forced_run_hands_the_census_count_to_compute(monkeypatch):
    """Pilot run B (force=True): the cache step returned early without the census adjudication, so every counted
    cell failed at compute with KeyError('adjudication')."""
    from eidos.copilot import graph

    out = C.CensusOutcome(spec=spec(devices=["indicator"]), units=["020"])
    hit = C.page_tags(sheet("B068-020-02-DS-2016", [("020-PI-1609", ["AIR"])]), CFG, 3)[0]
    hit.page_id, hit.sheet = "p3", "B068-020-02-DS-2016"
    out.counted, out.occurrences = [hit], {hit.key: [hit]}
    monkeypatch.setitem(graph.OVERRIDES, "census", lambda r, p, v, **k: out)
    monkeypatch.setattr(graph.answers_mod, "answer_key", lambda *a, **k: "k")
    for options in ({"force": True}, {"use_answer_cache": False}):
        state = {"req": req(), "plan": plan(), "version_ids": ["v1"], "options": options, "clients": {},
                 "evidence": [], "error": None}
        state.update(graph.n_census(state))
        state.update(graph.n_cache(state))
        assert graph._after_cache(state) == "compute" and state["adjudication"] is not None
        ans = graph.n_compute(state)["answer"]
        assert ans.value["value"] == 1 and ans.basis == "aggregated" and ans.validation["census"]["count"] == 1


def test_joint_allocation_is_one_decision_for_the_whole_group(monkeypatch):
    """Pilot run B: rows 1.2 and 1.14.2 each decided alone and BOTH claimed every PT sheet (30 + 30). The group
    decision is cached under the group's identity, so the second row reads the same split (no second call)."""
    from eidos.copilot import caches

    row_a = req(id="ra", source_row=7, item_code="1.2", description_raw="PRESSURE INSTRUMENTS")
    row_b = req(id="rb", source_row=25, item_code="1.14.2", description_raw="PRESSURE INSTRUMENTS",
                parent_context=["TANK FARM MANAGEMENT SYSTEM"])
    idx = _tfms_idx()
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "PT"}
    store: dict = {}
    monkeypatch.setattr(caches, "get_plan", lambda k: store.get(k))
    monkeypatch.setattr(caches, "put_plan", lambda k, plan, inputs, versions: store.__setitem__(k, plan))
    monkeypatch.setattr(C, "census_spec", lambda r, cfg, client=None, use_cache=True: dict(pt))
    monkeypatch.setattr(C, "area_units", lambda r: (["020"], None))
    monkeypatch.setattr(C, "tag_index", lambda v, g: idx)
    decision = {"assignments": [{"sheet": "B068-020-02-DS-2016 (PT)", "row": "R7"},
                                {"sheet": "B068-020-02-DS-2011 (PT)", "row": "R25"}], "reason": "tank PTs: TFMS"}
    fc = FakeClient(decision)
    monkeypatch.setattr(C, "siblings", lambda r: [row_b] if r.id == "ra" else [row_a])
    a = C.census_for(row_a, plan(), ["v1"], client=fc)
    b = C.census_for(row_b, plan(), ["v1"], client=fc)  # same group -> cached decision, no second model call
    assert fc.calls == ["census_allocation"]
    assert sorted(h.number for h in a.counted) == ["1601", "1602"]
    assert sorted(h.number for h in b.counted) == ["1101", "1201"]
    assert not ({h.key for h in a.counted} & {h.key for h in b.counted})  # nothing counted twice


def test_real_discriminator_without_match_gives_zero_not_everything():
    """Pilot run B: "BALL VALVE" is printed in the pack (RT sheets) but not on COT sheets; relaxing it counted all
    64 COT gate MOVs as ball MOVs. Real vocabulary is kept -> 0 matches -> not_found."""
    gate = sheet("B068-020-02-DS-2811", [("020-MOV-1101", ["CRUDE"])], extra=["MOV SHALL BE GATE VALVE TYPE"])
    ball = sheet("B224-010-02-DS-2801", [("010-MOV-1101", ["CRUDE"])], extra=["TYPE : BALL VALVE"])
    idx = _index({1: gate, 2: ball})
    g = C.ground_spec([idx], spec(devices=["motor_operated_valve"], context_any=["BALL VALVE"]), ["020"], CFG)
    assert g["context_any"] == ["BALL VALVE"] and C.select(idx, g, ["020"], CFG).counted == []
    srv = C.ground_spec([idx], spec(devices=["safety_valve"], codes=["SRV"]), ["020"], CFG)
    assert srv["codes"] == []  # SRV printed nowhere in this pack -> dropped (a model-invented code)



# ------------------------------------------------------------------------------- grounding against the sheets
def test_ground_spec_reads_phrases_no_sheet_prints_together_as_alternatives():
    """"On-off valve (ball & butterfly)": the model required BOTH phrases, but each data sheet prints one."""
    idx = _index({1: sheet("B068-020-02-DS-2411", [("020-ROSOV-1101", ["BUTTERFLY VALVE"])]),
                  2: sheet("B068-020-02-DS-2412", [("020-SDV-1102", ["BALL VALVE"])]),
                  3: sheet("B068-020-02-DS-2413", [("020-SDV-1103", ["GATE VALVE"])])})
    s = C.ground_spec([idx], spec(devices=["shutdown_valve"], context_all=["BALL VALVE", "BUTTERFLY VALVE"]),
                      ["020"], CFG)
    assert s["context_all"] == [] and s["context_any"] == ["BALL VALVE", "BUTTERFLY VALVE"]
    assert any("alternatives" in n for n in s["grounding"])
    assert sorted(h.tag for h in C.select(idx, s, ["020"], CFG).counted) == ["020-ROSOV-1101", "020-SDV-1102"]
    # one sheet printing both: a real conjunction, kept
    both = _index({1: sheet("B068-020-02-DS-2411", [("020-ROSOV-1101", ["BALL VALVE", "BUTTERFLY VALVE"])])})
    k = C.ground_spec([both], spec(devices=["shutdown_valve"], context_all=["BALL VALVE", "BUTTERFLY VALVE"]),
                      ["020"], CFG)
    assert k["context_all"] == ["BALL VALVE", "BUTTERFLY VALVE"] and not k["grounding"]


def test_ground_spec_drops_a_variable_guess_the_printed_context_contradicts():
    """"Surge relief valve": the model guessed variable P, but the tag the printed phrase selects is an SRV."""
    idx = _index({1: sheet("B224-010-02-DS-2501", [("010-SRV-1101", ["SURGE RELIEF VALVE"])]),
                  2: sheet("B224-010-02-DS-2511", [("010-PSV-1101", ["CRUDE"]), ("010-PSV-1102", ["CRUDE"])])})
    s = C.ground_spec([idx], spec(devices=["safety_valve"], variables=["P"], context_all=["SURGE RELIEF VALVE"]),
                      ["010"], CFG)
    assert s["variables"] == [] and any("variables" in n for n in s["grounding"])
    assert [h.tag for h in C.select(idx, s, ["010"], CFG).counted] == ["010-SRV-1101"]
    # a discriminator that selects nothing at all stays: zero means not_found, never "count everything"
    z = C.ground_spec([idx], spec(devices=["safety_valve"], variables=["P"], context_all=["SURGE"],
                                  context_none=["SURGE"]), ["010"], CFG)
    assert z["variables"] == ["P"] and C.select(idx, z, ["010"], CFG).counted == []


# ------------------------------------------------------------------------------- sibling groups
def test_far_sibling_of_the_same_class_joins_the_group_and_other_classes_are_skipped(monkeypatch):
    """Long sheets: the competing row may be 100+ rows away; rows counting other instrument classes never compete."""
    near = [req(id=f"g{i}", source_row=7 + i, item_code=f"9.{i}", description_raw="LOCAL GAUGES")
            for i in range(70)]
    far = req(id="far", source_row=300, item_code="1.14.2", description_raw="PRESSURE INSTRUMENTS",
              parent_context=["TANK FARM MANAGEMENT SYSTEM"])
    _patch_scope(monkeypatch, _tfms_idx(), [*near, far])
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "PT"}
    gauge = {"countable": True, "devices": ["gauge"], "variables": ["P"], "differential": False, "reason": "PG"}
    alloc = {"assignments": [{"sheet": "B068-020-02-DS-2016 (PT)", "row": "R6"},
                             {"sheet": "B068-020-02-DS-2011 (PT)", "row": "R300"}], "reason": "tank PTs: TFMS row"}

    class ByRow(FakeClient):  # answers each spec from the row's description
        def chat(self, messages, **kw):
            self.calls.append(kw.get("schema_name"))
            text = messages[-1]["content"]
            a = alloc if kw.get("schema_name") == "census_allocation" else (gauge if "LOCAL GAUGES" in text else pt)
            return SimpleNamespace(parsed=a, content=json.dumps(a), model="fake")

    fc = ByRow()
    out = C.census_for(req(item_code="1.2", description_raw="PRESSURE INSTRUMENTS"), plan(), ["v1"],
                       options={"force": True, "refresh_specs": True}, client=fc)
    assert fc.calls.count("census_allocation") == 1
    assert [g["row"] for g in out.allocation["group"]] == [6, 300]
    assert sorted(h.number for h in out.counted) == ["1601", "1602"]


def test_accessory_row_is_independent_and_keeps_its_count(monkeypatch):
    """A row counting an accessory supplied PER valve (bottle, manifold) does not take the valves from their row."""
    acc = req(id="r2", source_row=92, item_code="6.2", description_raw="Volume bottles per actuated valve",
              parent_context=["MISCELLANEOUS ITEMS"])
    _patch_scope(monkeypatch, _tfms_idx(), [acc])
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "x"}
    decision = {"assignments": [{"sheet": "B068-020-02-DS-2016 (PT)", "row": "R92"},
                                {"sheet": "B068-020-02-DS-2011 (PT)", "row": "R6"}],
                "independent": ["R92"], "reason": "R92 counts an accessory per instrument"}
    fc = FakeClient(pt, pt, decision)
    main = C.census_for(req(item_code="1.2"), plan(), ["v1"], options={"force": True, "refresh_specs": True},
                        client=fc)
    assert len(main.counted) == 4 and main.allocation["after"] == 4  # the accessory row took no sheet
    monkeypatch.setattr(C, "siblings", lambda r: [req(item_code="1.2")])
    fc2 = FakeClient(pt, pt)  # the group decision is reused: no second allocation call
    side = C.census_for(acc, plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=fc2)
    assert "census_allocation" not in fc2.calls
    assert len(side.counted) == 4 and side.allocation["independent"] is True


def test_context_phrase_is_grounded_on_sheets_of_the_same_instrument_class():
    idx = _index({1: sheet("B224-010-02-DS-2312", [("010-FE/FT/FQ-1201", ["ULTRASONIC"])]),
                  2: sheet("B068-020-02-DS-2416", [("020-FV-1601", ["CRUDE"])]),
                  3: sheet("B068-020-02-DS-2211", [("020-LT/LI-1101", ["RADAR"])]),
                  4: sheet("B999-030-02-DS-9000", [("030-PI-1101", ["GLOBE VALVE", "ULTRASONIC FLOWMETER"]),
                                                   ("030-PI-1102", ["LINE MOUNTED"])]),  # gauges only
                  5: sheet("B068-020-02-DS-2316", [("020-FE/FT-1601", ["ORIFICE", "LINE"])])})
    # only part of the phrase is printed on flow-transmitter sheets: that part is used
    s = C.ground_spec([idx], spec(devices=["transmitter"], variables=["F"], context_all=["ULTRASONIC FLOWMETER"]),
                      ["010"], CFG)
    assert s["context_all"] == ["ULTRASONIC"] and len(C.select(idx, s, ["010"], CFG).counted) == 1
    # a part every sheet of the class prints ("LINE") tells nothing apart: dropped, never used as a filter
    ln = C.ground_spec([idx], spec(devices=["transmitter"], variables=["F"], context_all=["LINE MOUNTED"]),
                       ["020"], CFG)
    assert ln["context_all"] == ["LINE MOUNTED"] and C.select(idx, ln, ["020"], CFG).counted == []
    # no control-valve sheet prints the sub-type: kept, so nothing is counted (never every control valve)
    g = C.ground_spec([idx], spec(devices=["control_valve"], context_all=["GLOBE"]), ["020"], CFG)
    assert g["context_all"] == ["GLOBE"] and any("not_found" in n for n in g["grounding"])
    assert C.select(idx, g, ["020"], CFG).counted == []
    # level sheets elsewhere print RADAR: a real discriminator, kept although this area matches nothing
    r = C.ground_spec([idx], spec(devices=["transmitter"], variables=["L"], context_all=["RADAR"]), ["010"], CFG)
    assert r["context_all"] == ["RADAR"] and C.select(idx, r, ["010"], CFG).counted == []


def test_allocation_sees_what_each_row_counts_and_what_each_sheet_prints(monkeypatch):
    sib = req(id="r2", source_row=25, item_code="1.14.2", description_raw="PRESSURE INSTRUMENTS",
              parent_context=["TANK FARM MANAGEMENT SYSTEM"])
    idx = _index({7391: sheet("B068-020-02-DS-2011", [("020-PT-1101", ["CRUDE", "TFMS", "020-T-1001"])]),
                  7396: sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE", "P-020-1602"])])})
    _patch_scope(monkeypatch, idx, [sib])
    pt = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": False, "reason": "x"}
    tfms = {**pt, "context_any": ["TFMS"]}
    seen = {}

    class Spy(FakeClient):
        def chat(self, messages, **kw):
            if kw.get("schema_name") == "census_allocation":
                seen["payload"] = json.loads(messages[-1]["content"])
            return super().chat(messages, **kw)

    fc = Spy(pt, tfms, {"assignments": [{"sheet": "B068-020-02-DS-2011 (PT)", "row": "R25"},
                                        {"sheet": "B068-020-02-DS-2016 (PT)", "row": "R6"}], "reason": "x"})
    C.census_for(req(item_code="1.2", description_raw="PRESSURE INSTRUMENTS"), plan(), ["v1"],
                 options={"force": True, "refresh_specs": True}, client=fc)
    rows = {r["id"]: r for r in seen["payload"]["rows"]}
    assert rows["R25"]["counts"]["context_any"] == ["TFMS"] and rows["R6"]["counts"]["devices"] == ["transmitter"]
    sheets = {s["sheet"]: s for s in seen["payload"]["data_sheets"]}
    assert sheets["B068-020-02-DS-2011 (PT)"]["prints"] == ["TFMS"] and sheets["B068-020-02-DS-2016 (PT)"]["prints"] == []
    assert sheets["B068-020-02-DS-2011 (PT)"]["devices"] == {"transmitter": 1}


def test_a_sheet_listing_two_instrument_kinds_is_split_between_their_rows(monkeypatch):
    """One data sheet lists PT and PDT loops: the pressure row keeps the PTs, the DP row the PDTs."""
    idx = _index({1: sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE", "P-020-1602"]),
                                                   ("020-PDT/PDI-1602", ["CRUDE", "P-020-1602"])])})
    dp = req(id="r8", source_row=8, item_code="1.3", description_raw="DIFFERENTIAL PRESSURE INSTRUMENTS")
    _patch_scope(monkeypatch, idx, [dp])
    pressure = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "differential": None, "reason": "x"}
    diff = {**pressure, "differential": True}
    fc = FakeClient(pressure, diff, {"assignments": [{"sheet": "B068-020-02-DS-2016 (PT)", "row": "R6"},
                                                     {"sheet": "B068-020-02-DS-2016 (PDT)", "row": "R8"}],
                                     "reason": "by function"})
    out = C.census_for(req(item_code="1.2", description_raw="PRESSURE INSTRUMENTS"), plan(), ["v1"],
                       options={"force": True, "refresh_specs": True}, client=fc)
    assert out.allocation["before"] == 2 and [h.tag for h in out.counted] == ["020-PT/PI-1601"]


# ------------------------------------------------------------------------------- engineer lock
def test_locked_definition_wins_over_the_model_and_every_automatic_correction(monkeypatch):
    lock = {"spec": {"devices": ["safety_valve"], "codes": ["SRV"], "context_any": ["SURGE RELIEF VALVE"]},
            "at": "2026-12-05T10:00:00+00:00"}
    r = req(attributes={C.LOCK_KEY: lock})
    fc = FakeClient()  # no model answer available: a call would fail the test
    s = C.census_spec(r, CFG, client=fc, use_cache=False)
    assert fc.calls == [] and s["locked"] and s["codes"] == ["SRV"] and "locked" in s["grounding"][0]
    idx = _index({1: sheet("B224-010-02-DS-2501", [("010-SRV-1101", ["CRUDE"])])})
    assert C.ground_spec([idx], s, ["010"], CFG) is s  # no grounding change: the phrase stays although unprinted
    assert C.sharpen_spec(r, s, [idx], ["010"], CFG, client=fc, reason="twin") is s
    # locked as not countable
    off = req(attributes={C.LOCK_KEY: {"spec": {"countable": False}}})
    assert C.census_spec(off, CFG, client=fc, use_cache=False) is None and fc.calls == []


def test_twin_rows_of_one_section_are_separated_by_the_sheet_titles(monkeypatch):
    """Surge relief valve and pressure safety valve rows both read as 'safety valve, pressure': identical
    selections in one section - each gets the title retry and takes the sheet titled with its own item."""
    psv_sheet = sheet("B224-010-02-DS-2511", [("010-PSV-1101", ["CRUDE"]), ("010-PSV-1102", ["CRUDE"])])
    for i, word in enumerate(("PRESSURE", "SAFETY", "VALVE")):  # the sheet title opens the page text
        psv_sheet["words"].insert(i, w(10 + 50 * i, 10, word, 1, 0))
    srv_sheet = sheet("B224-010-02-DS-2501", [("010-SRV-1101", ["CRUDE"])])
    for i, word in enumerate(("SURGE", "RELIEF", "VALVE")):
        srv_sheet["words"].insert(i, w(10 + 50 * i, 10, word, 1, 0))
    idx = _index({1: psv_sheet, 2: srv_sheet})
    section = ["INSTRUMENTATION VALVES"]
    psv = req(id="r127", source_row=127, item_code="11.6", description_raw="Pressure Safety Valve",
              parent_context=section)
    srv = req(id="r128", source_row=128, item_code="11.7", description_raw="Surge Relief Valve", parent_context=section)
    monkeypatch.setattr(C, "area_units", lambda r: (["010"], None))
    monkeypatch.setattr(C, "tag_index", lambda v, g: idx)
    monkeypatch.setattr(C, "siblings", lambda r: [psv] if r.id == "r128" else [srv])
    same = {"countable": True, "devices": ["safety_valve"], "variables": [], "differential": None, "reason": "x"}

    class Titles(FakeClient):
        def chat(self, messages, **kw):
            self.calls.append(kw.get("schema_name"))
            text = messages[-1]["content"]
            if "Other count rows" in text:  # the title retry (broad or twin)
                mine = text.split("Other count rows")[0]
                pick = "SURGE RELIEF VALVE" if "Surge Relief" in mine else "PRESSURE SAFETY VALVE"
                a = {**same, "context_any": [pick]}
            else:
                a = same
            return SimpleNamespace(parsed=a, content=json.dumps(a), model="fake")

    out = C.census_for(srv, plan(), ["v1"], options={"force": True, "refresh_specs": True}, client=Titles())
    assert [h.tag for h in out.counted] == ["010-SRV-1101"]
    assert any("sharpened from the data-sheet titles" in n for n in out.spec["grounding"])


def test_a_single_class_spec_left_without_any_filter_gets_the_title_retry(monkeypatch):
    """"WIRELESS INSTRUMENT": the only filter is printed nowhere and dropped - never count every transmitter."""
    _patch_scope(monkeypatch, _tfms_idx())
    fc = FakeClient({"countable": True, "devices": ["transmitter"], "variables": [], "context_any": ["WIRELESS"],
                     "reason": "x"},
                    {"countable": False, "devices": [], "variables": [], "reason": "no wireless data sheet"})
    out = C.census_for(req(description_raw="WIRELESS INSTRUMENT"), plan(), ["v1"],
                       options={"force": True, "refresh_specs": True}, client=fc)
    assert fc.calls == ["census_spec", "census_spec"] and not out.counted and out.skipped


def test_a_retry_that_picks_every_title_does_not_count_everything(monkeypatch):
    idx = _index({1: sheet("B068-020-02-DS-2011", [("020-PT-1101", ["CRUDE"])]),
                  2: sheet("B068-020-02-DS-2211", [("020-LT-1101", ["CRUDE"])])})
    # titles come from the opening words of each sheet's text
    idx.doc_text = {"B068-020-02-DS-2011": "PRESSURE INSTRUMENT " + idx.doc_text["B068-020-02-DS-2011"],
                    "B068-020-02-DS-2211": "LEVEL INSTRUMENT " + idx.doc_text["B068-020-02-DS-2211"]}
    _patch_scope(monkeypatch, idx)
    fc = FakeClient({"countable": True, "devices": ["transmitter"], "variables": [], "reason": "x"},
                    {"countable": True, "devices": ["transmitter"], "variables": [],
                     "context_any": ["PRESSURE INSTRUMENT", "LEVEL INSTRUMENT"], "reason": "all of them"})
    out = C.census_for(req(description_raw="WIRELESS INSTRUMENT"), plan(), ["v1"],
                       options={"force": True, "refresh_specs": True}, client=fc)
    assert not out.counted and out.skipped


def test_the_catch_all_class_is_never_a_count_target():
    """Bulk hook-up valves ("Globe valve 1/2 in SW") read as device 'other' would count every unrecognised tag."""
    assert C.clean_spec({"countable": True, "devices": ["other"], "variables": [], "reason": "x"}, CFG) is None
    s = C.clean_spec({"countable": True, "devices": ["other", "gauge"], "variables": ["P"], "reason": "x"}, CFG)
    assert s["devices"] == ["gauge"]
    assert C.without_catch_all({"devices": ["other"], "codes": []}) is None
    assert C.without_catch_all({"devices": ["other"], "codes": ["XV"]}) == {"devices": [], "codes": ["XV"]}


def test_an_alarm_coded_tag_on_a_switch_data_sheet_is_that_switch():
    """LAHH-1901a printed on a tuning-fork level-switch data sheet with LSHH tags is a switch, not an alarm-only tag;
    an alarm of the same loop as a switch is the same instrument (one key)."""
    from eidos.copilot.census import DEFAULTS, TagHit, TagIndex, classify, select

    def hit(tag, func, number, sheet="DS-1"):
        c = classify(func, DEFAULTS)
        return TagHit(tag=tag, unit="020", func=func, number=number, device=c.device, variable=c.variable,
                      differential=c.differential, page_number=1, sheet=sheet)

    idx = TagIndex(version_id="v")
    idx.hits = [hit("020-LSHH-1101a", "LSHH", "1101A"), hit("020-LSHH-1102a", "LSHH", "1102A"),
                hit("020-LAHH-1901a", "LAHH", "1901A"), hit("020-LAHH-1101a", "LAHH", "1101A"),
                hit("020-PAL-2001", "PAL", "2001", sheet="DS-2")]
    idx.doc_text = {"DS-1": "", "DS-2": ""}
    on = {**DEFAULTS, "soft_adopts_sheet_class": {"enabled": True, "min_hard_tags": 2}}
    out = select(idx, {"devices": ["switch"], "variables": ["L"]}, ["020"], on)
    assert sorted(h.number for h in out.counted) == ["1101A", "1102A", "1901A"]
    # off by default (it over-counted on real transmitter sheets): alarm-only tags stay alarms
    assert sorted(h.number for h in select(idx, {"devices": ["switch"], "variables": ["L"]}, ["020"],
                                           DEFAULTS).counted) == ["1101A", "1102A"]


def test_an_on_off_row_never_counts_control_valves():
    from eidos.copilot.census import DEFAULTS, apply_row_exclusions

    spec = {"devices": ["shutdown_valve", "control_valve", "motor_operated_valve"], "reason": "x"}
    r1 = req(description_raw="ON-OFF VALVES (BALL & BUTTERFLY)", unit_raw="Nos")
    assert apply_row_exclusions(r1, spec, DEFAULTS)["devices"] == ["shutdown_valve", "motor_operated_valve"]
    assert apply_row_exclusions(req(description_raw="CONTROL VALVES", unit_raw="Nos"), spec, DEFAULTS) == spec
