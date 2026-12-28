from __future__ import annotations

import pytest

from eidos.db.session import session_scope
from eidos.memory import service as m


def test_settings_defaults_match_seed():
    from tests_memory_seed import seed_memory_block

    seeded = seed_memory_block()
    with session_scope() as s:
        cfg = m.settings(s)
    for k, v in seeded.items():
        assert cfg[k] == v, k
    assert set(m.DEFAULTS) - {"preamble"} == set(seeded), "code DEFAULTS and seed memory block differ"
    assert seeded["reject_value_patterns"] == m.DEFAULTS["reject_value_patterns"]


def test_propose_is_not_active_and_dedupes():
    sc = m.Scope("pack", "doc-1")
    with session_scope() as s:
        a = m.propose(s, sc, "Tank fabrication drawings are numbered 020-T-1xxx.", topic="Numbering")
        b = m.propose(s, sc, "  Tank fabrication drawings are numbered   020-T-1xxx. ", topic="numbering")
        assert a["id"] == b["id"] and a["status"] == "proposed"
        assert m.get(s, a["id"])["hits"] == 2
        assert m.render(s, [sc]) == {}
        assert m.memory_version(s, [sc]) == "none"


def test_remember_activates_and_confirms_proposal():
    sc = m.Scope("template", "sig-abc")
    with session_scope() as s:
        p = m.propose(s, sc, "Column C of sheet GI holds the TFA1 location.")
        r = m.remember(s, sc, "Column C of sheet GI holds the TFA1 location.", source={"kind": "hitl_schema"})
        assert r["id"] == p["id"] and r["status"] == "active"
        files = m.render(s, [sc])
        assert "/memories/template/AGENTS.md" in files and "TFA1" in files["/memories/template/AGENTS.md"]
        assert "NOT evidence" in files["/memories/template/AGENTS.md"]


def test_review_transitions_and_version():
    sc = m.Scope("global", "global")
    with session_scope() as s:
        e = m.propose(s, sc, "MT means metric tonne in civil BOQs.")
        v0 = m.memory_version(s, [sc])
        a = m.review(s, e["id"], "approve", actor="admin", comment="ok")
        v1 = m.memory_version(s, [sc])
        assert a["status"] == "active" and v0 != v1
        with pytest.raises(m.MemoryConflict):
            m.review(s, e["id"], "reject")
        ed = m.review(s, e["id"], "edit", content="MT means metric tonne (one thousand kilograms) in civil BOQs.")
        assert ed["id"] == e["id"] and ed["version"] == a["version"] + 1
        assert m.memory_version(s, [sc]) != v1
        d = m.review(s, e["id"], "disable")
        assert d["status"] == "disabled" and m.memory_version(s, [sc]) == "none"
        assert [h["action"] for h in d["history"]] == ["create", "approve", "edit", "disable"]


def test_limits_and_scope_validation():
    with session_scope() as s:
        with pytest.raises(m.MemoryInputError):
            m.propose(s, m.Scope("user", "u1"), "x" * 601)
        with pytest.raises(m.MemoryInputError):
            m.propose(s, m.Scope("user", "u1"), "   ")
    with pytest.raises(m.MemoryInputError):
        m.Scope("tenant", "x")


def test_render_overflow_to_topic_files():
    sc = m.Scope("pack", "doc-big")
    cfg = {**m.DEFAULTS, "max_chars_per_scope": 400}
    with session_scope() as s:
        for t in ("alpha", "beta", "gamma"):
            m.remember(s, sc, f"{t} note " + "y" * 150, topic=t, cfg=cfg)
        files = m.render(s, [sc], cfg)
    main = files["/memories/pack/AGENTS.md"]
    assert len(main) < 600 and "More notes" in main
    assert any(p.endswith("/gamma.md") for p in files)


def test_thread_summary_and_purge():
    with session_scope() as s:
        m.put_thread_summary(s, "chat-1", "User asks about pump P-101 rating.", refs={"handles": ["E1"]})
        m.put_thread_summary(s, "chat-1", "User asks about P-101 rating and flow.")
        t = m.thread_summary(s, "chat-1")
        assert t["version"] == 2 and "flow" in t["content"]
        assert m.render(s, [m.Scope("thread", "chat-1")]) == {}  # threads are never long-term files
        assert m.purge_thread(s, "chat-1") == 1
        m.remember(s, m.Scope("pack", "doc-del"), "note to purge")
        assert m.purge_document(s, "doc-del") == 1
        assert m.list_entries(s, scope_kind="pack", scope_key="doc-del")["total"] == 0


def test_values_are_refused_for_agent_and_hitl_notes():
    sc = m.Scope("pack", "doc-v")
    with session_scope() as s:
        with pytest.raises(m.MemoryInputError, match="never values"):
            m.propose(s, sc, "The shell plate weight is 16368.51 kg.")
        with pytest.raises(m.MemoryInputError):
            m.remember(s, sc, "Answer was 430 MT.")
        ok = m.propose(s, sc, "Shell plate weights are in the table on drawing 020-T-1001, bottom right.")
        assert ok["status"] == "proposed"
        admin = m.create(s, m.Scope("global", "global"), "1 MT = 1000 kg.")
        assert admin["status"] == "active"
