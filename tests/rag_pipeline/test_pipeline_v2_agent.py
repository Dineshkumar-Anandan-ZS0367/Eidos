"""answer_question with pipeline v2 end to end (fake RetrievalService, scripted LLM): the switch (profile / options /
chat message), the steps, the brief in the agent's prompt, citations through the unchanged gate, the census count
and the fallbacks. v1 stays the default."""

from __future__ import annotations

import json
import uuid

from pipeline_fakes import ChannelService, plan_reply, sheet, sub, tag_index
from rag_fakes import ScriptedClient, cand, claim, final, view

from eidos.rag import agent as ag
from eidos.rag.pipeline_v2 import V2_RULE, pipeline_of

PLAN_PROPS = "sub_questions"


def scripted(plan: dict | str, *finals):
    """Plan call -> `plan`; agent turns -> `finals` in order (the last one repeats)."""
    rest = list(finals)

    def reply(messages, schema, kw):
        if schema and PLAN_PROPS in (schema.get("properties") or {}):
            return plan if isinstance(plan, str) else json.dumps(plan)
        return json.dumps(rest.pop(0) if len(rest) > 1 else rest[0])

    return ScriptedClient(default=reply)


def _svc():
    page = str(uuid.uuid4())
    a = cand(text="P-101 rated capacity 50 m3/h", page_id=page, object_type="table_row")
    b = cand(text="Motor M-101 15 kW drives P-101")
    v = view("PUMP P-101 50 m3/h", page_id=page)
    return ChannelService(text={"capacity": [a], "motor": [b]}, ident={"P-101": [a]}, visual={"pump": [v]}), a, b, v


PLAN = plan_reply([sub("Rated capacity of P-101?", field="rated capacity", identifiers=["P-101"],
                       keywords=["capacity"], visual="pump P-101 on a P&ID"),
                   sub("Motor power of P-101?", field="motor power", keywords=["motor"])], tags=["P-101"])


def _ask(client, svc, steps=None, question="What is the capacity of pump P-101 and its motor power?", **opts):
    return ag.answer_question(question, version_ids=[str(uuid.uuid4())],
                              options={"service": svc, "llm_client": client, **opts},
                              on_step=steps.append if steps is not None else None)


def test_v1_stays_the_default():
    assert ag.DEFAULTS["pipeline"] == "v1"
    assert pipeline_of({}, None) == "v1" and pipeline_of({"pipeline": "v2"}, None) == "v2"
    assert pipeline_of({"pipeline": "v2"}, {"pipeline": "v1"}) == "v1" and pipeline_of({"pipeline": "x"}, {}) == "v1"
    svc, *_ = _svc()
    res = _ask(ScriptedClient([final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])]), svc)
    assert res["plan"]["pipeline"] == "v1" and "understand" not in res["plan"]


def test_v2_end_to_end_steps_brief_and_citations():
    svc, a, _b, _v = _svc()
    client = scripted(PLAN, final("P-101 is rated 50 m3/h [E1][E2]; its motor is 15 kW [E3].",
                                  [claim("rated 50 m3/h", "E1"), claim("shown on the P&ID", "E2", basis="drawing_shows"),
                                   claim("motor 15 kW", "E3")]))
    steps: list[dict] = []
    res = _ask(client, svc, steps, pipeline="v2")
    plan = res["plan"]
    assert plan["pipeline"] == "v2" and plan["mode"] == "agent" and plan["gate"]["ok"] is True
    tools = [s["tool"] for s in steps]
    assert tools[:2] == ["plan", "understand"]
    for t in ("fanout_retrieve", "consolidate", "citation_gate"):
        assert t in tools
    assert tools.index("understand") < tools.index("fanout_retrieve") < tools.index("consolidate")
    fan_steps = [s["summary"] for s in steps if s["tool"] == "fanout_retrieve"]
    assert fan_steps[0].startswith("sub-question 1 → graph 1 · text 1 · visual 1")
    assert any("visual 0" in s for s in fan_steps)  # sub-question 2: no visual hit is visible
    assert plan["understand"]["intent"] == "lookup" and len(plan["understand"]["sub_questions"]) == 2
    assert plan["fanout"]["sub_questions"][1]["channels"]["visual"]["hits"] == 0
    cons = plan["consolidation"]
    assert cons["sub_questions"][0]["handles"][:2] == ["E1", "E2"] and cons["stats"]["corroborated"] >= 2
    assert [c["handle"] for c in res["citations"]] == ["E1", "E2", "E3"]
    assert res["citations"][1]["evidence_kind"] == "drawing_view"
    # the agent saw the brief (prompt rag_agent unchanged) + the v2 rule, never raw ids
    agent_msgs = [c for c in client.calls if not (c["schema"] and PLAN_PROPS in c["schema"].get("properties", {}))]
    sent = json.dumps(agent_msgs[0]["messages"])
    assert "Sub-question 1: Rated capacity of P-101?" in sent and "corroborated" in sent
    assert V2_RULE[:60] in sent and str(a.ref.id) not in sent
    plan_call = next(c for c in client.calls if c["schema_name"] == "question_plan")
    assert "What is the capacity of pump P-101" in plan_call["messages"][1]["content"]


def test_v2_from_the_profile_setting():
    svc, *_ = _svc()
    client = scripted(PLAN, final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")]))
    res = _ask(client, svc, rag={"pipeline": "v2"})
    assert res["plan"]["pipeline"] == "v2" and res["answer"] == "Rated 50 m3/h [1]."


def test_v2_conflicts_and_gaps_reach_the_agent():
    a = cand(text="P-101 rated capacity 50 m3/h")
    b = cand(text="P-101 rated capacity 45 m3/h")
    svc = ChannelService(text={"capacity": [a, b]})
    p = plan_reply([sub("Rated capacity of P-101?", field="rated capacity", keywords=["capacity"]),
                    sub("Noise level of P-101?", field="noise", keywords=["noise"])], tags=["P-101"])
    client = scripted(p, final("Sources disagree: 50 m3/h [E1] or 45 m3/h [E2].",
                               [claim("50 m3/h", "E1"), claim("45 m3/h", "E2")],
                               conflicts=["50 vs 45 m3/h"], unresolved=["noise level"]))
    steps: list[dict] = []
    res = _ask(client, svc, steps, pipeline="v2")
    summaries = [s["summary"] for s in steps if s["tool"] == "consolidate"]
    assert any("conflict in sub-question 1" in s and "50 m3/h vs 45 m3/h" in s.replace("45 m3/h vs 50 m3/h",
                                                                                         "50 m3/h vs 45 m3/h")
               for s in summaries)
    assert any("gap: sub-question 2" in s for s in summaries)
    assert res["plan"]["consolidation"]["gaps"][0]["sub_question"] == 2
    sent = json.dumps(client.calls[-1]["messages"])
    assert "Possible conflicts" in sent and "Gaps (no evidence found)" in sent
    assert "Conflicts" in res["answer"] or "50 vs 45" in res["answer"]


def test_v2_count_uses_the_census(monkeypatch):
    from eidos.copilot import census as C

    cfg, _ = C.settings()
    pid = str(uuid.uuid4())
    idx = tag_index(C, "v1", {5: (pid, sheet("B068-020-02-DS-2016", [("020-PT/PI-1601", ["CRUDE"]),
                                                                       ("020-PT-1602", ["CRUDE"])]))}, cfg)
    monkeypatch.setattr(C, "tag_index", lambda v, g: idx)
    p = plan_reply([sub("How many pressure transmitters?", form="count", keywords=["pressure transmitter"])],
                   intent="count", form="count",
                   census={"countable": True, "devices": ["transmitter"], "variables": ["P"], "reason": "x"})
    client = scripted(p, final("There are 2 pressure transmitters [E1].", [claim("2 pressure transmitters", "E1")]))
    steps: list[dict] = []
    res = _ask(client, ChannelService(), steps, question="How many pressure transmitters are there?",
               pipeline="v2")
    census = res["plan"]["fanout"]["census"]
    assert census["applied"] and census["count"] == 2
    assert any(s["tool"] == "census" and "2 instrument(s)" in s["summary"] for s in steps)
    assert res["citations"][0]["handle"] == "E1" and res["citations"][0]["page_id"] == pid
    assert "2 instrument(s)" in json.dumps(client.calls[-1]["messages"])


def test_v2_plan_failure_still_answers():
    svc, *_ = _svc()
    client = scripted("not a plan", final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")]))
    steps: list[dict] = []
    res = _ask(client, svc, steps, question="What is the rated capacity of P-101?", pipeline="v2")
    assert res["plan"]["understand"]["source"] == "fallback"
    assert any("fallback plan" in s["summary"] for s in steps if s["tool"] == "understand")
    assert res["plan"]["gate"]["ok"] and res["answer"] == "Rated 50 m3/h [1]."


def test_v2_agent_failure_falls_back_to_the_deterministic_answer():
    svc, *_ = _svc()
    client = scripted(PLAN, {"answer": "x"})  # unusable agent output (not an action)

    def boom(*a, **k):
        raise RuntimeError("deepagents broke")

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(ag._Run, "_deep_agent", boom)
    try:
        res = _ask(client, svc, pipeline="v2")
    finally:
        mp.undo()
    assert res["plan"]["mode"] == "deterministic" and res["plan"]["pipeline"] == "v2"
    assert "deepagents broke" in res["plan"]["agent_error"]


def test_chat_message_override_reaches_the_engine(monkeypatch):
    from eidos.api import chat

    seen: dict = {}

    def fake(question, version_id, *, on_step=None, **kw):
        seen.update(kw)
        return {"answer": "ok", "citations": [], "answer_mode": "evidence_agent", "intent": None,
                "plan": {"mode": "agent", "pipeline": kw.get("options", {}).get("pipeline"), "steps": []}}

    monkeypatch.setattr(chat, "evidence_ask", fake)
    out = chat.answer("capacity of P-101?", [], None, engine="evidence", pipeline="v2", version_ids=["v"])
    assert seen["options"] == {"pipeline": "v2"} and out["meta"]["evidence"]["pipeline"] == "v2"
    seen.clear()
    chat.answer("capacity of P-101?", [], None, engine="evidence", version_ids=["v"])
    assert "options" not in seen


def test_chat_bodies_accept_a_pipeline():
    from pydantic import ValidationError

    from eidos.api.routers.chats import MessageBody, RegenerateBody

    assert MessageBody(content="x", pipeline="v2").pipeline == "v2"
    assert RegenerateBody().pipeline is None
    try:
        MessageBody(content="x", pipeline="v3")
        raise AssertionError("v3 accepted")
    except ValidationError:
        pass


def test_eval_has_an_agent_v2_mode(monkeypatch):
    from eidos.rag import eval as ev

    assert "agent_v2" in ev.ALL_MODES
    seen = {}
    monkeypatch.setattr(ag, "answer_question", lambda q, v, options=None: seen.setdefault("o", options) or {
        "citations": [], "plan": {}, "answer": ""})
    runners = ev.default_runners("vid-x", ["agent", "agent_v2"])
    runners["agent_v2"]({"question": "q"}, 3)
    assert seen["o"] == {"pipeline": "v2"}


def test_admin_settings_expose_the_pipeline():
    from eidos.api.routers.admin import SettingsPut, settings_out

    assert settings_out({"rag": {"pipeline": "v2"}}, 1)["evidence_pipeline"] == "v2"
    assert settings_out({}, 1)["evidence_pipeline"] == "v1"
    assert SettingsPut(evidence_pipeline="v2").evidence_pipeline == "v2"
