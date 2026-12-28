"""eidos.usage recorder: never raises, batches to usage_events, attribution, provider hooks (fake transports)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import httpx
import pytest

from eidos import usage


def _provider(**kw):
    base = {"provider_key": "default_llm", "kind": "llm", "model_name": "fake-model",
            "base_url": "http://model.invalid/v1", "params": {}, "timeout_s": 5, "max_concurrency": 1,
            "retry_policy": {"max_attempts": 1}, "supports_json_schema": False, "api_key": "test-key",
            "secret_ref": None}
    return SimpleNamespace(**{**base, **kw})


def _patch_httpx(monkeypatch, module, handler):
    real = httpx.Client

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(module.httpx, "Client", client)


# ------------------------------------------------------------------------------------------- recorder
def test_record_writes_columns_and_extra(events):
    usage.record("llm_call", role="reasoning", provider="default_llm", model="m1", prompt_tokens="12",
                 completion_tokens=3, latency_ms=12.345, ok=True, source="chat", chat_id="c1", foo="bar", n=2)
    rows = events()
    assert len(rows) == 1
    r = rows[0]
    assert (r["kind"], r["role"], r["provider"], r["model"]) == ("llm_call", "reasoning", "default_llm", "m1")
    assert (r["prompt_tokens"], r["completion_tokens"], r["latency_ms"], r["ok"]) == (12, 3, 12.35, True)
    assert (r["source"], r["chat_id"]) == ("chat", "c1")
    assert r["extra"] == {"foo": "bar", "n": 2}


def test_record_never_raises_on_garbage(events):
    class Boom:
        def __str__(self):
            raise RuntimeError("no str")

    usage.record("llm_call", prompt_tokens="many", latency_ms=object(), model=Boom())  # dropped silently
    usage.record(None, extra={"nested": {"deep": [1, 2, {"x": object()}]}}, weird=Boom)
    rows = events()
    assert any(r["kind"] == "other" for r in rows)


def test_context_and_default_attribution(events):
    usage.set_default(source="pipeline", run_id="run-1")
    with usage.context(source="chat", chat_id="c9", message_id="m9"):
        usage.record("retrieval", name="text", count=3)
        with usage.context(version_id="v1"):
            usage.record("retrieval", name="lexical", count=0)
    usage.record("embedding", role="embedding")
    rows = {r["name"] or r["kind"]: r for r in events()}
    assert (rows["text"]["source"], rows["text"]["chat_id"], rows["text"]["run_id"]) == ("chat", "c9", "run-1")
    assert rows["lexical"]["version_id"] == "v1"
    assert (rows["embedding"]["source"], rows["embedding"]["chat_id"]) == ("pipeline", None)


def test_context_follows_copied_context_into_threads(events):
    import contextvars

    with usage.context(source="chat", message_id="mm"):
        ctx = contextvars.copy_context()
    t = threading.Thread(target=lambda: ctx.run(usage.record, "retrieval", name="visual", count=1))
    t.start()
    t.join()
    assert events()[0]["message_id"] == "mm"


def test_disabled_env(monkeypatch, events):
    monkeypatch.setenv("EIDOS_USAGE_DISABLED", "1")
    usage.record("llm_call")
    assert events() == []


def test_full_queue_drops_instead_of_blocking(monkeypatch, events):
    monkeypatch.setattr(usage, "MAX_QUEUE", 3)
    before = usage.stats()["dropped"]
    for _ in range(5):
        usage.record("cache", name="plan_cache", count=1)
    assert usage.stats()["dropped"] - before == 2
    assert len(events()) == 3


def test_failed_write_is_swallowed(monkeypatch):
    import eidos.db.session as sess

    def broken(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(sess, "session_scope", broken)
    usage.record("llm_call")
    assert usage.flush() == 0  # no exception, batch dropped
    assert usage.stats()["queued"] == 0


def test_usage_tokens_shapes():
    assert usage.usage_tokens({"usage": {"prompt_tokens": 10, "completion_tokens": 4}}) == (10, 4)
    assert usage.usage_tokens({"usage": {"input_tokens": 7, "output_tokens": 2, "cache_read_input_tokens": 3}}) \
        == (10, 2)
    assert usage.usage_tokens({"usage": {"prompt_tokens": 5}}) == (5, None)
    assert usage.usage_tokens({"choices": []}) == (None, None)
    assert usage.usage_tokens(None) == (None, None)


def test_role_of():
    assert usage.role_of("default_llm") == "reasoning"
    assert usage.role_of("default_vlm") == "vision"
    assert usage.role_of("colqwen") == "visual_embedding"
    assert usage.role_of("nope") is None


def test_record_retrieval_groups_signals_per_channel(events):
    usage.record_retrieval({"fulltext": 3, "table_row": 0, "semantic": 0, "identifier": 2, "entity": 0},
                           ms={"fulltext": 2.0, "table_row": 1.5}, engine="evidence",
                           notes={"semantic": "error: qdrant down"})
    rows = {r["name"]: r for r in events()}
    assert set(rows) == {"lexical", "text", "identifier"}
    assert (rows["lexical"]["count"], rows["lexical"]["latency_ms"]) == (3, 3.5)
    assert rows["lexical"]["extra"]["signals"] == {"fulltext": 3, "table_row": 0}
    assert rows["text"]["ok"] is False and "qdrant down" in rows["text"]["error"]
    assert rows["identifier"]["extra"]["engine"] == "evidence"


# ------------------------------------------------------------------------------------------- provider hooks
def test_openai_client_records_tokens(monkeypatch, events):
    from eidos.providers import openai_compat

    def handler(req):
        return httpx.Response(200, json={"model": "served-model", "choices": [{"message": {"content": "hi"}}],
                                         "usage": {"prompt_tokens": 21, "completion_tokens": 5}})

    _patch_httpx(monkeypatch, openai_compat, handler)
    msgs = [{"role": "user", "content": [{"type": "text", "text": "x"}, openai_compat.image_part(b"png")]}]
    with usage.context(source="chat", message_id="m1"):
        res = openai_compat.OpenAICompatClient(_provider(provider_key="default_vlm")).chat(msgs)
    assert res.content == "hi"
    (r,) = events()
    assert (r["kind"], r["role"], r["provider"], r["model"]) == ("llm_call", "vision", "default_vlm", "served-model")
    assert (r["prompt_tokens"], r["completion_tokens"], r["ok"], r["message_id"]) == (21, 5, True, "m1")
    assert r["extra"]["images"] == 1 and r["extra"]["tokens_reported"] is True


def test_openai_client_records_failure(monkeypatch, events):
    from eidos.providers import openai_compat

    _patch_httpx(monkeypatch, openai_compat, lambda req: httpx.Response(400, text="bad request"))
    with pytest.raises(openai_compat.ProviderError):
        openai_compat.OpenAICompatClient(_provider()).chat([{"role": "user", "content": "q"}])
    (r,) = events()
    assert r["ok"] is False and "HTTP 400" in r["error"] and r["role"] == "reasoning"


def test_openai_client_without_usage_field(monkeypatch, events):
    from eidos.providers import openai_compat

    _patch_httpx(monkeypatch, openai_compat,
                 lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}))
    openai_compat.OpenAICompatClient(_provider()).chat([{"role": "user", "content": "q"}])
    (r,) = events()
    assert r["prompt_tokens"] is None and r["extra"]["tokens_reported"] is False


def test_anthropic_client_records_tokens(monkeypatch, events):
    from eidos.providers import anthropic_messages

    def handler(req):
        return httpx.Response(200, json={"model": "claude-x", "content": [{"type": "text", "text": "ok"}],
                                         "usage": {"input_tokens": 30, "output_tokens": 7}})

    _patch_httpx(monkeypatch, anthropic_messages, handler)
    anthropic_messages.AnthropicMessagesClient(_provider(base_url="http://anthropic.invalid")).chat(
        [{"role": "user", "content": "q"}])
    (r,) = events()
    assert (r["prompt_tokens"], r["completion_tokens"], r["model"]) == (30, 7, "claude-x")
    assert r["extra"]["api"] == "anthropic_messages"


def test_colqwen_records_embedding(events):
    from eidos.providers import colqwen

    vec = [[0.0] * 3 for _ in range(4)]
    tr = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": [{"data": vec}],
                                                                   "usage": {"prompt_tokens": 9}}))
    p = _provider(provider_key="colqwen", kind="visual_embedding", params={"dim": 3})
    arr = colqwen.ColQwenClient(p, transport=tr).embed_query("pump")
    assert arr.shape == (4, 3)
    (r,) = events()
    assert (r["kind"], r["role"], r["count"], r["prompt_tokens"]) == ("embedding", "visual_embedding", 4, 9)
    assert r["extra"]["input"] == "text"


def test_colqwen_failure_recorded(events):
    from eidos.providers import colqwen

    tr = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": [{"data": [[0.0, 1.0]]}]}))
    p = _provider(provider_key="colqwen", kind="visual_embedding", params={"dim": 3})
    with pytest.raises(colqwen.ProviderError):
        colqwen.ColQwenClient(p, transport=tr).embed_image(b"png")
    (r,) = events()
    assert r["ok"] is False and r["extra"]["input"] == "image"


def test_query_embed_records_text_embedding(events):
    from eidos.index.embedder import FakeEmbedder
    from eidos.query.engine import _embed

    _emb, vec = _embed({"embedder": FakeEmbedder(8)}, {}, "pump P-101", {})
    assert vec is not None
    (r,) = events()
    assert (r["kind"], r["role"], r["model"]) == ("embedding", "embedding", "fake-hash")


def test_agent_step_hook(events):
    from eidos.rag.tools import ToolContext

    ctx = ToolContext(service=None, registry=None, version_ids=[])
    with usage.context(source="chat", message_id="a1"):
        ctx.step("search_text", "text search → 3 result(s)")
        ctx.step("inspect_visual", "inspect_visual failed: TimeoutError", ms=120)
    rows = events()
    assert sorted((r["name"], r["ok"], r["message_id"]) for r in rows) == [("inspect_visual", False, "a1"),
                                                                           ("search_text", True, "a1")]
    assert len(ctx.steps) == 2


def test_cache_helper(events):
    with usage.context(source="copilot", run_id="r1"):
        usage.cache("retrieval_cache", True, key="k1")
        usage.cache("retrieval_cache", False)
    rows = sorted(events(), key=lambda r: -r["count"])
    assert [(r["kind"], r["name"], r["count"], r["source"]) for r in rows] == [
        ("cache", "retrieval_cache", 1, "copilot"), ("cache", "retrieval_cache", 0, "copilot")]
    assert rows[0]["extra"] == {"hit": True, "key": "k1"}
