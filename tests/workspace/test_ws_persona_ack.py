"""The assistant persona ("Roddy"), files-only upload acknowledgement and the "file is ready" note."""

from __future__ import annotations

from sqlalchemy import text
from test_ws_chat_attachments import _attach, asked  # noqa: F401 - fixture re-export

from eidos.api import persona
from eidos.db.session import session_scope


def _send(client, chat_id, content):
    r = client.post(f"/api/chats/{chat_id}/messages", params={"stream": "false"}, json={"content": content})
    assert r.status_code == 200, r.text
    return r.json()


def test_small_talk_and_identity_answered_by_roddy(client, asked):  # noqa: F811
    c = client.post("/api/chats", json={}).json()
    for q in ("Hi", "What is your name?", "Which model are you?", "are you chatgpt?"):
        out = _send(client, c["id"], q)["assistant_message"]
        assert "Roddy" in out["content"], (q, out["content"])
        assert out["meta"]["answer_mode"] == "persona" and out["sources"] == []
    assert not asked  # no document search for chit-chat
    _send(client, c["id"], "What is the design pressure of V-101?")
    assert asked and "Roddy" in asked[-1]["instructions"]  # real questions carry the persona instruction


def test_persona_name_from_env(monkeypatch):
    monkeypatch.setenv("EIDOS_ASSISTANT_NAME", "Ava")
    assert "Ava" in persona.small_talk("who are you")
    assert persona.small_talk("What is the minimum wall thickness?") is None


def test_files_only_message_gets_upload_ack_and_ready_note(client, fake_launch, asked):  # noqa: F811
    c = client.post("/api/chats", json={}).json()
    att = _attach(client, c["id"], "pump-spec.pdf")["attachments"][0]
    assert client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                       json={"content": ""}).status_code == 200
    d = client.get(f"/api/chats/{c['id']}").json()
    user, ack = d["messages"][-2], d["messages"][-1]
    assert user["role"] == "user" and user["content"] == "" and user["attachments"][0]["filename"] == "pump-spec.pdf"
    assert ack["meta"]["answer_mode"] == "upload_ack" and "pump-spec.pdf" in ack["content"]
    assert "frozen" in ack["content"].lower() and not asked
    assert d["title"].lower().startswith("pump-spec")
    # nothing new to acknowledge: an empty message is refused
    assert client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                       json={"content": ""}).status_code == 422
    # the run finishes -> reading the chat posts one "ready" note, only once
    with session_scope() as s:
        s.execute(text("UPDATE pipeline_runs SET state = 'completed', finished_at = now() "
                       "WHERE document_version_id = :v"), {"v": att["version_id"]})
    msgs = client.get(f"/api/chats/{c['id']}").json()["messages"]
    ready = [m for m in msgs if m["meta"].get("answer_mode") == "ready_ack"]
    assert len(ready) == 1 and "is ready" in ready[0]["content"]
    again = client.get(f"/api/chats/{c['id']}").json()["messages"]
    assert len([m for m in again if m["meta"].get("answer_mode") == "ready_ack"]) == 1
