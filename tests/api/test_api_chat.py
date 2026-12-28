"""OpenAI-compatible chat (/v1): models, completions (non-stream + SSE) with eidos.query.ask monkeypatched,
the follow-up heuristic, Open WebUI background tasks, bearer key and CORS scope."""

from __future__ import annotations

import json
import re

import owui_templates as T
import pytest

from eidos.api import chat
from eidos.api.routers import openai_compat


def _fake_result(gv: dict) -> dict:
    p1 = str(gv["pages"][1])
    return {"answer": "Pump P-101A has a suction strainer [1]. NOTE 3 may apply [2].", "citations": [
        {"n": 1, "object_id": str(gv["objects"]["tag"]), "object_type": "tag", "page_id": p1, "page_number": 1,
         "printed_label": "Sheet 1 of 3", "section": "DRAWINGS > DWG-100", "view_label": "PLAN",
         "bbox": {"x0": .1, "y0": .1, "x1": .16, "y1": .13}, "uncertain": False},
        {"n": 2, "object_id": str(gv["objects"]["note3"]), "object_type": "note", "page_id": p1, "page_number": 1,
         "printed_label": "Sheet 1 of 3", "section_path": [{"title": "DRAWINGS"}, {"doc_number": "DWG-100"}],
         "bbox": {"x0": .82, "y0": .1, "x1": .97, "y1": .14}, "uncertain": True}]}


@pytest.fixture()
def asked(monkeypatch, graph_version):
    calls: list[tuple] = []

    def fake(question, version_id, use_llm=None, **kw):
        calls.append((question, version_id))
        return _fake_result(graph_version)

    monkeypatch.setattr(chat, "ask", fake)
    return calls


def _ready(vid) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET status = 'ready' WHERE id = :v"), {"v": str(vid)})


def _post(client, model, messages, stream=False, **kw):
    return client.post("/v1/chat/completions", json={"model": model, "messages": messages, "stream": stream}, **kw)


def _sse_content(r) -> tuple[str, list[dict]]:
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [ln[6:] for ln in r.text.split("\n") if ln.startswith("data: ")]
    assert events[-1] == "[DONE]"
    chunks = [json.loads(e) for e in events[:-1]]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop" and chunks[-1]["choices"][0]["delta"] == {}
    pieces = [c["choices"][0]["delta"].get("content", "") for c in chunks[1:-1]]
    assert pieces and all(len(p) <= openai_compat.CHUNK_CHARS for p in pieces)
    return "".join(pieces), chunks


# ---------------------------------------------------------------------------------------------- models
def test_models(client, graph_version, rendered):
    _ready(graph_version["version_id"])
    d = client.get("/v1/models").json()
    ids = [m["id"] for m in d["data"]]
    assert d["object"] == "list" and ids[-1] == "eidos-all"
    assert f"eidos-{graph_version['version_id']}" in ids and f"eidos-{rendered['version_id']}" in ids
    m = next(m for m in d["data"] if m["id"] == f"eidos-{graph_version['version_id']}")
    assert m["object"] == "model" and m["owned_by"] == "eidos" and m["name"].startswith("Eidos · synth_api_")
    assert d["data"][-1]["name"] == "Eidos · all documents"


def test_models_hide_unprocessed(client):
    from api_synth import make_pdf

    doc = client.post("/api/documents", files=[("files", ("unprocessed.pdf", make_pdf(1), "application/pdf"))],
                      data={"process": "none"}).json()["documents"][0]
    assert f"eidos-{doc['version_id']}" not in [m["id"] for m in client.get("/v1/models").json()["data"]]


# ---------------------------------------------------------------------------------------------- completions
def test_chat_non_stream(client, graph_version, asked):
    vid = str(graph_version["version_id"])
    r = _post(client, f"eidos-{vid}", [{"role": "system", "content": "be brief"},
                                        {"role": "user", "content": "What strainer does pump P-101A use?"}])
    assert r.status_code == 200
    d = r.json()
    assert d["object"] == "chat.completion" and d["choices"][0]["finish_reason"] == "stop"
    text = d["choices"][0]["message"]["content"]
    assert asked == [("What strainer does pump P-101A use?", vid)]
    assert text.startswith("Pump P-101A has a suction strainer") and "**Sources**" in text
    lines = [ln for ln in text.splitlines() if re.match(r"^\d+\. ", ln)]
    assert len(lines) == 2
    assert lines[0].startswith("1. DRAWINGS > DWG-100 · p.1 (printed \"Sheet 1 of 3\") · view PLAN")
    assert f"(/eidos/page?vid={vid}&page=1&x0=0.1&y0=0.1&x1=0.16&y1=0.13&label=PLAN)" in lines[0]
    assert f"(/eidos/graph?vid={vid}&kind=object&id={graph_version['objects']['tag']})" in lines[0]
    assert "unconfirmed" not in lines[0]
    assert lines[1].startswith("2. DRAWINGS › DWG-100") and lines[1].endswith("(unconfirmed link)")


def test_chat_stream(client, graph_version, asked):
    vid = str(graph_version["version_id"])
    r = _post(client, f"eidos-{vid}", [{"role": "user", "content": "What strainer does pump P-101A use?"}],
              stream=True)
    text, _ = _sse_content(r)
    assert "**Sources**" in text and "/eidos/page?" in text and "/eidos/graph?" in text


def test_chat_all_documents_resolves_versions(client, graph_version, asked):
    d = _post(client, "eidos-all", [{"role": "user", "content": "Which pump has a suction strainer?"}]).json()
    text = d["choices"][0]["message"]["content"]
    assert asked[-1][1] is None and f"vid={graph_version['version_id']}" in text


def test_followup_heuristic(client, graph_version, asked):
    vid = str(graph_version["version_id"])
    msgs = [{"role": "user", "content": "What strainer does pump P-101A use?"},
            {"role": "assistant", "content": "A suction strainer."},
            {"role": "user", "content": [{"type": "text", "text": "and its material?"}]}]
    _post(client, f"eidos-{vid}", msgs)
    assert asked[-1][0] == "What strainer does pump P-101A use? and its material?"
    long_q = "Which specification governs the class A1 carbon steel suction lines of the pump skid?"
    _post(client, f"eidos-{vid}", [*msgs[:2], {"role": "user", "content": long_q}])
    assert asked[-1][0] == long_q
    assert chat.is_followup("what about P-102?") and chat.is_followup("Is it rated for 150 psi at 65 deg C?")
    assert not chat.is_followup("List every drawing that references the general arrangement of the skid")


def test_chat_errors_are_friendly(client, graph_version, monkeypatch):
    def boom(question, version_id, use_llm=None, **kw):
        raise RuntimeError("qdrant unreachable")

    monkeypatch.setattr(chat, "ask", boom)
    vid = str(graph_version["version_id"])
    r = _post(client, f"eidos-{vid}", [{"role": "user", "content": "What is the design pressure?"}])
    assert r.status_code == 200 and "could not answer" in r.json()["choices"][0]["message"]["content"]
    r = _post(client, "gpt-4", [{"role": "user", "content": "hi"}], stream=True)
    assert "Unknown model" in _sse_content(r)[0]
    r = _post(client, "eidos-00000000-0000-0000-0000-000000000000", [{"role": "user", "content": "hi"}])
    assert "no longer in Eidos" in r.json()["choices"][0]["message"]["content"]
    r = _post(client, f"eidos-{vid}", [])
    assert r.status_code == 200 and "Ask a question" in r.json()["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------------------------- Open WebUI tasks
HISTORY = [{"role": "user", "content": "What strainer does pump P-101A use on the suction side?"},
           {"role": "assistant", "content": "A basket strainer.\n\n**Sources**\n1. DWG-100 · p.1"},
           {"role": "user", "content": "and its material?"}]


def render_task(template: str, messages=HISTORY, prompt: str = "pump P-1") -> str:
    """Like Open WebUI's prompt_template(): {{MESSAGES:END:n}} -> 'ROLE: content' lines of the last n messages."""
    def msgs(m):
        n = int(m.group(1))
        return "\n".join(f"{x['role'].upper()}: {x['content']}" for x in messages[-n:])
    out = re.sub(r"\{\{MESSAGES:END:(\d+)\}\}", msgs, template)
    return out.replace("{{CURRENT_DATE}}", "2026-12-02").replace("{{TYPE}}", "search query").replace(
        "{{PROMPT}}", prompt)


def _task(client, vid, template, stream=False, monkeypatch=None, history=HISTORY):
    if monkeypatch is not None:
        def never(*a, **k):
            raise AssertionError("retrieval must not run for an Open WebUI task")
        monkeypatch.setattr(chat, "ask", never)
    r = _post(client, f"eidos-{vid}", [{"role": "user", "content": render_task(template, history)}], stream=stream)
    assert r.status_code == 200
    return json.loads(_sse_content(r)[0] if stream else r.json()["choices"][0]["message"]["content"])


def test_task_title(client, graph_version, monkeypatch):
    # Open WebUI titles the chat after the first exchange ({{MESSAGES:END:2}} = first question + answer)
    out = _task(client, graph_version["version_id"], T.TITLE, monkeypatch=monkeypatch, history=HISTORY[:2])
    assert out == {"title": "What strainer does pump P-101A use"}  # <= 6 words


def test_task_tags(client, graph_version, monkeypatch):
    out = _task(client, graph_version["version_id"], T.TAGS, monkeypatch=monkeypatch)
    from eidos.ui_data import read

    stem = read.version(str(graph_version["version_id"]))["filename"].removesuffix(".pdf")
    assert out == {"tags": ["Eidos", stem]}


def test_task_follow_ups_streamed(client, graph_version, monkeypatch):
    assert _task(client, graph_version["version_id"], T.FOLLOW_UPS, stream=True,
                 monkeypatch=monkeypatch) == {"follow_ups": []}


def test_task_queries(client, graph_version, monkeypatch):
    out = _task(client, graph_version["version_id"], T.QUERIES, monkeypatch=monkeypatch)
    assert out == {"queries": ["and its material?"]}


def test_task_autocomplete_and_unknown(client, graph_version, monkeypatch):
    assert _task(client, graph_version["version_id"], T.AUTOCOMPLETE, monkeypatch=monkeypatch) == {"text": ""}
    unknown = "### Task:\nSummarise the chat as a haiku.\n<chat_history>\nUSER: hi\n</chat_history>"
    assert _task(client, graph_version["version_id"], unknown, monkeypatch=monkeypatch) == {}


def test_task_detection_ignores_history_words():
    """A user message that mentions "tags" / "follow_ups" keys inside the history cannot change the task."""
    msgs = [{"role": "user", "content": 'show the "tags": list and "follow_ups": please'}]
    t = render_task(T.QUERIES, msgs)
    assert chat.detect_task({"messages": [{"role": "user", "content": t}]})[0] == "queries"
    assert chat.detect_task({"messages": [{"role": "user", "content": "What is the ### Task status?"}]}) is None


# ---------------------------------------------------------------------------------------------- key / CORS
def test_bearer_key(monkeypatch, api_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app
    from eidos.api.settings import get_api_settings

    monkeypatch.setenv("EIDOS_API_KEY", "s3cret")
    get_api_settings.cache_clear()
    with TestClient(create_app()) as c:
        assert c.get("/v1/models").status_code == 401
        assert c.get("/v1/models", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/v1/models", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        r = c.post("/v1/chat/completions", json={"model": "eidos-all", "messages": []})
        assert r.status_code == 401 and r.json()["detail"]
        assert c.get("/api/config").status_code == 200  # /api/* is not behind the key


def test_cors(client):
    pre = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"}
    r = client.options("/api/documents", headers=pre)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "http://localhost:3000"
    r = client.get("/api/config", headers={"Origin": "http://localhost:5173"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    r = client.get("/api/config", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    r = client.get("/v1/models", headers={"Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in r.headers  # CORS only on /api/*
