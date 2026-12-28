"""Agent memory in the Evidence agent (package A, docs/MEMORY_CONTRACTS.md): memory off changes nothing; memory on
puts AGENTS.md into the system prompt THROUGH the EidosChatModel JSON-action shim and exposes read_file for
/memories/** only; propose_memory; the citation gate never accepts memory; conversation memory (summary, carried
citations as retrieval seeds, purge on chat delete); the read-only backend. Fake retrieval + scripted model only."""

from __future__ import annotations

import json
import re
import uuid

import pytest
import yaml
from mem_a_support import SEED_ROOT, set_memory
from rag_fakes import FakeService, ScriptedClient, cand, claim, final, tool

from eidos.db.session import session_scope
from eidos.memory import service as ms
from eidos.rag import agent as ag

PUMP = "Pump P-101 rated capacity 50 m3/h at 4 bar."
NOTE = "Tank fabrication drawings are numbered 020-T-1xxx."
SYNTH = {"answer": "Pump P-101 is rated 50 m3/h [1].", "citations": [1], "insufficient_evidence": False}
# the main agent's tools as they are today (memory off): eidos.rag.tools + the deepagents `task` tool
TODAY_TOOLS = sorted(["domain_lookup", "get_coverage", "get_graph_neighbors", "get_object_evidence",
                      "get_page_or_crop", "get_section_pages", "inspect_visual", "kb_lookup", "search_exact_identifier",
                      "search_text", "search_visual", "task"])
HIDDEN_FS = ("ls", "write_file", "edit_file", "glob", "grep", "execute", "delete", "write_todos")


def _first(**kw):
    return [cand(text=PUMP, title="Pump datasheet", **kw), cand(text="Motor 15 kW, 400 V.", **kw)]


def _ask(client, service, vid, question="What is the capacity of pump P-101?", **options):
    return ag.answer_question(question, version_ids=[vid],
                              options={"service": service, "llm_client": client, **options})


def _system(call) -> str:
    m = call["messages"][0]
    assert m["role"] == "system"
    return m["content"]


def _user(call) -> str:
    return next(m["content"] for m in call["messages"] if m["role"] == "user")


def _tool_names(call) -> list[str]:
    """Tools the model is offered in JSON-action mode (the shim's tools instruction in the system message)."""
    text = _system(call).split("\nTools:\n", 1)[1]
    return sorted(re.findall(r"^- ([A-Za-z_]+)\(", text, re.MULTILINE))


def _note(scope, content=NOTE, topic="numbering"):
    with session_scope() as s:
        return ms.create(s, scope, content, topic=topic, actor="test")


# ---------------------------------------------------------------------------------------------- memory off
def test_memory_off_changes_nothing(clean_memory, version, monkeypatch):
    """Memory exists in the DB but memory.enabled is false: the model sees exactly today's prompt and tools, with or
    without a chat memory context, and no memory row is read or written."""
    vid = version["version_id"]
    _note(ms.Scope("pack", version["document_id"]))
    _note(ms.Scope("global", "global"), "COT means the crude oil tank farm.", "abbreviations")
    with session_scope() as s:
        ms.put_thread_summary(s, "chat-off", "Earlier questions: pump P-101.")

    def forbidden(*a, **k):
        raise AssertionError("memory read while memory is off")

    for fn in ("scopes_for", "render", "memory_version", "thread_summary", "put_thread_summary", "propose"):
        monkeypatch.setattr(ms, fn, forbidden)
    reply = final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])
    a, b = ScriptedClient([reply]), ScriptedClient([reply])
    ra = _ask(a, FakeService(_first()), vid)
    rb = _ask(b, FakeService(_first()), vid, memory={"thread_id": "chat-off", "user": "alice", "question": "q"})
    assert a.calls[0]["messages"] == b.calls[0]["messages"]  # identical prompts
    assert _tool_names(a.calls[0]) == TODAY_TOOLS  # identical tool list (no read_file, no propose_memory)
    sysmsg = _system(a.calls[0])
    assert "agent_memory" not in sysmsg and NOTE not in sysmsg and "Conversation context" not in _user(a.calls[0])
    assert ra["plan"]["memory"] == rb["plan"]["memory"] == ag.MEMORY_OFF
    assert ra["answer"] == rb["answer"] == "Rated 50 m3/h [1]."
    monkeypatch.undo()
    with session_scope() as s:
        assert ms.thread_summary(s, "chat-off")["version"] == 1  # untouched


# ---------------------------------------------------------------------------------------------- memory on
def test_memory_on_agents_md_reaches_the_model_through_the_shim(memory_on, version):
    vid, doc = version["version_id"], version["document_id"]
    _note(ms.Scope("pack", doc))
    client = ScriptedClient([final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])])
    res = _ask(client, FakeService(_first()), vid)
    call = client.calls[0]
    sysmsg = _system(call)
    # MemoryMiddleware's SystemMessage content blocks are flattened by the shim into the one system message
    assert "<agent_memory>" in sysmsg and "/memories/pack/AGENTS.md" in sysmsg and NOTE in sysmsg
    assert "NOT evidence" in sysmsg and "never cite it" in sysmsg
    assert "edit_file" not in sysmsg  # the deepagents default (writable memory) prompt is replaced
    # the JSON-action tools instruction (same system message) offers read_file + propose_memory, nothing else new
    assert _tool_names(call) == sorted([*TODAY_TOOLS, "read_file", "propose_memory"])
    assert not set(HIDDEN_FS) & set(_tool_names(call))
    mem = res["plan"]["memory"]
    assert mem["enabled"] is True and mem["files"] == ["/memories/pack/AGENTS.md"] and mem["version"] != "none"
    assert mem["proposals"] == [] and res["plan"]["mode"] == "agent" and res["answer"] == "Rated 50 m3/h [1]."
    # sub-agents never get memory or file tools: their harness profile is unchanged
    with session_scope() as s:
        assert ms.memory_version(s, ms.scopes_for(s, version_ids=[vid], cfg=ms.settings(s))) == mem["version"]


def test_read_file_only_under_memories(memory_on, version):
    set_memory(enabled=True, max_chars_per_scope=330)
    vid, doc = version["version_id"], version["document_id"]
    _note(ms.Scope("pack", doc), "Isometric BOM tables sit bottom-right of the sheet. " + "y" * 120, "tables")
    _note(ms.Scope("pack", doc), "Tank drawings are numbered 020-T-1xxx; the sheet suffix follows a slash. "
          + "z" * 120, "numbering")
    client = ScriptedClient([tool("read_file", file_path="/memories/pack/AGENTS.md"),
                             tool("read_file", file_path="/memories/pack/tables.md"),
                             tool("read_file", file_path="/large_tool_results/anything"),
                             tool("read_file", file_path="/memories/../etc/passwd"),
                             final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])])
    res = _ask(client, FakeService(_first()), vid)
    files = res["plan"]["memory"]["files"]
    assert "/memories/pack/AGENTS.md" in files and "/memories/pack/tables.md" in files
    results = [json.dumps(c["messages"]) for c in client.calls[1:5]]
    assert "Tool result (read_file)" in results[0] and "More notes" in results[0]
    assert "BOM tables sit bottom-right" in results[1]
    assert "permission denied for read on /large_tool_results/anything" in results[2]
    assert "Error" in results[3] and "root:" not in results[3]
    assert res["plan"]["mode"] == "agent" and res["plan"]["gate"]["ok"]


def test_backend_is_read_only_and_permissions_refuse_writes():
    from deepagents.middleware.filesystem import _check_fs_permission

    from eidos.memory.backend import MemoryFilesBackend, memory_backend

    files = {"/memories/pack/AGENTS.md": "# Memory (pack)\n- tanks are 020-T-1xxx\n",
             "/memories/pack/tables.md": "# tables\n- BOM bottom-right\n"}
    b = MemoryFilesBackend(files)
    assert [e["path"] for e in b.ls("/").entries] == ["/pack/"]
    assert b.read("/memories/pack/AGENTS.md").file_data["content"].endswith("020-T-1xxx\n")
    assert b.read("/pack/nope.md").error
    c = memory_backend(files)
    assert sorted(e["path"] for e in c.ls("/memories/pack").entries) == sorted(files)
    assert sorted(m["path"] for m in c.glob("*.md", "/memories/").matches) == sorted(files)
    assert [m["path"] for m in c.grep("BOM", "/memories/").matches] == ["/memories/pack/tables.md"]
    assert c.download_files(["/memories/pack/AGENTS.md"])[0].content.startswith(b"# Memory")
    assert c.download_files(["/memories/user/AGENTS.md"])[0].error == "file_not_found"
    assert "read-only" in c.write("/memories/pack/new.md", "x").error
    assert "read-only" in c.edit("/memories/pack/AGENTS.md", "tanks", "pipes").error
    assert "read-only" in c.delete("/memories/pack/AGENTS.md").error
    assert c.upload_files([("/memories/pack/x.md", b"x")])[0].error == "permission_denied"
    assert c.read("/memories/pack/AGENTS.md").file_data["content"] == files["/memories/pack/AGENTS.md"]
    perms = ag._memory_permissions()
    assert _check_fs_permission(perms, "read", "/memories/pack/AGENTS.md") == "allow"
    assert _check_fs_permission(perms, "read", "/notes.md") == "deny"
    assert _check_fs_permission(perms, "write", "/memories/pack/AGENTS.md") == "deny"


# ---------------------------------------------------------------------------------------------- propose_memory
def test_propose_memory_creates_proposals_refuses_values_and_respects_the_cap(memory_on, version):
    set_memory(enabled=True, max_proposals_per_answer=1)
    vid, doc = version["version_id"], version["document_id"]
    first = [cand(text=PUMP, document_version_id=vid), cand(text="Motor 15 kW.", document_id=doc)]
    client = ScriptedClient([
        tool("propose_memory", note="Pump capacity is rated 50 m3/h.", topic="values", handle="E1"),
        tool("propose_memory", note="Pump duty points sit in the datasheet table under 'Operating'.",
             topic="Tables", handle="E1"),
        tool("propose_memory", note="Motor data is in the electrical load list.", topic="tables", handle="E2"),
        tool("propose_memory", note="anything", handle="E99"),
        final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])])
    res = _ask(client, FakeService(first), vid)
    results = [json.dumps(c["messages"]) for c in client.calls[1:5]]
    assert "not saved" in results[0] and "never values" in results[0]  # value refused, does not use the cap
    assert "proposed for review" in results[1]
    assert "limit reached" in results[2] and "limit reached" in results[3]
    assert res["answer"] == "Rated 50 m3/h [1]." and res["plan"]["gate"]["ok"]  # the answer is not altered
    props = res["plan"]["memory"]["proposals"]
    assert len(props) == 1
    with session_scope() as s:
        e = ms.get(s, props[0])
        assert e["status"] == "proposed" and e["scope_kind"] == "pack" and e["scope_key"] == doc
        assert e["topic"] == "tables" and e["source"]["kind"] == "agent_proposal"
        refs = e["source"]["refs"]
        assert refs["handle"] == "E1" and refs["version_id"] == vid and refs["page_id"] == first[0].page_id
        assert refs["question"] == "What is the capacity of pump P-101?"
        assert ms.render(s, [ms.Scope("pack", doc)]) == {}  # a proposal is never active by itself
        assert ms.list_entries(s, scope_kind="pack", scope_key=doc)["total"] == 1


def test_propose_memory_switch_off(memory_on, version):
    set_memory(enabled=True, agent_proposals=False)
    client = ScriptedClient([final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])])
    _ask(client, FakeService(_first()), version["version_id"])
    assert "propose_memory" not in _tool_names(client.calls[0])


# ---------------------------------------------------------------------------------------------- citation gate
def test_citation_gate_never_accepts_memory(memory_on, version):
    vid, doc = version["version_id"], version["document_id"]
    _note(ms.Scope("pack", doc))
    bad = final("Tanks are numbered 020-T-1xxx [/memories/pack/AGENTS.md].",
                [claim("tanks are numbered 020-T-1xxx", "/memories/pack/AGENTS.md", "memory", "M1")])
    client = ScriptedClient([bad, bad["final"], SYNTH])
    res = _ask(client, FakeService(_first()), vid)
    g = res["plan"]["gate"]
    assert g["first"]["ok"] is False and g["ok"] is False and g["fallback"] == "synthesize"
    assert res["plan"]["mode"] == "deterministic" and res["answer"] == SYNTH["answer"]
    assert all(re.fullmatch(r"E\d+", c["handle"] or "") for c in res["citations"])
    assert not any("memories" in json.dumps(c) for c in res["citations"])
    # the fallback answer is built from evidence only: no memory text in its prompt
    assert NOTE not in json.dumps(client.calls[-1]["messages"])


def test_gate_unit_memory_is_not_a_handle():
    from eidos.rag.citations import gate
    from eidos.rag.tools import EvidenceRegistry

    reg = EvidenceRegistry()
    reg.register(cand(text=PUMP))
    for ev in (["/memories/global/AGENTS.md"], ["memory"], ["M1"]):
        assert not gate({"answer": "x", "claims": [claim("x", *ev)], "insufficient_evidence": False}, reg).ok


# ---------------------------------------------------------------------------------------------- conversation
class CarryService(FakeService):
    def __init__(self, first, objects: dict, idents: dict | None = None):
        super().__init__(first)
        self.objects, self.idents = objects, idents or {}

    def get_object_evidence(self, ref):
        self.calls.append(("get_object_evidence", str(ref)))
        c = self.objects.get(str(ref))
        return {"candidate": c, "evidence": []} if c else {"error": "reference not found"}

    def search_exact_identifier(self, identifier, filters=None, top_k=10):
        self.calls.append(("search_exact_identifier", identifier))
        return list(self.idents.get(identifier, []))[:top_k]


def test_conversation_summary_follow_up_and_seeds(memory_on, version):
    vid = version["version_id"]
    chat = f"chat-{uuid.uuid4().hex[:8]}"
    pump = cand(text=PUMP, title="Pump datasheet", doc_number="DS-101")
    r1 = _ask(ScriptedClient([final("Pump P-101 is rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])]),
              FakeService([pump, cand(text="Motor 15 kW.")]), vid,
              memory={"thread_id": chat, "question": "What is the capacity of pump P-101?"})
    assert r1["plan"]["memory"]["conversation"] is False
    with session_scope() as s:
        t1 = ms.thread_summary(s, chat)
    assert t1["scope_kind"] == "thread" and t1["status"] == "active"
    assert "What is the capacity of pump P-101?" in t1["content"] and "P-101" in t1["content"]
    assert "50 m3/h" not in t1["content"]  # the summary names subjects, not values
    refs = t1["source"]["refs"]
    assert refs["citations"][0]["ref"] == f"object:{pump.ref.id}" and refs["citations"][0]["page"] == 3
    assert refs["citations"][0]["doc"] == "DS-101" and refs["identifiers"] == ["P-101"]

    # follow-up: the summary is context (not evidence) and the cited pump is looked up again as a handle
    again = cand(text=PUMP + " Rating: 4 bar design.", title="Pump datasheet", doc_number="DS-101")
    svc = CarryService([cand(text="Foundation plan general notes.")], {f"object:{pump.ref.id}": again})
    client = ScriptedClient([final("Its rating is 4 bar [E2].", [claim("rated 4 bar", "E2")])])
    r2 = _ask(client, svc, vid, question="and its rating?", memory={"thread_id": chat, "question": "and its rating?"})
    user = _user(client.calls[0])
    assert "Conversation context" in user and "NOT evidence" in user
    assert "What is the capacity of pump P-101?" in user and "DS-101 p.3" in user
    assert "[E2]" in user and "Rating: 4 bar design." in user  # the carried source is an evidence handle again
    assert ("get_object_evidence", f"object:{pump.ref.id}") in svc.calls
    assert ("search_exact_identifier", "P-101") in svc.calls
    mem = r2["plan"]["memory"]
    assert mem["conversation"] is True and mem["carried"] == ["E2"]
    assert r2["plan"]["gate"]["ok"] and r2["citations"][0]["snippet"].startswith("Pump P-101")
    assert any(st["tool"] == "conversation" for st in r2["plan"]["steps"])
    with session_scope() as s:
        t2 = ms.thread_summary(s, chat)
    assert t2["version"] == 2 and t2["source"]["refs"]["questions"] == ["What is the capacity of pump P-101?",
                                                                        "and its rating?"]
    # a regenerated answer does not repeat its question; max_turns bounds the list
    set_memory(enabled=True, conversation={"enabled": True, "max_turns": 2, "summary_chars": 1200,
                                           "carry_citations": 6})
    for q in ("and its rating?", "where is it installed?"):
        _ask(ScriptedClient([final("Shown on the skid [E1].", [claim("skid", "E1")])]),
             FakeService([cand(text="skid")]), vid, question=q, memory={"thread_id": chat, "question": q})
    with session_scope() as s:
        assert ms.thread_summary(s, chat)["source"]["refs"]["questions"] == ["and its rating?",
                                                                             "where is it installed?"]


def test_conversation_off_and_fallback_ignore_memory(memory_on, version):
    vid = version["version_id"]
    _note(ms.Scope("global", "global"), "COT means the crude oil tank farm.", "abbreviations")
    with session_scope() as s:
        ms.put_thread_summary(s, "chat-fb", "Earlier questions in this chat: pump P-101.",
                              refs={"citations": [{"doc": "DS-101", "ref": f"object:{uuid.uuid4()}"}],
                                    "identifiers": ["P-101"], "questions": ["pump P-101?"]})
    svc = CarryService(_first(), {})
    client = ScriptedClient([SYNTH])
    res = _ask(client, svc, vid, rag={"use_deep_agent": False}, memory={"thread_id": "chat-fb"})
    sent = json.dumps([c["messages"] for c in client.calls])
    assert "Conversation context" not in sent and "crude oil tank farm" not in sent
    assert not any(c[0] in ("get_object_evidence", "search_exact_identifier") for c in svc.calls)
    assert res["plan"]["mode"] == "deterministic" and res["plan"]["memory"]["carried"] == []
    # conversation memory switched off: no summary read, none written
    set_memory(enabled=True, conversation={"enabled": False})
    client = ScriptedClient([final("Rated 50 m3/h [E1].", [claim("rated 50 m3/h", "E1")])])
    _ask(client, FakeService(_first()), vid, memory={"thread_id": "chat-new"})
    assert "Conversation context" not in _user(client.calls[0])
    with session_scope() as s:
        assert ms.thread_summary(s, "chat-new") is None


# ---------------------------------------------------------------------------------------------- seeded prompts
def test_seeded_prompts_equal_code_defaults(db):
    data = yaml.safe_load((SEED_ROOT / "rag" / "agent.yaml").read_text())
    by = {p["prompt_key"]: p for p in data["prompts"]}
    assert by["rag_memory"]["system_prompt"].strip() == ag.MEMORY_SYSTEM.strip()
    assert by["rag_memory"]["user_prompt_template"].strip() == ag.CONVERSATION_USER.strip()
    assert by["rag_conversation_summary"]["user_prompt_template"].strip() == ag.CONVERSATION_SUMMARY.strip()
    assert "{agent_memory}" in ag._Run._memory_system(object.__new__(ag._Run))  # slot kept for MemoryMiddleware


@pytest.mark.parametrize("seeded", [True, False])
def test_memory_prompt_from_db_or_code(seeded, monkeypatch):
    if not seeded:
        import eidos.registry as reg

        monkeypatch.setattr(reg, "get_prompt", lambda *a, **k: None)
    system, user = ag._prompt("rag_memory", {"summary": "S", "citations": "C"}, ag.MEMORY_SYSTEM,
                              ag.CONVERSATION_USER)
    assert "{agent_memory}" in system and user.endswith("available): C") and "\nS\n" in user
