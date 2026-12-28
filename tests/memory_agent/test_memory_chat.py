"""Conversation memory through /api/chats: the Evidence engine gets {thread_id, user, question} only when memory is
on (TOC engine and memory off: unchanged calls); the running summary is stored by a real answer_question run (fake
retrieval + scripted model) and purged when the chat is deleted (single and bulk)."""

from __future__ import annotations

import pytest
from rag_fakes import FakeService, ScriptedClient, cand, claim, final

from eidos.api import chat
from eidos.db.session import session_scope
from eidos.memory import service as ms
from eidos.rag import agent as ag

PUMP = "Pump P-101 rated capacity 50 m3/h at 4 bar."


@pytest.fixture()
def recorder(monkeypatch):
    calls: dict[str, list] = {"evidence": [], "toc": []}

    def fake_ask(question, version_id, use_llm=None, **kw):
        calls["toc"].append({"question": question, **kw})
        return {"answer": f"TOC answer: {question}", "citations": [], "intent": "semantic_question",
                "answer_mode": "llm", "latency_ms": 1}

    def fake_evidence(question, version_id, *, on_step=None, **kw):
        calls["evidence"].append({"question": question, **kw})
        return {"answer": "Rated [1].", "citations": [], "intent": "semantic_question", "answer_mode": "evidence_agent",
                "latency_ms": 1, "plan": {"mode": "agent", "steps": [], "gate": {"ok": True}}}

    monkeypatch.setattr(chat, "ask", fake_ask)
    monkeypatch.setattr(chat, "evidence_ask", fake_evidence)
    return calls


def _post(client, chat_id, content, **headers):
    r = client.post(f"/api/chats/{chat_id}/messages", params={"stream": "false"}, json={"content": content},
                    headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_memory_off_passes_nothing(client, clean_memory, recorder):
    c = client.post("/api/chats", json={"engine": "evidence"}).json()
    _post(client, c["id"], "What is the capacity of pump P-101?", **{"X-Eidos-User": "alice"})
    assert "options" not in recorder["evidence"][0]  # the Evidence engine is called exactly as before


def test_memory_on_passes_thread_and_user_to_the_evidence_engine_only(client, memory_on, recorder):
    c = client.post("/api/chats", json={"engine": "evidence"}).json()
    _post(client, c["id"], "What is the capacity of pump P-101?", **{"X-Eidos-User": "alice"})
    _post(client, c["id"], "and its rating?")
    m1, m2 = (x["options"]["memory"] for x in recorder["evidence"])
    assert m1 == {"thread_id": c["id"], "user": "alice", "question": "What is the capacity of pump P-101?"}
    assert m2 == {"thread_id": c["id"], "user": "default", "question": "and its rating?"}
    assert recorder["evidence"][1]["question"] == "What is the capacity of pump P-101? and its rating?"
    t = client.post("/api/chats", json={"engine": "toc"}).json()  # the TOC engine (ask()) is unchanged
    _post(client, t["id"], "What is the capacity of pump P-101?")
    assert recorder["toc"] and all("options" not in x and "memory" not in x for x in recorder["toc"])
    # regenerate gets the same context
    msgs = client.get(f"/api/chats/{c['id']}").json()["messages"]
    am = [m for m in msgs if m["role"] == "assistant"][-1]
    r = client.post(f"/api/chats/{c['id']}/messages/{am['id']}/regenerate", params={"stream": "false"}, json={})
    assert r.status_code == 200 and recorder["evidence"][-1]["options"]["memory"]["thread_id"] == c["id"]


def test_summary_stored_by_the_agent_and_purged_on_delete(client, memory_on, version, monkeypatch):
    pump = cand(text=PUMP, title="Pump datasheet", doc_number="DS-101")

    def real_agent(question, version_id, *, on_step=None, **kw):  # answer_question with fakes, options kept
        opts = {**kw.pop("options", {}), "service": FakeService([pump]),
                "llm_client": ScriptedClient([final("Pump P-101 is rated 50 m3/h [E1].", [claim("rated", "E1")])])}
        return ag.answer_question(question, version_id, on_step=on_step, options=opts, **kw)

    monkeypatch.setattr(chat, "evidence_ask", real_agent)
    c = client.post("/api/chats", json={"engine": "evidence", "scope_version_id": version["version_id"]}).json()
    out = _post(client, c["id"], "What is the capacity of pump P-101?")
    assert out["assistant_message"]["meta"]["answer_mode"] == "evidence_agent"
    with session_scope() as s:
        t = ms.thread_summary(s, c["id"])
    assert t and "What is the capacity of pump P-101?" in t["content"]
    assert t["source"]["refs"]["citations"][0]["ref"] == f"object:{pump.ref.id}"
    assert client.delete(f"/api/chats/{c['id']}").status_code == 204
    with session_scope() as s:
        assert ms.thread_summary(s, c["id"]) is None


def test_bulk_delete_purges_conversation_memory(client, clean_memory):
    ids = [client.post("/api/chats", json={}).json()["id"] for _ in range(2)]
    with session_scope() as s:
        for i in ids:
            ms.put_thread_summary(s, i, "Earlier questions in this chat: pump P-101.")
        ms.create(s, ms.Scope("global", "global"), "COT means the crude oil tank farm.")
    r = client.delete("/api/chats", params={"confirm": "true"})
    assert r.status_code == 200 and r.json()["deleted"] >= 2
    with session_scope() as s:
        assert all(ms.thread_summary(s, i) is None for i in ids)
        assert ms.list_entries(s, scope_kind="global")["total"] == 1  # long-term memory is kept


def test_summary_keeps_no_answer_values(memory_on, monkeypatch):
    """Integration regression: identifier pattern 'standard' read 'is 16313.08' (answer words) as an identifier and
    carried the value into the thread summary. Answer identifiers must be printed in the cited evidence."""
    hits = {"What is the weight of the roof plate on drawing 020-T-2001?": ["020-T-2001"],
            "The roof plates on 020-T-2001 weigh is 16313.08 KG ; tank T-2001 cone roof.": [
                "020-T-2001", "is 16313.08", "T-2001"]}
    monkeypatch.setattr(ag, "_identifiers", lambda texts: [i for t in texts for i in hits.get(" ".join(t.split()), [])])
    mem = ag.AgentMemory(ms.DEFAULTS, [], {}, "none", thread_id="t-1", summary=None, question=None)
    result = {"answer": "The roof plates on 020-T-2001 weigh is 16313.08 KG [1]; tank T-2001 cone roof.",
              "citations": [{"snippet": "TANK T-2001 CONE ROOF 6 THK TOTAL WEIGHT OF ROOF PLATES 16313.08 KG",
                             "page_number": 2, "document_version_id": None}]}
    text, refs = ag.conversation_summary(mem, "What is the weight of the roof plate on drawing 020-T-2001?",
                                         result, registry=None)
    assert refs["identifiers"] == ["020-T-2001", "T-2001"]
    assert "16313" not in text and "16313" not in str(refs["subjects"])


def test_summary_keeps_identifiers_of_earlier_questions(memory_on, monkeypatch):
    """Turn 2 ('which page is it on?') still carries the drawing number the user named in turn 1."""
    hits = {"What is the weight of the roof plate on drawing 020-T-2001?": ["020-T-2001"]}
    monkeypatch.setattr(ag, "_identifiers", lambda texts: [i for t in texts for i in hits.get(" ".join(t.split()), [])])
    prior = {"source": {"refs": {"questions": ["What is the weight of the roof plate on drawing 020-T-2001?"]}}}
    mem = ag.AgentMemory(ms.DEFAULTS, [], {}, "none", thread_id="t-2", summary=prior, question=None)
    _, refs = ag.conversation_summary(mem, "And which page is it on?", {"answer": "Page 2 [1].", "citations": []},
                                      registry=None)
    assert refs["identifiers"] == ["020-T-2001"] and len(refs["questions"]) == 2
