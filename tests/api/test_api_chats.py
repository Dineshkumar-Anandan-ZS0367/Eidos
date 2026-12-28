"""Chat sessions of the standalone app (/api/chats) and the static web app served at /.
eidos.api.chat.ask is monkeypatched: no retrieval, no remote LLM."""

from __future__ import annotations

import json
import uuid

import pytest

from eidos.api import chat

SOURCE_KEYS = {"n", "title", "doc_number", "section_path", "page_number", "printed_label", "view_label",
               "object_type", "snippet", "uncertain", "page_link", "graph_link", "crop_url"}


def _result(gv: dict, question: str) -> dict:
    p1 = str(gv["pages"][1])
    return {"answer": f"Answer to: {question}. The strainer is a basket type [1] and NOTE 3 may apply [2].",
            "intent": "semantic_question", "latency_ms": 12, "answer_mode": "extractive", "citations": [
                {"n": 1, "object_id": str(gv["objects"]["tag"]), "object_type": "tag", "page_id": p1,
                 "page_number": 1, "printed_label": "Sheet 1 of 3", "view_label": "PLAN",
                 "section_path": [{"title": "DRAWINGS"}, {"doc_number": "DWG-100", "title": "GENERAL ARRANGEMENT"}],
                 "section": "DRAWINGS > DWG-100", "toc_node": {"id": str(gv["nodes"]["dwg"]), "doc_number": "DWG-100"},
                 "bbox": {"x0": .1, "y0": .1, "x1": .16, "y1": .13}, "snippet": "P-101A pump suction strainer",
                 "uncertain": False},
                {"n": 2, "object_id": str(gv["objects"]["note3"]), "object_type": "note", "page_id": p1,
                 "page_number": 1, "printed_label": "Sheet 1 of 3", "bbox": {"x0": .82, "y0": .1, "x1": .97, "y1": .14},
                 "snippet": "NOTE 3: grout all baseplates", "uncertain": True}]}


@pytest.fixture()
def asked(monkeypatch, graph_version):
    calls: list[dict] = []

    def fake(question, version_id, use_llm=None, **kw):
        calls.append({"question": question, "version_id": version_id, "use_llm": use_llm})
        return _result(graph_version, question)

    monkeypatch.setattr(chat, "ask", fake)
    return calls


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        ev = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((ev["event"], json.loads(ev["data"])))
    return out


def _new(client, **body) -> dict:
    r = client.post("/api/chats", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------- CRUD
def test_chat_crud(client, graph_version):
    vid = str(graph_version["version_id"])
    c = _new(client, scope_version_id=vid)
    assert set(c) == {"id", "title", "scope_version_id", "scope_name", "pinned", "archived", "locked", "created_at",
                      "updated_at", "last_message_preview", "project_id", "project_name", "attachments", "engine"}
    assert c["project_id"] is None and c["attachments"] == []
    assert c["title"] == "New chat" and c["scope_version_id"] == vid and c["scope_name"] == "Synthetic graph pack api"
    assert c["pinned"] is False and c["archived"] is False
    got = client.get(f"/api/chats/{c['id']}").json()
    assert got["messages"] == [] and got["id"] == c["id"]
    p = client.patch(f"/api/chats/{c['id']}", json={"title": "Pumps", "pinned": True}).json()
    assert p["title"] == "Pumps" and p["pinned"] and p["scope_version_id"] == vid
    p = client.patch(f"/api/chats/{c['id']}", json={"scope_version_id": None, "archived": True}).json()
    assert p["scope_version_id"] is None and p["archived"] is True and p["title"] == "Pumps"
    assert c["id"] not in [x["id"] for x in client.get("/api/chats").json()]
    assert c["id"] in [x["id"] for x in client.get("/api/chats", params={"archived": True}).json()]
    assert client.delete(f"/api/chats/{c['id']}").status_code == 204
    assert client.get(f"/api/chats/{c['id']}").status_code == 404
    assert client.post("/api/chats", json={"scope_version_id": "00000000-0000-0000-0000-000000000000"}) \
        .status_code == 404
    assert client.get("/api/chats/not-a-uuid").status_code == 422


def test_list_newest_first(client):
    a, b = _new(client, title="older"), _new(client, title="newer")
    ids = [x["id"] for x in client.get("/api/chats").json()]
    assert ids.index(b["id"]) < ids.index(a["id"])
    client.patch(f"/api/chats/{a['id']}", json={"pinned": True})  # touching a chat moves it up
    ids = [x["id"] for x in client.get("/api/chats").json()]
    assert ids.index(a["id"]) < ids.index(b["id"])


# ---------------------------------------------------------------------------------------------- messages
def test_message_stream(client, graph_version, asked):
    vid = str(graph_version["version_id"])
    c = _new(client, scope_version_id=vid)
    r = client.post(f"/api/chats/{c['id']}/messages", json={"content": "What strainer does pump P-101A use?"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache" and r.headers["x-accel-buffering"] == "no"
    events = parse_sse(r.text)
    names = [e for e, _ in events]
    assert names[0] == "start" and names[-2:] == ["sources", "done"] and set(names[1:-2]) == {"delta"}
    start, done = events[0][1], events[-1][1]
    text = "".join(d["text"] for e, d in events if e == "delta")
    assert all(len(d["text"]) <= 40 for e, d in events if e == "delta")
    assert text.startswith("Answer to: What strainer does pump P-101A use?") and "[1]" in text
    assert "**Sources**" not in text  # the app renders source cards
    sources = events[-2][1]["sources"]
    assert len(sources) == 2 and all(set(s) == SOURCE_KEYS for s in sources)
    s1, s2 = sources
    assert s1["page_link"] == {"vid": vid, "page": 1, "x0": .1, "y0": .1, "x1": .16, "y1": .13, "label": "PLAN"}
    assert s1["graph_link"] == {"vid": vid, "kind": "object", "id": str(graph_version["objects"]["tag"])}
    assert s1["doc_number"] == "DWG-100" and s1["section_path"] == ["DRAWINGS", "DWG-100 GENERAL ARRANGEMENT"]
    assert s1["crop_url"].startswith(f"/api/pages/{graph_version['pages'][1]}/crop?")
    assert s1["uncertain"] is False and s2["uncertain"] is True and s2["snippet"].startswith("NOTE 3")
    assert done["title"] == "What strainer does pump P-101A use" and done["message"]["content"] == text
    assert done["message"]["id"] == start["assistant_message_id"]
    assert done["message"]["meta"]["uncertain"] == [2] and done["message"]["meta"]["intent"] == "semantic_question"
    assert asked[-1]["version_id"] == vid
    # stored
    got = client.get(f"/api/chats/{c['id']}").json()
    assert got["title"] == "What strainer does pump P-101A use"
    assert [m["role"] for m in got["messages"]] == ["user", "assistant"]
    assert got["messages"][0]["id"] == start["user_message_id"]
    assert got["messages"][1]["sources"] == sources and got["messages"][1]["content"] == text
    assert got["last_message_preview"] == text[:160]


def test_message_no_stream_and_scope_override(client, graph_version, rendered, asked):
    c = _new(client)  # all documents
    r = client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                    json={"content": "Which pump has a basket strainer?", "use_llm": False})
    d = r.json()
    assert set(d) == {"user_message", "assistant_message", "title"}
    assert d["user_message"]["role"] == "user" and d["assistant_message"]["role"] == "assistant"
    assert asked[-1] == {"question": "Which pump has a basket strainer?", "version_id": None, "use_llm": False}
    # scope None -> each source's version is looked up from its page
    assert d["assistant_message"]["sources"][0]["page_link"]["vid"] == str(graph_version["version_id"])
    assert d["title"] == "Which pump has a basket strainer"
    client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                json={"content": "Which specification governs the class A1 suction lines?",
                      "scope_version_id": rendered["version_id"]})
    assert asked[-1]["version_id"] == rendered["version_id"]  # per-message override


def test_followup_uses_session_history(client, graph_version, asked):
    c = _new(client, scope_version_id=str(graph_version["version_id"]))
    url = f"/api/chats/{c['id']}/messages"
    client.post(url, params={"stream": "false"}, json={"content": "What strainer does pump P-101A use?"})
    d = client.post(url, params={"stream": "false"}, json={"content": "and its material?"}).json()
    assert asked[-1]["question"] == "What strainer does pump P-101A use? and its material?"
    assert d["assistant_message"]["meta"]["question_used"] == asked[-1]["question"]
    assert d["title"] is None  # only the first question titles the chat
    long_q = "Which specification governs the class A1 carbon steel suction lines of the pump skid?"
    client.post(url, params={"stream": "false"}, json={"content": long_q})
    assert asked[-1]["question"] == long_q


def test_regenerate_replaces_assistant_message(client, graph_version, asked, monkeypatch):
    c = _new(client, scope_version_id=str(graph_version["version_id"]))
    url = f"/api/chats/{c['id']}/messages"
    client.post(url, params={"stream": "false"}, json={"content": "What strainer does pump P-101A use?"})
    d2 = client.post(url, params={"stream": "false"}, json={"content": "and its material?"}).json()
    mid = d2["assistant_message"]["id"]
    monkeypatch.setattr(chat, "ask", lambda q, v, use_llm=None, **kw: {"answer": f"Regenerated: {q}", "citations": []})
    r = client.post(f"{url}/{mid}/regenerate")
    events = parse_sse(r.text)
    assert events[0] == ("start", {"user_message_id": d2["user_message"]["id"], "assistant_message_id": mid,
                                   "pending_files": []})
    assert events[-1][1]["message"]["content"] == \
        "Regenerated: What strainer does pump P-101A use? and its material?"
    assert events[-2] == ("sources", {"sources": []})
    msgs = client.get(f"/api/chats/{c['id']}").json()["messages"]
    assert len(msgs) == 4 and msgs[3]["id"] == mid and msgs[3]["content"].startswith("Regenerated:")
    r = client.post(f"{url}/{msgs[0]['id']}/regenerate", params={"stream": "false"})
    assert r.status_code == 422  # a user message cannot be regenerated
    d = client.post(f"{url}/{msgs[1]['id']}/regenerate", params={"stream": "false"}).json()
    assert d["assistant_message"]["id"] == msgs[1]["id"]
    assert d["assistant_message"]["content"] == "Regenerated: What strainer does pump P-101A use?"


def test_error_path(client, graph_version, monkeypatch):
    def boom(question, version_id, use_llm=None, **kw):
        raise RuntimeError("qdrant unreachable")

    monkeypatch.setattr(chat, "ask", boom)
    c = _new(client)
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages", json={"content": "Design pressure?"}).text)
    names = [e for e, _ in events]
    assert names[0] == "start" and "error" in names and names[-1] == "done"
    assert "qdrant unreachable" in dict(events)["error"]["detail"]
    msg = client.get(f"/api/chats/{c['id']}").json()["messages"][1]
    assert msg["role"] == "assistant" and "qdrant unreachable" in msg["meta"]["error"]
    assert "could not answer" in msg["content"] and msg["sources"] == []
    assert client.post("/api/chats/00000000-0000-0000-0000-000000000000/messages",
                       json={"content": "x"}).status_code == 404
    assert client.post(f"/api/chats/{c['id']}/messages", json={"content": ""}).status_code == 422


def test_search_chats(client, graph_version, asked):
    word = f"zirco{uuid.uuid4().hex[:8]}"  # unique per run (the test DB keeps earlier chats)
    a = _new(client, title=f"Valve {word} questions")
    b = _new(client)
    client.post(f"/api/chats/{b['id']}/messages", params={"stream": "false"},
                json={"content": f"Where is the {word}therm insulation specified?"})
    hits = [x["id"] for x in client.get("/api/chats", params={"q": f"valve {word}"}).json()]
    assert hits == [a["id"]]
    hits = [x["id"] for x in client.get("/api/chats", params={"q": f"{word.upper()}THERM"}).json()]
    assert hits == [b["id"]]
    row = client.get("/api/chats", params={"q": f"{word}therm"}).json()[0]
    assert row["last_message_preview"].startswith(f"Answer to: Where is the {word}therm")


# ---------------------------------------------------------------------------------------------- static app
@pytest.fixture()
def web_build(tmp_path, monkeypatch):
    from eidos.api.settings import get_api_settings

    (tmp_path / "_app" / "immutable").mkdir(parents=True)
    (tmp_path / "index.html").write_text("<!doctype html><title>Eidos app</title>")
    (tmp_path / "_app" / "immutable" / "start.abc123.js").write_text("console.log(1)")
    (tmp_path / "favicon.png").write_bytes(b"\x89PNG fake")
    monkeypatch.setenv("EIDOS_WEB_BUILD_DIR", str(tmp_path))
    get_api_settings.cache_clear()
    yield tmp_path
    get_api_settings.cache_clear()


def test_static_app_and_spa_fallback(client, web_build):
    r = client.get("/")
    assert r.status_code == 200 and "Eidos app" in r.text and r.headers["cache-control"] == "no-cache"
    js = client.get("/_app/immutable/start.abc123.js")
    assert js.text == "console.log(1)" and "immutable" in js.headers["cache-control"]
    assert "max-age" in client.get("/favicon.png").headers["cache-control"]
    for path in ("/c/123", "/eidos/documents", "/eidos/graph?vid=x&kind=page&id=y"):
        r = client.get(path)
        assert r.status_code == 200 and "Eidos app" in r.text and r.headers["cache-control"] == "no-cache"
    assert client.get("/api/config").json()["upload"]  # the API keeps precedence
    assert client.get("/api/nope").status_code == 404 and client.get("/v1/nope").status_code == 404
    assert client.post("/api/nope").status_code == 404
    assert client.get("/../../etc/passwd").text.startswith("<!doctype html>")  # never escapes the build dir
    assert client.get("/openapi.json").json()["info"]["title"] == "Eidos API"


def test_static_app_absent(client, tmp_path, monkeypatch):
    from eidos.api.settings import get_api_settings

    monkeypatch.setenv("EIDOS_WEB_BUILD_DIR", str(tmp_path / "missing"))
    get_api_settings.cache_clear()
    assert client.get("/").status_code == 404 and client.get("/c/1").status_code == 404
    assert client.get("/api/health").status_code == 200
