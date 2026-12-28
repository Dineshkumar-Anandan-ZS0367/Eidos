"""ColQwenClient over httpx.MockTransport: request forms, shape check, retries, fail-fast, semaphore bound."""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from eidos.providers.colqwen import ColQwenClient
from eidos.providers.openai_compat import ProviderError


def _provider(**kw):
    base = {"provider_key": f"t_colqwen_{uuid.uuid4().hex[:6]}", "base_url": "http://colqwen.test/base/",
            "model_name": "Col-Qwen-test", "params": {"dim": 320, "extra_body": {"dimensions": 128, "x": 1}},
            "timeout_s": 5, "max_concurrency": 2, "api_key": None, "api_key_source": "none", "secret_ref": None,
            "retry_policy": {"max_attempts": 3, "backoff_s": 0.0, "retry_on_status": [429, 500, 502, 503, 504]}}
    base.update(kw)
    return SimpleNamespace(**base)


def _vecs(n, dim=320):
    v = np.random.default_rng(n).standard_normal((n, dim))
    return (v / np.linalg.norm(v, axis=1, keepdims=True)).tolist()


def test_query_and_image_request_forms():
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen.append((req, body))
        n = 7 if "input" in body else 40
        return httpx.Response(200, json={"data": [{"index": 0, "object": "pooling", "data": _vecs(n)}]})

    c = ColQwenClient(_provider(api_key="sk-col"), transport=httpx.MockTransport(handler))
    q = c.embed_query("pump P-101")
    assert q.shape == (7, 320) and q.dtype == np.float32
    req, body = seen[-1]
    assert str(req.url) == "http://colqwen.test/base/pooling"
    assert body["model"] == "Col-Qwen-test" and body["input"] == "pump P-101" and body["x"] == 1
    assert "dimensions" not in body and "messages" not in body
    assert req.headers["authorization"] == "Bearer sk-col"
    png = b"\x89PNG fake"
    m = c.embed_image(png)
    assert m.shape == (40, 320)
    _, body = seen[-1]
    assert "input" not in body and "dimensions" not in body
    part = body["messages"][0]["content"][0]
    assert body["messages"][0]["role"] == "user" and part["type"] == "image_url"
    assert part["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64decode(part["image_url"]["url"].split(",", 1)[1]) == png
    p = c.pooled(m)
    assert p.shape == (320,) and abs(float(np.linalg.norm(p)) - 1) < 1e-5
    assert np.allclose(p, np.mean(m, axis=0) / np.linalg.norm(np.mean(m, axis=0)), atol=1e-6)


def test_no_key_means_no_auth_header():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"data": [{"data": _vecs(3)}]})

    ColQwenClient(_provider(), transport=httpx.MockTransport(handler)).embed_query("x")
    assert "authorization" not in seen[0].headers


def test_shape_mismatch_is_not_retryable():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"data": [{"data": _vecs(4, dim=128)}]})

    c = ColQwenClient(_provider(), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as ei:
        c.embed_query("x")
    assert ei.value.retryable is False and "dim 320" in str(ei.value) and len(calls) == 1


def test_retry_on_503_then_success():
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"data": [{"data": _vecs(5)}]})

    c = ColQwenClient(_provider(), transport=httpx.MockTransport(handler))
    assert c.embed_query("x").shape == (5, 320) and len(calls) == 3 and c.stats["retries"] == 2


def test_retries_exhausted_and_fail_fast_400():
    calls = []

    def busy(req):
        calls.append(req)
        return httpx.Response(503, text="busy")

    with pytest.raises(ProviderError) as ei:
        ColQwenClient(_provider(), transport=httpx.MockTransport(busy)).embed_query("x")
    assert ei.value.retryable and len(calls) == 3
    calls.clear()

    def bad(req):
        calls.append(req)
        return httpx.Response(400, text="dimensions is not supported")

    with pytest.raises(ProviderError) as ei:
        ColQwenClient(_provider(), transport=httpx.MockTransport(bad)).embed_image(b"png")
    assert ei.value.retryable is False and "400" in str(ei.value) and len(calls) == 1


def test_semaphore_bounds_calls_in_flight():
    lock = threading.Lock()
    state = {"now": 0, "max": 0}

    def handler(req):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return httpx.Response(200, json={"data": [{"data": _vecs(2)}]})

    prov = _provider(max_concurrency=2)
    clients = [ColQwenClient(prov, transport=httpx.MockTransport(handler)) for _ in range(2)]  # shared semaphore
    threads = [threading.Thread(target=clients[i % 2].embed_query, args=("x",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["max"] == 2


def test_missing_base_url_fails_fast():
    c = ColQwenClient(_provider(base_url=None), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(ProviderError) as ei:
        c.embed_query("x")
    assert ei.value.retryable is False
