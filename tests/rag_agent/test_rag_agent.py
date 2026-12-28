"""eidos.rag.agent.answer_question with a fake RetrievalService and a scripted LLM: handles, tool loop, step cap
and forced final, citation gate (invalid handles, uncited claims, drawing_shows without a visual handle, graph
endpoints), repair round, deterministic fallbacks, inspect_visual, QueryLog. No model endpoint is called."""

from __future__ import annotations

import json
import uuid

import pytest
from rag_fakes import FakeService, ScriptedClient, cand, claim, final, tool, view

from eidos.rag import agent as ag
from eidos.rag import tools as rt
from eidos.rag.citations import gate, normalize_final, render
from eidos.rag.tools import EvidenceRegistry

PUMP = "Pump P-101 rated capacity 50 m3/h at 4 bar."


def _first():
    return [cand(text=PUMP, title="Pump datasheet"), view("SECTION A-A shows the pump P-101 on a skid"),
            cand(text="Motor 15 kW, 400 V.")]


def _ask(client, service, steps=None, **kw):
    opts = {"service": service, "llm_client": client, **kw.pop("options", {})}
    if kw.pop("max_steps", None):
        opts["rag"] = {"max_steps": kw.get("steps_cap", 2)}
    return ag.answer_question("What is the capacity of pump P-101?", version_ids=[str(uuid.uuid4())],
                              options=opts, on_step=steps.append if steps is not None else None, **kw)


def test_happy_path_cites_handles():
    extra = cand(text="P-101 duty point: 50 m3/h, head 40 m.", object_type="table_row")
    svc = FakeService(_first(), text_hits=[extra])
    client = ScriptedClient([tool("search_text", query="P-101 duty point"),
                             final("Pump P-101 is rated 50 m3/h [E4][E1].",
                                   [claim("rated 50 m3/h", "E4", "E1"),
                                    claim("shown on a skid", "E2", basis="drawing_shows")])])
    steps: list[dict] = []
    res = _ask(client, svc, steps)
    assert res["answer_mode"] == "evidence_agent" and res["plan"]["mode"] == "agent"
    assert res["answer"].startswith("Pump P-101 is rated 50 m3/h [1][2].")
    assert [c["handle"] for c in res["citations"]] == ["E4", "E1", "E2"]
    assert [c["n"] for c in res["citations"]] == [1, 2, 3]
    c1, _c2, c3 = res["citations"]
    assert c1["basis"] == "text_states" and c1["snippet"].startswith("P-101 duty point")
    assert c3["evidence_kind"] == "drawing_view" and c3["basis"] == "drawing_shows" and c3["view_label"]
    assert set(c3["channels"]) == {"visual"} and c3["page_id"]
    tools_used = [s["tool"] for s in steps]
    assert tools_used[:2] == ["plan", "hybrid_retrieve"] and "search_text" in tools_used
    assert tools_used[-1] == "citation_gate" and [s["n"] for s in steps] == list(range(1, len(steps) + 1))
    assert res["plan"]["engine"] == "evidence" and res["plan"]["gate"]["ok"] is True
    assert set(res["plan"]["handles"]) == {"E1", "E2", "E3", "E4"}
    # the model saw only handles, never raw ids
    sent = json.dumps([c["messages"] for c in client.calls])
    assert "[E1]" in sent and str(svc.first[0].ref.id) not in sent and svc.first[0].page_id not in sent
    from eidos.db.models import QueryLog
    from eidos.db.session import session_scope

    with session_scope() as s:
        row = s.get(QueryLog, uuid.UUID(res["query_log_id"]))
        assert row.plan["engine"] == "evidence" and row.plan["steps"] and row.plan["gate"]["ok"]


def test_step_cap_forces_final():
    svc = FakeService(_first(), text_hits=[cand(text="more")])

    def reply(messages, schema, kw):
        if schema and schema["properties"]["action"]["enum"] == ["final"]:
            return json.dumps(final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")]))
        return json.dumps(tool("search_text", query="again"))

    client = ScriptedClient(default=reply)
    res = _ask(client, svc, options={"rag": {"max_steps": 2}})
    plan = res["plan"]
    assert plan["max_steps"] == 2 and plan["turns"] == 3 and plan["forced_final"] is True
    assert plan["mode"] == "agent" and res["answer"] == "Rated 50 m3/h [1]."
    assert sum(1 for c in svc.calls if c[0] == "search_text") == 2


def test_hard_cap_and_recursion_limit():
    assert ag.max_steps_of({"max_steps": 50, "max_steps_hard": 40}) == ag.HARD_CAP == 12
    assert ag.max_steps_of({"max_steps": 3}) == 3
    assert ag.recursion_limit_for(8) > 8 * 3


def test_invalid_handle_is_stripped():
    client = ScriptedClient([final("Rated 50 m3/h [E1][E99].", [claim("rated 50 m3/h", "E1", "E99")])])
    res = _ask(client, FakeService(_first()))
    assert res["plan"]["gate"]["first"]["stripped"] == ["E99"] and res["plan"]["gate"]["ok"]
    assert res["answer"] == "Rated 50 m3/h [1]." and len(res["citations"]) == 1


def test_unknown_only_handle_is_repaired():
    client = ScriptedClient([final("Rated 50 m3/h [E42].", [claim("rated 50 m3/h", "E42")]),
                             final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])["final"]])
    res = _ask(client, FakeService(_first()))
    g = res["plan"]["gate"]
    assert g["first"]["ok"] is False and g["repaired"] is True and g["ok"] is True
    assert res["answer"] == "Rated 50 m3/h [1]." and res["plan"]["mode"] == "agent"
    assert client.calls[-1]["schema_name"] == "evidence_answer" and "E42" in client.calls[-1]["messages"][1]["content"]


SYNTH = {"answer": "Pump P-101 is rated 50 m3/h [1].", "citations": [1], "insufficient_evidence": False}


def test_uncited_claim_rejected_then_synthesize_fallback():
    bad = final("Rated 50 m3/h.", [claim("rated 50 m3/h")])
    client = ScriptedClient([bad, bad["final"], SYNTH])
    res = _ask(client, FakeService(_first()))
    g = res["plan"]["gate"]
    assert "claim 1 cites no valid evidence handle" in g["first"]["errors"][0]
    assert g["repaired"] is False and g["fallback"] == "synthesize" and res["plan"]["mode"] == "deterministic"
    assert res["answer"] == SYNTH["answer"] and res["citations"][0]["n"] == 1
    assert res["citations"][0]["evidence_kind"] == "text" and res["citations"][0]["handle"] == "E1"
    assert client.calls[-1]["schema_name"] == "answer_synthesis"


def test_drawing_shows_needs_a_visual_handle():
    reg = EvidenceRegistry()
    t, v = reg.register(cand(text=PUMP)), reg.register(view())
    g = gate({"answer": "x", "claims": [claim("skid shown", t, basis="drawing_shows")],
              "insufficient_evidence": False}, reg)
    assert not g.ok and "cites no drawing view" in g.errors[0]
    assert gate({"answer": "x", "claims": [claim("skid shown", v, basis="drawing_shows")]}, reg).ok
    # end to end: rejected twice -> deterministic answer
    bad = final("The drawing shows a skid [E1].", [claim("skid", "E1", basis="drawing_shows")])
    res = _ask(ScriptedClient([bad, bad["final"], SYNTH]), FakeService(_first()))
    assert res["plan"]["gate"]["fallback"] == "synthesize"


def test_graph_only_claim_gets_its_endpoint():
    reg = EvidenceRegistry()
    seed = reg.register(cand(text=PUMP))
    linked = reg.register(cand(text="Strainer S-1 upstream", origin="graph_expanded",
                               via=[{"rel_type": "connected_to"}], uncertain=True), **{"from": seed})
    orphan = reg.register(cand(text="Orphan", origin="graph_expanded"))
    g = gate({"answer": "S-1 [E2]", "claims": [claim("S-1 is upstream", linked, basis="inferred")]}, reg)
    assert g.ok and g.added_endpoints == [seed] and g.final["claims"][0]["evidence"] == [linked, seed]
    assert not gate({"answer": "x", "claims": [claim("orphan", orphan)]}, reg).ok


def test_abstention_and_conflicts_render():
    reg = EvidenceRegistry()
    a, b = reg.register(cand(text="50 m3/h")), reg.register(cand(text="45 m3/h"))
    g = gate({"answer": "Not stated.", "claims": [], "insufficient_evidence": True,
              "unresolved": ["design pressure"]}, reg)
    assert g.ok
    text, cites, _ = render(g.final, reg)
    assert "**Not resolved**" in text and cites == []
    f = normalize_final({"answer": "Capacity differs", "claims": [{"text": "50 m3/h", "evidence": "E1"},
                                                                   {"text": "45", "evidence": [2]}],
                         "conflicts": [{"text": "datasheet [E1] vs schedule [E2]"}]})
    g = gate(f, reg)
    text, cites, nmap = render(g.final, reg)
    assert nmap == {a: 1, b: 2} and "- 50 m3/h [1]" in text and "datasheet [1] vs schedule [2]" in text


def test_deep_agent_failure_falls_back_to_synthesize(monkeypatch):
    def boom(self, st):
        raise RuntimeError("deepagents exploded")

    monkeypatch.setattr(ag._Run, "_deep_agent", boom)
    steps: list[dict] = []
    res = _ask(ScriptedClient([SYNTH]), FakeService(_first()), steps)
    assert res["plan"]["mode"] == "deterministic" and "deepagents exploded" in res["plan"]["agent_error"]
    assert res["answer"] == SYNTH["answer"] and res["plan"]["gate"]["fallback"] == "synthesize"
    assert steps[-1]["tool"] == "citation_gate" and "deterministic" in steps[-1]["summary"]


def test_unusable_model_output_falls_back():
    res = _ask(ScriptedClient(["", "", SYNTH]), FakeService(_first()))
    assert res["plan"]["mode"] == "deterministic" and "unusable" in res["plan"]["agent_error"]
    assert res["answer"] == SYNTH["answer"]


def test_provider_down_gives_extractive_and_missing_provider_raises(monkeypatch):
    from eidos.providers.openai_compat import ProviderError

    err = ProviderError("HTTP 503", retryable=True)
    res = _ask(ScriptedClient(default=err), FakeService(_first()))
    assert res["plan"]["gate"]["fallback"] == "extractive" and "[1]" in res["answer"]
    import eidos.providers as prov

    def missing(p):
        raise ValueError("provider not configured/active: default_llm")

    monkeypatch.setattr(prov, "get_chat_client", missing)
    with pytest.raises(ValueError):
        ag.answer_question("q", version_ids=[str(uuid.uuid4())], options={"service": FakeService([])})


def test_inspect_visual_adds_a_vision_handle(monkeypatch):
    monkeypatch.setattr(rt, "load_image_png", lambda page_id, bbox=None, max_side=1280: b"\x89PNG fake")
    vision = ScriptedClient(default={"observation": "Nameplate reads 50 m3/h", "answer_visible": True,
                                     "confidence": 0.9})
    client = ScriptedClient([tool("inspect_visual", handle="E2", question="capacity on nameplate?"),
                             tool("inspect_visual", handle="E2", question="again"),
                             tool("inspect_visual", handle="E2", question="third"),
                             final("The drawing shows 50 m3/h [E4].",
                                   [claim("nameplate shows 50 m3/h", "E4", basis="drawing_shows")])])
    res = _ask(client, FakeService(_first()), options={"vision_client": vision})
    assert res["plan"]["gate"]["ok"] and len(vision.calls) == 2  # max 2 per answer
    c = res["citations"][0]
    assert c["evidence_kind"] == "vision_observation" and c["status"] == "inferred" and c["basis"] == "drawing_shows"
    assert c["snippet"] == "Nameplate reads 50 m3/h"
    img = vision.calls[0]["messages"][1]["content"][1]
    assert img["type"] == "image_url" and img["image_url"]["url"].startswith("data:image/png;base64,")
    tool_msgs = json.dumps(client.calls[3]["messages"])
    assert "limit reached" in tool_msgs


def test_registry_cap_and_tool_output_bounds(monkeypatch):
    reg = EvidenceRegistry(cap=3)
    hs = [reg.register(cand(text=str(i))) for i in range(5)]
    assert hs == ["E1", "E2", "E3", None, None] and reg.full
    c = cand(text="x")
    assert reg.register(c) is None
    ctx = rt.ToolContext(service=FakeService([], text_hits=[cand(text="y" * 5000) for _ in range(30)]),
                         registry=EvidenceRegistry(), version_ids=["v"])
    tools = rt.build_tools(ctx)
    out = tools["search_text"].invoke({"query": "y", "top_k": 10})
    assert len(out) <= rt.MAX_OUTPUT and len(ctx.registry) == 10
    with pytest.raises(Exception):  # noqa: B017 - pydantic rejects top_k > 10
        tools["search_text"].invoke({"query": "y", "top_k": 50})
    monkeypatch.setitem(__import__("sys").modules, "eidos.kb.lookup", None)  # package D absent
    monkeypatch.setitem(__import__("sys").modules, "eidos.domain.lookup", None)
    assert tools["kb_lookup"].invoke({"term": "PSV"}).startswith("not available")
    assert tools["domain_lookup"].invoke({"handles": ["E1"]}).startswith("not available")
    assert "unknown handle" in tools["get_object_evidence"].invoke({"handle": "E77"})


def test_real_candidate_maps_to_a_chat_citation():
    ev = pytest.importorskip("eidos.rag.evidence")
    from eidos.api.chat import build_source

    oid, pid = uuid.uuid4(), str(uuid.uuid4())
    bbox = {"x0": 0.1, "y0": 0.2, "x1": 0.3, "y1": 0.4}
    res = {"object_id": str(oid), "object_type": "table_row", "page_number": 7, "printed_label": "7 of 9",
           "evidence": {"page_id": pid, "region": None}, "view": None, "bbox": bbox,
           "toc_node": {"id": None, "doc_number": "DS-01", "title": "Pump datasheet"}, "section": "DS-01",
           "section_path": [{"doc_number": "DS-01", "title": "Pump datasheet"}], "text": PUMP}
    c = ev.Candidate(ref=ev.EvidenceRef("object", oid), document_id=None, document_version_id=str(uuid.uuid4()),
                     doc_number="DS-01", document_title="Pump datasheet", page_id=pid, page_number=7,
                     pack_page_number=None, printed_label="7 of 9", region_id=None, bbox=bbox,
                     text=PUMP, channels={"lexical": {"rank": 1, "raw": 2.0}}, result=res)
    reg = EvidenceRegistry()
    h = reg.register(c)
    g = gate({"answer": f"Rated 50 m3/h [{h}].", "claims": [claim("rated", h)]}, reg)
    _text, cites, _ = render(g.final, reg)
    ct = cites[0]
    assert ct["object_id"] == str(oid) and ct["page_id"] == pid and ct["page_number"] == 7
    assert ct["evidence_kind"] == "text" and ct["basis"] == "text_states" and ct["channels"] == c.channels
    src = build_source(ct, 1, ct["document_version_id"])
    assert src["doc_number"] == "DS-01" and src["page_link"]["page"] == 7 and src["basis"] == "text_states"
    assert src["thumb_url"].startswith(f"/api/pages/{pid}/crop?") and "max_side=320" in src["thumb_url"]
    assert src["channels"] == ["lexical"] and src["graph_link"]["kind"] == "object"
