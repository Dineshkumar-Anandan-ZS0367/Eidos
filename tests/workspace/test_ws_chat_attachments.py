"""Chat attachments: upload inside a chat, answer scope (explicit > attachments + project files > all), the
pending-files notice, project instructions. eidos.api.chat.ask is replaced by a recorder."""

from __future__ import annotations

import json
import sys

import pytest
from api_synth import make_pdf

from eidos.api import chat

ATT_KEYS = {"id", "version_id", "filename", "pages", "status", "frozen_at", "run", "message_id", "created_at"}


@pytest.fixture()
def asked(monkeypatch):
    calls: list[dict] = []

    def fake(question, version_id, use_llm=None, **kw):
        calls.append({"question": question, "version_id": version_id, "use_llm": use_llm, **kw})
        return {"answer": f"Answer to: {question}", "citations": [], "intent": "semantic_question",
                "answer_mode": "llm", "latency_ms": 3}

    monkeypatch.setattr(chat, "ask", fake)
    return calls


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        ev = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((ev["event"], json.loads(ev["data"])))
    return out


def _attach(client, chat_id, *names, process="full"):
    files = [("files", (n, make_pdf(1), "application/pdf")) for n in names]
    r = client.post(f"/api/chats/{chat_id}/attachments", files=files, data={"process": process})
    assert r.status_code == 200, r.text
    return r.json()


def _ask(client, chat_id, content="What is the design pressure?", **body):
    return client.post(f"/api/chats/{chat_id}/messages", params={"stream": "false"},
                       json={"content": content, **body}).json()


def test_upload_attachments_links_project_and_starts_runs(client, fake_launch):
    p = client.post("/api/projects", json={"name": "Attach project"}).json()
    c = client.post("/api/chats", json={"project_id": p["id"]}).json()
    d = _attach(client, c["id"], "one.pdf", "two.pdf")
    assert set(d) == {"attachments", "runs"} and len(d["attachments"]) == 2 and len(d["runs"]) == 2
    assert all(set(a) == ATT_KEYS for a in d["attachments"])
    assert [a["filename"] for a in d["attachments"]] == ["one.pdf", "two.pdf"]
    assert all(a["run"] and {"id", "state", "pct"} <= set(a["run"]) for a in d["attachments"])
    session = client.get(f"/api/chats/{c['id']}").json()
    assert [a["id"] for a in session["attachments"]] == [a["id"] for a in d["attachments"]]
    # linked to the chat's project with source "chat"
    files = client.get(f"/api/projects/{p['id']}/files").json()
    assert {f["version_id"] for f in files} == {a["version_id"] for a in d["attachments"]}
    assert {f["source"] for f in files} == {"chat"}
    # remove one attachment
    aid = d["attachments"][0]["id"]
    assert client.delete(f"/api/chats/{c['id']}/attachments/{aid}").status_code == 204
    assert [a["id"] for a in client.get(f"/api/chats/{c['id']}").json()["attachments"]] == [d["attachments"][1]["id"]]
    assert client.delete(f"/api/chats/{c['id']}/attachments/{aid}").status_code == 404
    other = client.post("/api/chats", json={}).json()
    assert client.delete(f"/api/chats/{other['id']}/attachments/{d['attachments'][1]['id']}").status_code == 404


def test_fallback_to_jobs_when_run_service_missing(client, fake_launch, monkeypatch):
    monkeypatch.setitem(sys.modules, "eidos.runs.service", None)  # import -> ImportError
    c = client.post("/api/chats", json={}).json()
    d = _attach(client, c["id"], "legacy.pdf")
    assert len(d["runs"]) == 1 and d["runs"][0]["id"] is None and d["runs"][0]["job_id"]
    assert fake_launch[-1]["args"][0] == "process"


def test_scope_union_and_pending_notice(client, fake_launch, asked, status):
    p = client.post("/api/projects", json={"name": "Scope project",
                                           "instructions": "Always answer in metric units."}).json()
    c = client.post("/api/chats", json={"project_id": p["id"]}).json()
    a1, a2 = _attach(client, c["id"], "ready1.pdf", "pending.pdf", process="none")["attachments"]
    pf = client.post(f"/api/projects/{p['id']}/files", files=[("files", ("proj.pdf", make_pdf(1), "application/pdf"))],
                     data={"process": "none"}).json()["files"][0]
    status(a1["version_id"], "ready")
    status(pf["version_id"], "needs_review")
    status(a2["version_id"], "docling_extract")  # still processing

    # streaming: start carries pending_files; the answer starts with the notice; only the ready files are used
    r = client.post(f"/api/chats/{c['id']}/messages", json={"content": "Which pumps are listed?"})
    events = parse_sse(r.text)
    assert events[0][0] == "start"
    pending = events[0][1]["pending_files"]
    assert [x["version_id"] for x in pending] == [a2["version_id"]] and pending[0]["filename"] == "pending.pdf"
    call = asked[-1]
    assert call["version_id"] is None and sorted(call["version_ids"]) == sorted([a1["version_id"], pf["version_id"]])
    assert call["instructions"].endswith("Always answer in metric units.")  # after the persona instruction
    done = events[-1][1]["message"]
    assert done["content"].startswith("_1 file still processing: pending.pdf. This answer uses only the files")
    assert done["content"].endswith("Answer to: Which pumps are listed?")
    assert done["meta"]["pending_files"][0]["version_id"] == a2["version_id"]
    assert sorted(done["meta"]["scope_version_ids"]) == sorted([a1["version_id"], pf["version_id"]])
    assert done["meta"]["scope_mode"] == "files"
    # the attachments uploaded before the message belong to it
    msgs = client.get(f"/api/chats/{c['id']}").json()["messages"]
    assert {a["id"] for a in msgs[0]["attachments"]} == {a1["id"], a2["id"]} and "attachments" not in msgs[1]

    # an explicit scope wins over the union (no notice)
    d = _ask(client, c["id"], "Explicit?", scope_version_id=pf["version_id"])
    assert asked[-1]["version_id"] == pf["version_id"] and "version_ids" not in asked[-1]
    assert d["assistant_message"]["meta"]["scope_mode"] == "explicit"
    assert not d["assistant_message"]["content"].startswith("_")

    # once everything is processed: no notice
    status(a2["version_id"], "ready")
    d = _ask(client, c["id"], "And now, which pumps are listed?")
    assert len(asked[-1]["version_ids"]) == 3 and d["assistant_message"]["meta"]["pending_files"] == []
    assert d["assistant_message"]["content"].startswith("Answer to:")


def test_only_pending_files_no_retrieval(client, fake_launch, asked, status):
    c = client.post("/api/chats", json={}).json()
    a = _attach(client, c["id"], "slow.pdf", process="none")["attachments"][0]
    status(a["version_id"], "render")
    n = len(asked)
    d = _ask(client, c["id"])
    assert len(asked) == n  # nothing to answer from: retrieval is not called
    msg = d["assistant_message"]
    assert msg["content"].startswith("_1 file still processing: slow.pdf. No file in this chat is ready yet")
    assert msg["meta"]["answer_mode"] == "pending" and msg["meta"]["scope_mode"] == "pending"
    # single ready file -> plain version_id (exactly the old single-document path)
    status(a["version_id"], "ready")
    _ask(client, c["id"], "Ready now: what is the design pressure?")
    assert asked[-1]["version_id"] == a["version_id"] and "version_ids" not in asked[-1]
    # failed files only -> all documents
    status(a["version_id"], "failed")
    _ask(client, c["id"], "Failed file: what is the design pressure?")
    assert asked[-1]["version_id"] is None and "version_ids" not in asked[-1]


def test_link_from_library_and_no_scope_chat(client, fake_launch, asked, status):
    vid = client.post("/api/documents", files=[("files", ("lib2.pdf", make_pdf(1), "application/pdf"))],
                      data={"process": "none"}).json()["documents"][0]["version_id"]
    status(vid, "ready")
    plain = client.post("/api/chats", json={}).json()
    _ask(client, plain["id"], "No attachments: what is the design pressure?")
    assert asked[-1]["version_id"] is None and "version_ids" not in asked[-1]
    assert "Roddy" in asked[-1]["instructions"]  # only the persona instruction (no project instructions)
    c = client.post("/api/chats", json={}).json()
    d = client.post(f"/api/chats/{c['id']}/attachments/link", json={"version_ids": [vid]}).json()
    assert d["runs"] == [] and d["attachments"][0]["version_id"] == vid and d["attachments"][0]["filename"]
    _ask(client, c["id"], "Linked: what is the design pressure?")
    assert asked[-1]["version_id"] == vid
    assert client.post(f"/api/chats/{c['id']}/attachments/link",
                       json={"version_ids": ["00000000-0000-0000-0000-000000000000"]}).status_code == 404


def test_query_ask_accepts_version_ids(monkeypatch):
    """eidos.query.ask: version_ids normalisation (one id == version_id; several -> a list filter)."""
    import uuid

    from eidos.query.vscope import contains, normalize, vsql

    a, b = uuid.uuid4(), uuid.uuid4()
    assert normalize(None, None) == (None, None)
    assert normalize(None, []) == (None, None)
    assert normalize(None, [str(a)]) == (a, a)
    assert normalize(None, [str(a), str(b), str(a)]) == ([a, b], None)
    assert normalize(str(b), [str(a)]) == (b, b)  # an explicit version_id wins
    params: dict = {}
    assert vsql("io.document_version_id", [a, b], params) == "io.document_version_id = ANY(:v)"
    assert params["v"] == [a, b]
    assert contains([a, b], str(b)) and not contains([a], str(b)) and contains(None, "x")
