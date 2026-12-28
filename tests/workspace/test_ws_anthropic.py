"""Anthropic Messages adapter: request format (URL, headers, system, image block, json_schema instruction), JSON
parsing into ChatResult, retries; get_chat_client picks the adapter by API style. httpx MockTransport only."""

from __future__ import annotations

import json

import httpx
import pytest

from eidos.db.models import ModelProvider
from eidos.providers import get_chat_client
from eidos.providers.anthropic_messages import AnthropicMessagesClient, build_request, messages_url
from eidos.providers.openai_compat import OpenAICompatClient, ProviderError, image_part


def _provider(**kw) -> ModelProvider:
    p = ModelProvider(provider_key=kw.pop("provider_key", "test_anthropic"), kind="llm", adapter="anthropic_messages",
                      base_url=kw.pop("base_url", "https://anthropic.test"), model_name="claude-test",
                      params=kw.pop("params", {"temperature": 0, "max_tokens": 300,
                                               "extra_body": {"chat_template_kwargs": {"enable_thinking": False},
                                                              "top_k": 5}}),
                      timeout_s=10, max_concurrency=2, retry_policy=kw.pop("retry_policy", {"max_attempts": 1}),
                      supports_vision=True, supports_json_schema=True, active=True)
    p.api_key = kw.pop("api_key", "sk-test")
    p.api_key_source = "admin"
    p.api_style = "anthropic_messages"
    return p


@pytest.fixture()
def mock(monkeypatch):
    seen: list[httpx.Request] = []
    state = {"replies": []}

    def handler(req):
        seen.append(req)
        if state["replies"]:
            return state["replies"].pop(0)
        return httpx.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-test-1",
                                         "content": [{"type": "text", "text": '```json\n{"answer": "42", "n": [1]}\n```'}],
                                         "stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 5}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    return seen, state


def test_messages_url():
    assert messages_url("https://api.anthropic.com") == "https://api.anthropic.com/v1/messages"
    assert messages_url("https://proxy.test/v1/") == "https://proxy.test/v1/messages"


def test_request_format_and_json_parse(mock):
    seen, _ = mock
    png = b"\x89PNG\r\n\x1a\nfake"
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    res = AnthropicMessagesClient(_provider()).chat(
        [{"role": "system", "content": "You are precise."},
         {"role": "user", "content": [{"type": "text", "text": "Read this."}, image_part(png)]},
         {"role": "assistant", "content": "Earlier reply."},
         {"role": "user", "content": "And now?"}],
        json_schema=schema, schema_name="answer_out")
    req = seen[-1]
    assert req.method == "POST" and str(req.url) == "https://anthropic.test/v1/messages"
    assert req.headers["x-api-key"] == "sk-test" and req.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in req.headers
    body = json.loads(req.content)
    assert body["model"] == "claude-test" and body["max_tokens"] == 300 and body["temperature"] == 0
    assert body["top_k"] == 5 and "chat_template_kwargs" not in body and "response_format" not in body
    assert body["system"].startswith("You are precise.") and "answer_out" in body["system"]
    assert json.dumps(schema) in body["system"]  # json_schema handled by instruction
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    blocks = body["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "Read this."}
    assert blocks[1]["type"] == "image" and blocks[1]["source"]["type"] == "base64"
    assert blocks[1]["source"]["media_type"] == "image/png"
    import base64

    assert base64.b64decode(blocks[1]["source"]["data"]) == png
    assert body["messages"][1]["content"] == "Earlier reply."
    # same ChatResult as the OpenAI-compatible client
    assert res.parsed == {"answer": "42", "n": [1]} and res.model == "claude-test-1" and res.attempts == 1
    assert res.content.startswith("```json") and res.raw["type"] == "message"


def test_overrides_and_no_schema(mock):
    seen, _ = mock
    res = AnthropicMessagesClient(_provider(params={})).chat([{"role": "user", "content": "hi"}], max_tokens=16)
    body = json.loads(seen[-1].content)
    assert body["max_tokens"] == 16 and "system" not in body and res.parsed is None
    AnthropicMessagesClient(_provider(params={})).chat([{"role": "user", "content": "hi"}])
    assert json.loads(seen[-1].content)["max_tokens"] == 1024  # required by the API: default


def test_errors_and_retries(mock, monkeypatch):
    _seen, state = mock
    monkeypatch.setattr("time.sleep", lambda s: None)
    state["replies"] = [httpx.Response(529, text="overloaded"), httpx.Response(200, json={
        "model": "m", "content": [{"type": "text", "text": "fine"}]})]
    res = AnthropicMessagesClient(_provider(retry_policy={"max_attempts": 3, "backoff_s": 0})).chat(
        [{"role": "user", "content": "x"}])
    assert res.content == "fine" and res.attempts == 2
    state["replies"] = [httpx.Response(401, text="invalid x-api-key")]
    with pytest.raises(ProviderError, match="401"):
        AnthropicMessagesClient(_provider(retry_policy={"max_attempts": 3})).chat([{"role": "user", "content": "x"}])


def test_factory_picks_adapter():
    assert isinstance(get_chat_client(_provider()), AnthropicMessagesClient)
    p = _provider()
    p.api_style, p.adapter = "openai_chat", "openai_compatible"
    assert isinstance(get_chat_client(p), OpenAICompatClient)
    raw = ModelProvider(provider_key="raw", kind="llm", adapter="anthropic_messages", base_url="http://x",
                        model_name="m", params={}, retry_policy={}, max_concurrency=1, timeout_s=5)
    assert isinstance(get_chat_client(raw), AnthropicMessagesClient)  # a snapshot / plain row: by adapter
    emb = ModelProvider(provider_key="emb", kind="embedding", adapter="fastembed", params={}, max_concurrency=1)
    with pytest.raises(ValueError, match="not a chat model"):
        get_chat_client(emb)


def test_build_request_url_image():
    body = build_request("m", [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "https://img.test/a.png"}}]}], {})
    assert body["messages"][0]["content"][0] == {"type": "image", "source": {"type": "url",
                                                                              "url": "https://img.test/a.png"}}
