"""Pipeline v2 steps in isolation: understand (plan schema, validation against the documents, cache, fallback,
thinking switch), fanout_retrieve (every sub-question x every channel, per-channel counts, census) and consolidate
(dedupe, corroboration, conflicts, gaps, census handles). No model endpoint is called."""

from __future__ import annotations

import uuid

import pytest
from pipeline_fakes import ChannelService, plan_reply, sheet, sub, tag_index
from rag_fakes import ScriptedClient, cand, view

from eidos.rag import consolidate as CO
from eidos.rag import fanout as FO
from eidos.rag import understand as U
from eidos.rag.tools import EvidenceRegistry, ToolContext


def _vids():
    return [str(uuid.uuid4())]


def _ctx(svc):
    return ToolContext(service=svc, registry=EvidenceRegistry(), version_ids=_vids(), question="q")


# ---------------------------------------------------------------------------------------------- understand
def test_plan_is_validated_against_the_documents_and_cached():
    p101 = cand(text="Pump P-101 datasheet", title="P-101")
    svc = ChannelService(ident={"P-101": [p101]})
    reply = plan_reply([sub("What is the rated capacity of P-101?", field="rated capacity",
                            identifiers=["P-101", "P-999"], pages=[12, 40]),
                        sub("Which motor drives P-101?", field="motor rating")],
                       tags=["P-101", "P-999"], numbers=["DOC-404"])
    client = ScriptedClient([reply])
    vids = _vids()
    q = "What is the rated capacity of P-101 on page 12 and its motor?"
    p = U.understand(q, vids, {}, client=client, service=svc)
    assert p["source"] == "model" and p["intent"] == "lookup" and len(p["sub_questions"]) == 2
    assert p["subject"]["tags"] == ["P-101"] and p["subject"]["drawing_numbers"] == []
    v = p["validation"]
    assert v["identifiers"]["kept"] == ["P-101"]
    assert {d["identifier"] for d in v["identifiers"]["dropped"]} == {"P-999", "DOC-404"}
    assert p["sub_questions"][0]["graph"]["identifiers"] == ["P-101"]
    assert p["sub_questions"][0]["scope"]["page_hints"] == [12] and v["page_hints_dropped"] == [40]
    assert client.calls[0]["schema_name"] == "question_plan" and client.calls[0]["schema"] is U.PLAN_SCHEMA
    assert p["cache_key"].startswith("rag_plan:") and len(p["cache_key"]) <= 64
    assert p["prompt_version"] == 1  # the seeded DB prompt rag_understand
    # same question + scope: the cached plan, no model call
    again = U.understand(q, vids, {}, client=client, service=svc)
    assert again["source"] == "cache" and len(client.calls) == 1
    assert again["sub_questions"] == p["sub_questions"]
    # another scope version: a new plan
    U.understand(q, _vids(), {}, client=ScriptedClient([reply]), service=svc)


def test_unusable_reply_gives_the_fallback_plan():
    p = U.understand("How many pressure gauges are there?", _vids(), {}, client=ScriptedClient(["no json here"]),
                     service=ChannelService())
    assert p["source"] == "fallback" and p["intent"] == "count" and p["answer_form"] == "count"
    assert [s["question"] for s in p["sub_questions"]] == ["How many pressure gauges are there?"]
    p2 = U.understand("Where is the gate house?", _vids(), {}, client=ScriptedClient([RuntimeError("down")]),
                      service=ChannelService())
    assert p2["source"] == "fallback" and p2["intent"] == "locate" and "RuntimeError" in p2["fallback_reason"]


def test_plan_normalisation_clamps_and_defaults():
    raw = {"intent": "nonsense", "sub_questions": [{"question": f"q{i}", "text": {}} for i in range(9)],
           "subject": {"tags": "P-1", "area": "  "}}
    p = U.normalize_plan(raw, "list all pumps", {"max_sub_questions": 5})
    assert p["intent"] == "list" and len(p["sub_questions"]) == 5 and p["subject"]["tags"] == ["P-1"]
    assert p["subject"]["area"] is None and p["sub_questions"][0]["text"]["semantic"] == "q0"


def test_thinking_is_off_by_default_and_bounded_when_on():
    assert U.thinking_overrides(object(), {}) == {}
    on = U.thinking_overrides(object(), {"thinking": True, "thinking_budget_tokens": 500, "max_tokens": 1000})
    assert on["chat_template_kwargs"]["enable_thinking"] is True and on["max_tokens"] == 1500

    class AnthropicMessagesClient:
        pass

    a = U.thinking_overrides(AnthropicMessagesClient(), {"thinking": True, "thinking_budget_tokens": 2000})
    assert a["thinking"] == {"type": "enabled", "budget_tokens": 2000}
    client = ScriptedClient([plan_reply([sub("q")])])
    U.understand("q", _vids(), {"thinking": True, "cache": False}, client=client, service=ChannelService())
    assert client.calls[0]["kw"]["chat_template_kwargs"]["enable_thinking"] is True


def test_area_units_from_the_alias_registry(monkeypatch):
    import eidos.copilot.workbook as wb

    monkeypatch.setattr(wb, "rule_block", lambda key, block: {"entries": [
        {"label": "COT Area", "aliases": ["crude oil terminal"], "units": ["020"]}]})
    assert U.area_units("cot  area") == (["020"], None)
    assert U.area_units("Crude Oil Terminal") == (["020"], None)
    assert U.area_units("Unit 030") == (["030"], None)  # a unit code is used as printed
    units, why = U.area_units("Tank Farm")
    assert units is None and "no tag-unit mapping" in why
    assert U.area_units(None) == ([], None)


# ---------------------------------------------------------------------------------------------- fanout
def test_every_sub_question_hits_every_channel():
    a = cand(text="P-101 rated capacity 50 m3/h")
    b = cand(text="Motor M-101 15 kW drives P-101")
    linked = cand(text="Strainer S-1 upstream of P-101", origin="graph_expanded")
    svc = ChannelService(text={"capacity": [a], "motor": [b]}, ident={"P-101": [a]},
                         neighbors={str(a.ref.id): [linked]})
    plan = U.normalize_plan(plan_reply([sub("capacity of P-101?", identifiers=["P-101"], keywords=["capacity"]),
                                        sub("motor of P-101?", keywords=["motor"], visual="motor nameplate")],
                                       tags=["P-101"]), "q", {})
    fan = FO.fanout(plan, svc, _vids(), {"parallel": True})
    s1, s2 = fan.subs
    assert set(s1.channels) == set(s2.channels) == {"graph", "text", "visual"}
    assert s1.counts() == {"graph": 2, "text": 1, "visual": 0}  # P-101 + its graph neighbour
    assert s1.channels["graph"].linked[0][1] is a
    assert s1.channels["visual"].note and "visual index" in s1.channels["visual"].note
    # sub-question 2 names no identifier of its own: the subject's tag is looked up
    assert s2.counts()["graph"] == 2 and s2.counts()["text"] == 1
    kinds = [c[0] for c in svc.calls]
    assert kinds.count("search_visual") == 2 and kinds.count("search_text") >= 2
    assert ("search_visual", "motor nameplate", None) in svc.calls
    summ = fan.summary()
    assert summ["sub_questions"][0]["channels"]["visual"]["hits"] == 0 and summ["census"] is None


def test_graph_channel_without_identifiers_is_marked_skipped_and_errors_are_kept():
    class Broken(ChannelService):
        def search_visual(self, *a, **k):
            raise RuntimeError("colqwen down")

    plan = U.normalize_plan(plan_reply([sub("roof finish of the gate house", keywords=["roof finish"])]), "q", {})
    fan = FO.fanout(plan, Broken(), _vids(), {"parallel": False})
    ch = fan.subs[0].channels
    assert ch["graph"].skipped and ch["graph"].count == 0
    assert ch["visual"].error.startswith("RuntimeError") and ch["text"].error is None


def test_page_hints_become_a_page_range_filter():
    svc = ChannelService()
    plan = U.normalize_plan(plan_reply([sub("x", pages=[7, 9])]), "q", {})
    FO.fanout(plan, svc, _vids(), {"parallel": False, "page_hint_window": 1})
    assert ("search_visual", "x", {"page_range": [6, 10]}) in svc.calls


# ---------------------------------------------------------------------------------------------- census
CENSUS = {"countable": True, "devices": ["transmitter"], "variables": ["P"], "codes": [], "differential": None,
          "reason": "pressure transmitters"}


@pytest.fixture
def census_index(monkeypatch):
    from eidos.copilot import census as C

    cfg, _ = C.settings()
    pids = [str(uuid.uuid4()) for _ in range(3)]
    pages = {
        1: (pids[0], sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE"]), ("020-PT-1602", ["CRUDE"])])),
        2: (pids[1], sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE"]),
                                                  ("020-PT-1603", ["DELETED", "DELETED"])])),
        3: (pids[2], sheet("B068-030-02-DS-2020", [("030-PT-1701", ["WATER"]), ("020-PI-1101", ["AIR"])])),
    }
    idx = tag_index(C, "v1", pages, cfg)
    monkeypatch.setattr(C, "tag_index", lambda v, g: idx)
    return idx, pids


def _count_plan(area=None):
    raw = plan_reply([sub("How many pressure transmitters?", form="count", keywords=["pressure transmitter"])],
                     intent="count", form="count", area=area, census=CENSUS)
    p = U.normalize_plan(raw, "How many pressure transmitters?", {})
    return U.validate_plan(p, "How many pressure transmitters?", ["v1"], ChannelService(), {})


def test_census_counts_every_tag_once_and_excludes_deleted(census_index):
    plan = _count_plan(area="020")
    assert plan["census"]["units"] == ["020"] and plan["census"]["skipped"] is None
    res = FO.run_census(plan["census"], ["v1"], {})
    assert res["applied"] and res["count"] == 2 and sorted(res["tags"]) == ["020-PT-1602", "020-PT/PI-1601"]
    assert res["excluded_total"] == 1 and res["excluded"][0]["tag"] == "020-PT-1603"
    assert len(res["by_page"]) == 2  # 1601 printed on two pages: both kept as evidence, counted once
    everywhere = FO.run_census(_count_plan()["census"], ["v1"], {})
    assert everywhere["count"] == 3  # all units: + 030-PT-1701


def test_census_skipped_without_area_mapping_or_spec(census_index):
    plan = _count_plan(area="Tank Farm")
    assert plan["census"]["spec"] and "no tag-unit mapping" in plan["census"]["skipped"]
    res = FO.run_census(plan["census"], ["v1"], {})
    assert res["applied"] is False and "no tag-unit mapping" in res["skipped"]
    p = U.normalize_plan(plan_reply([sub("q")], intent="count", census={"countable": False}), "q", {})
    assert U.validate_plan(p, "q", ["v1"], ChannelService(), {})["census"]["skipped"] == "not a count of tagged items"
    lookup = U.normalize_plan(plan_reply([sub("q")], intent="lookup", census=CENSUS), "q", {})
    assert U.validate_plan(lookup, "q", ["v1"], ChannelService(), {})["census"] is None


def test_census_pages_become_handles_in_the_brief(census_index):
    plan = _count_plan(area="020")
    svc = ChannelService()
    fan = FO.fanout(plan, svc, ["v1"], {})
    ctx = _ctx(svc)
    b = CO.consolidate(plan, fan, ctx, {})
    assert b.census_handles == ["E1", "E2"] and not b.gaps  # a count answered by the census is no gap
    c1 = ctx.registry.get("E1")
    assert "020-PT/PI-1601" in c1.text and c1.channels == {"census": {"rank": 1, "raw": 2}}
    assert "Census (exhaustive" in b.text and "2 instrument(s)" in b.text and "020-PT-1603 (p.2)" in b.text


# ---------------------------------------------------------------------------------------------- consolidate
def test_dedupe_corroboration_conflicts_and_gaps():
    page = str(uuid.uuid4())
    a = cand(text="P-101 rated capacity 50 m3/h at 4 bar", page_id=page, object_type="table_row")
    b = cand(text="P-101 rated capacity 45 m3/h (revised)")
    drawing = view("PUMP P-101 50 m3/h", page_id=page)
    other = cand(text="P-202 rated capacity 30 m3/h")  # another pump: never a conflict of P-101
    svc = ChannelService(text={"capacity": [a, b, other]}, ident={"P-101": [a]}, visual=[drawing])
    raw = plan_reply([sub("rated capacity of P-101", field="rated capacity", keywords=["capacity"]),
                      sub("noise level of P-101", field="noise level", keywords=["noise"], visual="")],
                     tags=["P-101"])
    plan = U.normalize_plan(raw, "q", {})
    fan = FO.fanout(plan, svc, _vids(), {})
    ctx = _ctx(svc)
    b1 = CO.consolidate(plan, fan, ctx, {})
    s1, s2 = b1.subs
    items = {it.handle: it for it in s1.items if it.handle}
    top = s1.items[0]
    assert top.cand is a and set(top.channels) == {"text", "graph"}  # found twice, counted once
    assert top.corroborated and top.value_corroborated
    assert b1.stats["duplicates"] >= 1 and b1.stats["corroborated"] >= 2
    assert [x["kind"] for x in b1.conflicts] == ["value"]
    vals = {(v["value"], v["unit"]) for v in b1.conflicts[0]["values"]}
    assert vals == {("50", "m3/h"), ("45", "m3/h")}
    # sub-question 2: the drawing is a visual hit for every query, so no gap; with no visual hits it is a gap
    assert s2.handles and not s2.gap and len(items) >= 3
    svc2 = ChannelService(text={"capacity": [a]})
    fan2 = FO.fanout(plan, svc2, _vids(), {})
    b2 = CO.consolidate(plan, fan2, _ctx(svc2), {})
    assert [g["sub_question"] for g in b2.gaps] == [2] and "GAP: no evidence" in b2.text
    assert "Gaps (no evidence found): sub-question 2" in b2.text


def test_graph_neighbours_are_registered_with_their_seed():
    seed = cand(text="Pump P-101")
    nb = cand(text="Strainer S-1", origin="graph_expanded", via=[{"rel_type": "connected_to"}])
    svc = ChannelService(ident={"P-101": [seed]}, neighbors={str(seed.ref.id): [nb]})
    plan = U.normalize_plan(plan_reply([sub("what is upstream of P-101", identifiers=["P-101"])],
                                       tags=["P-101"]), "q", {})
    ctx = _ctx(svc)
    b = CO.consolidate(plan, FO.fanout(plan, svc, _vids(), {}), ctx, {})
    hn = next(h for h in b.handles if ctx.registry.get(h) is nb)
    assert ctx.registry.meta(hn)["from"] == next(h for h in b.handles if ctx.registry.get(h) is seed)


def test_handle_budget_is_shared_across_sub_questions():
    many = {f"k{i}": [cand(text=f"item {i}-{j}") for j in range(12)] for i in range(3)}
    svc = ChannelService(text=many)
    plan = U.normalize_plan(plan_reply([sub(f"k{i}", keywords=[f"k{i}"]) for i in range(3)]), "q", {})
    ctx = _ctx(svc)
    b = CO.consolidate(plan, FO.fanout(plan, svc, _vids(), {}), ctx, {"max_handles": 9})
    assert [len(s.handles) for s in b.subs] == [3, 3, 3] and len(ctx.registry) == 9


def test_extract_values_units_and_separators():
    vals = CO.extract_values("Flow 1,200 m3/h; 4.5 bar(g); 15 kW; 220 V; 3.5 m", CO.DEFAULTS["units"])
    assert [(v[0], v[1]) for v in vals] == [(1200.0, "m3/h"), (4.5, "bar(g)"), (15.0, "kW"), (220.0, "V"),
                                             (3.5, "m")]
