"""Cross-model confirmation for chat: SSE `verification` before `done`, meta.verification stored; skipped cases.
The verifier endpoint is an httpx MockTransport; eidos.api.chat.ask is replaced by a fake."""

from __future__ import annotations

import json

import httpx
import pytest

from eidos.api import chat


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        ev = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((ev["event"], json.loads(ev["data"])))
    return out


@pytest.fixture()
def answer_mode(monkeypatch):
    mode = {"value": "llm"}

    def fake(question, version_id, use_llm=None, **kw):
        return {"answer": "The design pressure is 16 barg [1].", "intent": "semantic_question", "latency_ms": 2,
                "answer_mode": mode["value"],
                "citations": [{"n": 1, "object_type": "note", "page_number": 3,
                               "snippet": "DESIGN PRESSURE: 16 barg at 120 C", "section": "DATASHEET DS-1"}]}

    monkeypatch.setattr(chat, "ask", fake)
    return mode


@pytest.fixture()
def verifier_http(monkeypatch):
    seen: list[dict] = []
    reply = {"verdict": "partial", "notes": "The temperature is not mentioned in the answer."}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append({"url": str(req.url), "body": body, "headers": dict(req.headers)})
        return httpx.Response(200, json={"model": "verifier-model-1", "choices": [
            {"message": {"content": json.dumps(reply)}}]})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    return seen, reply


def _enable(client, chat_on=True, verifier_on=True):
    client.put("/api/admin/models/verifier", json={"enabled": verifier_on, "base_url": "http://verifier.test/v1",
                                                   "model": "verifier-model", "api_key": "vk"})
    client.put("/api/admin/settings", json={"cross_model_confirmation": {"chat": chat_on}})


def test_verification_event_order_and_storage(client, restore_config, answer_mode, verifier_http):
    seen, _ = verifier_http
    _enable(client)
    c = client.post("/api/chats", json={}).json()
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages",
                                   json={"content": "What is the design pressure?"}).text)
    names = [e for e, _ in events]
    assert names[0] == "start" and names[-3:] == ["sources", "verification", "done"]
    assert set(names[1:-3]) == {"delta"}
    ver = events[-2][1]
    assert ver["verdict"] == "partial" and ver["model"] == "verifier-model-1" and "temperature" in ver["notes"]
    assert events[-1][1]["message"]["meta"]["verification"] == ver
    # the verifier saw the answer and the sources, with its own key
    req = seen[-1]
    assert req["url"] == "http://verifier.test/v1/chat/completions" and req["headers"]["authorization"] == "Bearer vk"
    user = req["body"]["messages"][-1]["content"]
    assert "16 barg [1]" in user and "DESIGN PRESSURE: 16 barg" in user and "[1]" in user
    assert req["body"]["response_format"]["json_schema"]["name"] == "answer_verification"
    stored = client.get(f"/api/chats/{c['id']}").json()["messages"][1]
    assert stored["meta"]["verification"]["verdict"] == "partial"
    # non-stream + regenerate also verify
    d = client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                    json={"content": "Which datasheet gives the design pressure?"}).json()
    assert d["assistant_message"]["meta"]["verification"]["verdict"] == "partial"
    mid = d["assistant_message"]["id"]
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages/{mid}/regenerate").text)
    assert [e for e, _ in events][-2:] == ["verification", "done"]


def test_verification_skipped_and_disabled(client, restore_config, answer_mode, verifier_http):
    seen, _ = verifier_http
    # toggle on, verifier model disabled -> skipped (no call)
    _enable(client, chat_on=True, verifier_on=False)
    c = client.post("/api/chats", json={}).json()
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages", json={"content": "Design pressure?"}).text)
    ver = dict(events)["verification"]
    assert ver["verdict"] == "skipped" and "not enabled" in ver["notes"] and seen == []
    # extractive answers are not sent to the verifier
    _enable(client, chat_on=True, verifier_on=True)
    answer_mode["value"] = "extractive"
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages", json={"content": "Design pressure again?"}).text)
    assert dict(events)["verification"]["verdict"] == "skipped" and seen == []
    # toggle off -> no event, no meta
    client.put("/api/admin/settings", json={"cross_model_confirmation": {"chat": False}})
    answer_mode["value"] = "llm"
    events = parse_sse(client.post(f"/api/chats/{c['id']}/messages", json={"content": "Design pressure, third?"}).text)
    assert "verification" not in [e for e, _ in events] and "verification" not in events[-1][1]["message"]["meta"]
    assert seen == []


def test_verifier_failure_never_breaks_the_answer(client, restore_config, answer_mode, monkeypatch):
    def handler(req):
        return httpx.Response(500, text="boom")

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("time.sleep", lambda s: None)
    _enable(client)
    c = client.post("/api/chats", json={}).json()
    d = client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                    json={"content": "What is the design pressure?"}).json()
    msg = d["assistant_message"]
    assert msg["content"].startswith("The design pressure is 16 barg")
    assert msg["meta"]["verification"]["verdict"] == "skipped" and "500" in msg["meta"]["verification"]["notes"]
