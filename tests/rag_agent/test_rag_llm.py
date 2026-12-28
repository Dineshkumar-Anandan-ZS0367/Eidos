"""EidosChatModel: JSON-action tool calls, Gemma-style text calls, repair round, native tool calls, forced final,
message conversion, and use inside LangChain's create_agent (LangGraph). Scripted fake client only."""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool as lc_tool
from rag_fakes import ScriptedClient, result

from eidos.rag.llm import (
    EidosChatModel,
    StepBudget,
    extract_json,
    gemma_calls,
    parse_action,
    to_openai_messages,
)


@lc_tool
def search_text(query: str, top_k: int = 5) -> str:
    """Search the documents."""
    return f"[E1] hit for {query}"


@lc_tool
def get_coverage() -> str:
    """Index coverage."""
    return "all indexed"


def _bound(client, **kw):
    return EidosChatModel(client=client, native_tools=kw.pop("native", False), **kw).bind_tools([search_text,
                                                                                                  get_coverage])


def test_json_action_becomes_tool_call():
    c = ScriptedClient(['{"action": "tool", "tool": "search_text", "args": {"query": "pump"}}'])
    msg = _bound(c).invoke([HumanMessage(content="Which pump?")])
    assert msg.tool_calls and msg.tool_calls[0]["name"] == "search_text"
    assert msg.tool_calls[0]["args"] == {"query": "pump"} and msg.tool_calls[0]["id"].startswith("call_")
    call = c.calls[0]
    assert call["schema_name"] == "agent_action"
    assert call["schema"]["properties"]["tool"]["enum"] == ["get_coverage", "search_text"]
    assert call["schema"]["properties"]["action"]["enum"] == ["tool", "final"]
    assert "search_text(query: string, top_k?: integer)" in call["messages"][0]["content"]


def test_gemma_text_call_and_fenced_json():
    c = ScriptedClient(['Let me look.\ncall:search_text{query:<|"|>P-101 pump<|"|>, top_k: 3}',
                        'Sure:\n```json\n{"action": "final", "final": {"answer": "Done"}}\n```'])
    m = _bound(c)
    first = m.invoke([HumanMessage(content="q")])
    assert first.tool_calls[0]["args"] == {"query": "P-101 pump", "top_k": 3}
    second = m.invoke([HumanMessage(content="q")])
    assert not second.tool_calls and json.loads(second.content) == {"answer": "Done"}


def test_prose_is_a_final_answer():
    msg = _bound(ScriptedClient(["The pump is rated 50 m3/h."])).invoke([HumanMessage(content="q")])
    assert not msg.tool_calls and json.loads(msg.content) == {"answer": "The pump is rated 50 m3/h."}


def test_repair_round_then_success():
    c = ScriptedClient(['{"action": "tool", "tool": "drop_tables", "args": {}}',
                        '{"action": "tool", "tool": "search_text", "args": {"query": "valve"}}'])
    msg = _bound(c).invoke([HumanMessage(content="q")])
    assert msg.tool_calls[0]["args"] == {"query": "valve"}
    assert len(c.calls) == 2
    last_user = c.calls[1]["messages"][-1]
    assert last_user["role"] == "user" and "unknown tool 'drop_tables'" in last_user["content"]


def test_two_invalid_replies_give_a_failure_final():
    c = ScriptedClient(['{"action": "tool", "tool": "search_text", "args": {}}', ""])
    msg = _bound(c).invoke([HumanMessage(content="q")])
    assert not msg.tool_calls and msg.additional_kwargs.get("eidos_error") == "empty reply"
    d = json.loads(msg.content)
    assert d["insufficient_evidence"] is True and d["claims"] == []
    assert "missing required arguments: query" in c.calls[1]["messages"][-1]["content"]


def test_native_tool_calls():
    raw = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "abc", "type": "function", "function": {"name": "search_text", "arguments": '{"query": "x"}'}}]}}]}
    c = ScriptedClient([result("", None, raw)])
    msg = _bound(c, native=True).invoke([HumanMessage(content="q")])
    assert msg.tool_calls == [{"name": "search_text", "args": {"query": "x"}, "id": "abc", "type": "tool_call"}]
    assert c.calls[0]["schema"] is None and [t["function"]["name"] for t in c.calls[0]["kw"]["tools"]] == \
        ["search_text", "get_coverage"]


def test_native_from_provider_params():
    from types import SimpleNamespace

    class C(ScriptedClient):
        p = SimpleNamespace(params={"native_tools": True})

    c = C([result("call:get_coverage{}", None)])
    msg = EidosChatModel(client=c).bind_tools([search_text, get_coverage]).invoke([HumanMessage(content="q")])
    assert msg.tool_calls[0]["name"] == "get_coverage" and "tools" in c.calls[0]["kw"]


def test_budget_forces_the_final_action():
    budget = StepBudget(max_steps=1, wall_clock_s=60)
    c = ScriptedClient(['{"action": "tool", "tool": "get_coverage", "args": {}}',
                        '{"action": "final", "final": {"answer": "ok"}}'])
    m = _bound(c, budget=budget)
    assert m.invoke([HumanMessage(content="q")]).tool_calls
    msg = m.invoke([HumanMessage(content="q")])
    assert not msg.tool_calls and budget.forced == 1
    assert c.calls[1]["schema"]["properties"]["action"]["enum"] == ["final"]
    assert "step budget is used up" in c.calls[1]["messages"][0]["content"]


def test_message_conversion_alternates_roles():
    msgs = [SystemMessage(content="sys"), HumanMessage(content="q"),
            AIMessage(content="", tool_calls=[{"name": "search_text", "args": {"query": "a"}, "id": "c1"}]),
            ToolMessage(content="[E1] x", tool_call_id="c1", name="search_text"),
            SystemMessage(content="more rules")]
    out = to_openai_messages(msgs, native=False)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]
    assert out[0]["content"] == "sys\n\nmore rules"
    assert json.loads(out[2]["content"])["tool"] == "search_text" and "Tool result (search_text)" in out[3]["content"]
    nat = to_openai_messages(msgs, native=True)
    assert nat[2]["tool_calls"][0]["function"]["name"] == "search_text" and nat[3]["role"] == "tool"


def test_parsers():
    assert extract_json('noise {"a": {"b": "}"}} tail') == {"a": {"b": "}"}}
    assert gemma_calls("call:f{a:1,b:<|\"|>x<|\"|>}") == [("f", {"a": 1, "b": "x"})]
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"required": ["a"]}}}]
    assert parse_action('{"name": "f", "arguments": "{\\"a\\": 2}"}', tools) == {"type": "tool",
                                                                              "calls": [("f", {"a": 2})]}


def test_works_in_langchain_create_agent():
    from langchain.agents import create_agent

    c = ScriptedClient([{"action": "tool", "tool": "search_text", "args": {"query": "pump"}},
                        {"action": "final", "final": {"answer": "Pump P-101 [E1]"}}])
    agent = create_agent(EidosChatModel(client=c), [search_text, get_coverage], system_prompt="rules")
    out = agent.invoke({"messages": [HumanMessage(content="Which pump?")]}, config={"recursion_limit": 10})
    kinds = [type(m).__name__ for m in out["messages"]]
    assert kinds == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
    assert out["messages"][2].content == "[E1] hit for pump"
    assert json.loads(out["messages"][-1].content)["answer"] == "Pump P-101 [E1]"
