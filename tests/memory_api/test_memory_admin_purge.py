"""Admin processing settings expose the profile `memory` block; deleting a document's last version purges its pack
memory (kept while other versions remain)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from eidos.db.models import ProcessingProfile
from eidos.db.session import session_scope
from eidos.memory import service as m


def _active_memory_block() -> dict:
    with session_scope() as s:
        row = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                       ProcessingProfile.active.is_(True))
                       .order_by(ProcessingProfile.version.desc()).limit(1))
        return dict((row.settings or {}).get("memory") or {})


def test_settings_read_defaults(client, fresh_profiles):
    mem = client.get("/api/admin/settings").json()["memory"]
    d = m.DEFAULTS
    assert mem == {"enabled": d["enabled"], "agent_proposals": d["agent_proposals"],
                   "auto_activate_from_hitl": d["auto_activate_from_hitl"],
                   "max_entry_chars": d["max_entry_chars"], "max_chars_per_scope": d["max_chars_per_scope"],
                   "max_proposals_per_answer": d["max_proposals_per_answer"],
                   "conversation": {"enabled": d["conversation"]["enabled"]},
                   "copilot": {k: d["copilot"][k] for k in ("plan_hints", "learn_from_schema",
                                                            "learn_from_corrections", "learn_from_aliases")}}


def test_settings_missing_keys_use_defaults(client, fresh_profiles):
    from eidos.ui_data.write import new_profile_version

    with session_scope() as s:
        row = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                       ProcessingProfile.active.is_(True))
                       .order_by(ProcessingProfile.version.desc()).limit(1))
        settings = dict(row.settings or {})
    settings.pop("memory", None)
    new_profile_version("generic", settings, actor="test")
    mem = client.get("/api/admin/settings").json()["memory"]
    assert mem["max_entry_chars"] == m.DEFAULTS["max_entry_chars"] and mem["enabled"] is m.DEFAULTS["enabled"]
    # an unrelated save does not invent a memory block
    client.put("/api/admin/settings", json={"workers": 3})
    assert _active_memory_block() == {}


def test_settings_round_trip(client, fresh_profiles):
    before_block = _active_memory_block()
    before = client.get("/api/admin/settings").json()
    r = client.put("/api/admin/settings", json={"memory": {
        "enabled": True, "agent_proposals": False, "max_entry_chars": 450, "max_proposals_per_answer": 1,
        "conversation": {"enabled": False}, "copilot": {"learn_from_corrections": False}}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["profile_version"] == before["profile_version"] + 1
    mem = out["memory"]
    assert mem["enabled"] is True and mem["agent_proposals"] is False and mem["max_entry_chars"] == 450
    assert mem["max_proposals_per_answer"] == 1 and mem["conversation"] == {"enabled": False}
    assert mem["copilot"]["learn_from_corrections"] is False and mem["copilot"]["plan_hints"] is True
    assert client.get("/api/admin/settings").json()["memory"] == mem
    block = _active_memory_block()
    # untouched keys of the block are kept (scopes, patterns, header, conversation.max_turns, ...)
    for k in ("scopes", "reject_value_patterns", "user_header", "default_user", "max_chars_per_scope"):
        assert block[k] == before_block[k]
    assert block["conversation"]["max_turns"] == before_block["conversation"]["max_turns"]
    # the service reads the saved block
    with session_scope() as s:
        cfg = m.settings(s)
    assert cfg["enabled"] is True and cfg["max_entry_chars"] == 450
    # other processing fields unchanged
    after = client.get("/api/admin/settings").json()
    for k in ("vision_extraction", "workers", "chat_use_llm", "visual_indexing", "default_chat_engine"):
        assert after[k] == before[k]
    # the new limit applies to the memory API
    r = client.post("/api/memory/entries", json={"scope_kind": "user", "scope_key": "limits",
                                                  "content": "y" * 451})
    assert r.status_code == 422
    # an identical save creates no new version
    same = client.put("/api/admin/settings", json={"memory": {"enabled": True}}).json()
    assert same["profile_version"] == out["profile_version"]
    assert client.put("/api/admin/settings", json={"memory": {"max_entry_chars": 0}}).status_code == 422


@pytest.fixture()
def no_qdrant(monkeypatch):
    from eidos.api.routers import documents

    monkeypatch.setattr(documents, "_purge_visual_points", lambda version_id: None)


def _pack_notes(doc_id: str) -> int:
    with session_scope() as s:
        return m.list_entries(s, scope_kind="pack", scope_key=doc_id)["total"]


def test_purge_on_last_version_only(client, make_document, no_qdrant):
    doc_id, vids = make_document(2)
    other_doc, other_vids = make_document(1)
    with session_scope() as s:
        m.create(s, m.Scope("pack", doc_id), "Tank drawings are numbered 020-T-1xxx.")
        m.propose(s, m.Scope("pack", doc_id), "Nozzle schedules sit on the GA sheet.")
        m.create(s, m.Scope("pack", other_doc), "Pipe racks are on the 3xx series.")
    assert _pack_notes(doc_id) == 2
    assert client.delete(f"/api/documents/{vids[0]}").status_code == 204
    assert _pack_notes(doc_id) == 2  # another version remains: kept
    assert client.delete(f"/api/documents/{vids[1]}").status_code == 204
    assert _pack_notes(doc_id) == 0  # last version: purged
    assert _pack_notes(other_doc) == 1  # other documents untouched
    assert client.delete(f"/api/documents/{other_vids[0]}").status_code == 204
    assert _pack_notes(other_doc) == 0
