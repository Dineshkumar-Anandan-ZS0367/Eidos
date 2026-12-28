"""Admin roles visual_embedding (ColQwen) + classifier: listing, per-role API style, enable audit, live test over
httpx.MockTransport, env fallback, settings (visual_indexing, default_chat_engine, concurrency)."""

from __future__ import annotations

import json

import httpx
import numpy as np
import pytest
from sqlalchemy import text

from eidos.db.session import session_scope


@pytest.fixture()
def client(vdb):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture()
def restore_config(vdb):
    """generic profile versions + app_secrets back afterwards; providers reseeded."""
    with session_scope() as s:
        top = s.execute(text("SELECT coalesce(max(version), 0) FROM processing_profiles "
                             "WHERE profile_key = 'generic'")).scalar()
        active = [r[0] for r in s.execute(text("SELECT id FROM processing_profiles WHERE profile_key = 'generic' "
                                               "AND active"))]
        secrets = {r[0] for r in s.execute(text("SELECT name FROM app_secrets"))}
    yield
    from rag_visual.conftest import reseed_mine, use_env

    use_env()
    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET processing_profile_id = NULL WHERE processing_profile_id IN "
                       "(SELECT id FROM processing_profiles WHERE profile_key = 'generic' AND version > :v)"),
                  {"v": top})
        s.execute(text("DELETE FROM processing_profiles WHERE profile_key = 'generic' AND version > :v"), {"v": top})
        if active:
            s.execute(text("UPDATE processing_profiles SET active = (id = ANY(:a)) WHERE profile_key = 'generic'"),
                      {"a": active})
        for r in s.execute(text("SELECT name FROM app_secrets")).all():
            if r[0] not in secrets:
                s.execute(text("DELETE FROM app_secrets WHERE name = :n"), {"n": r[0]})
    reseed_mine()


@pytest.fixture()
def http(monkeypatch):
    """Every httpx.Client goes through a MockTransport: /pooling answers per form, chat completions answer OK."""
    seen: list = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        seen.append((req, body))
        if req.url.path.endswith("/pooling"):
            n = 6 if "input" in body else 42
            v = np.random.default_rng(n).standard_normal((n, 320))
            return httpx.Response(200, json={"data": [{"data": (v / np.linalg.norm(v, axis=1, keepdims=True))
                                                       .tolist()}]})
        if req.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"content": "OK"}}]})
        return httpx.Response(404, text="unexpected " + req.url.path)

    real = httpx.Client

    def make(*a, **kw):
        kw.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "Client", make)
    return seen


def _entry(client, role):
    return next(e for e in client.get("/api/admin/models").json() if e["role"] == role)


def test_roles_listed_with_their_styles(client, restore_config):
    got = {e["role"]: e for e in client.get("/api/admin/models").json()}
    v, c = got["visual_embedding"], got["classifier"]
    assert v["provider_key"] == "colqwen" and v["api_style"] == "colqwen_pooling" and v["enabled"] is False
    assert v["model"] == "Col-Qwen3.5-4.5B" and v["base_url"].startswith("https://compute-xeon.intics.ai")
    assert v["params"] == {"temperature": None, "max_tokens": None, "extra_body": {}, "dim": 320}
    assert c["provider_key"] == "classifier_llm" and c["api_style"] == "openai_chat" and c["enabled"] is False
    assert c["params"]["model_size_b"] == 9 and c["params"]["max_tokens"] == 512
    assert got["reasoning"]["params"].keys() == {"temperature", "max_tokens", "extra_body"}  # unchanged
    for role, bad in (("visual_embedding", "openai_chat"), ("classifier", "anthropic_messages"),
                      ("classifier", "colqwen_pooling"), ("reasoning", "colqwen_pooling"),
                      ("docling", "colqwen_pooling")):
        r = client.put(f"/api/admin/models/{role}", json={"api_style": bad})
        assert r.status_code == 422, (role, bad, r.text)
    assert client.put("/api/admin/models/visual_embedding", json={"api_style": "colqwen_pooling"}).status_code == 200
    r = client.put("/api/admin/models/visual_embedding", json={"params": {"extra_body": {"dimensions": 128}}})
    assert r.status_code == 422


def test_enable_visual_role_is_audited_and_env_fallback(client, restore_config, monkeypatch):
    monkeypatch.setenv("EIDOS_COLQWEN_BASE_URL", "http://env-colqwen:8000")
    monkeypatch.setenv("EIDOS_COLQWEN_MODEL", "env-colqwen-model")
    e = _entry(client, "visual_embedding")
    assert e["base_url"] == "http://env-colqwen:8000" and e["sources"]["base_url"] == "env"
    assert e["model"] == "env-colqwen-model"
    r = client.put("/api/admin/models/visual_embedding", json={"enabled": True, "max_concurrency": 6,
                                                                "base_url": "https://colqwen.example:9443/x"})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["enabled"] and e["max_concurrency"] == 6 and e["sources"]["base_url"] == "admin"
    rows = client.get("/api/admin/audit", params={"action": "admin.visual_embedding_enabled"}).json()
    assert rows and "page images will be sent to colqwen.example:9443" in rows[0]["summary"]
    from eidos.providers import get_visual_client
    from eidos.providers.colqwen import ColQwenClient

    c = get_visual_client("colqwen")
    assert isinstance(c, ColQwenClient) and c.url == "https://colqwen.example:9443/x/pooling"
    assert c.model_name == "env-colqwen-model"  # model not saved in Admin: env beats the seed
    # saving again without a change of state / host: no second "enabled" entry
    client.put("/api/admin/models/visual_embedding", json={"timeout_s": 30})
    assert len(client.get("/api/admin/audit", params={"action": "admin.visual_embedding_enabled"}).json()) == \
        len(rows)


def test_visual_role_test_endpoint(client, restore_config, http):
    r = client.post("/api/admin/models/visual_embedding/test").json()  # testable while disabled
    assert r["ok"] is True and r["vectors"] == {"text": 6, "image": 42, "dim": 320}, r
    assert "6 vectors x 320" in r["detail"] and "42 vectors" in r["detail"] and r["latency_ms"] >= 0
    (q_req, q_body), (_, i_body) = http[-2], http[-1]
    assert q_req.url.path.endswith("/col-qwen35-45b/pooling") and isinstance(q_body["input"], str)
    assert i_body["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "dimensions" not in q_body and "dimensions" not in i_body and "authorization" not in q_req.headers
    client.put("/api/admin/models/visual_embedding", json={"api_key": "col-key"})
    client.post("/api/admin/models/visual_embedding/test")
    assert http[-1][0].headers["authorization"] == "Bearer col-key"
    # a wrong dimension is reported, not raised
    client.put("/api/admin/models/visual_embedding", json={"api_style": "colqwen_pooling"})
    with session_scope() as s:
        s.execute(text("UPDATE model_providers SET params = params || '{\"dim\": 128}' WHERE provider_key='colqwen'"))
    r = client.post("/api/admin/models/visual_embedding/test").json()
    assert r["ok"] is False and "dim 128" in r["detail"]


def test_classifier_test_warns_on_size(client, restore_config, http):
    r = client.post("/api/admin/models/classifier/test").json()
    assert r["ok"] is True and "warning" not in r and r["model_reply"] == "OK"
    body = http[-1][1]
    assert "model_size_b" not in body and body["max_tokens"] == 16  # descriptive params never sent
    e = client.put("/api/admin/models/classifier", json={"params": {"model_size_b": 14}}).json()
    assert e["params"]["model_size_b"] == 14
    r = client.post("/api/admin/models/classifier/test").json()
    assert r["ok"] is True and "above the 9B limit" in r["warning"]
    client.put("/api/admin/models/classifier", json={"params": {"model_size_b": None}})
    r = client.post("/api/admin/models/classifier/test").json()
    assert "not set" in r["warning"]
    from eidos.providers import get_classifier_client

    with session_scope() as s:
        s.execute(text("UPDATE model_providers SET active = true WHERE provider_key = 'classifier_llm'"))
    cc = get_classifier_client()
    cc.chat([{"role": "user", "content": "x"}])
    assert "model_size_b" not in http[-1][1]


def test_settings_visual_indexing_engine_and_concurrency(client, restore_config):
    s0 = client.get("/api/admin/settings").json()
    assert s0["visual_indexing"] is True and s0["default_chat_engine"] == "toc"
    assert s0["visual_embedding_concurrency"] is None or isinstance(s0["visual_embedding_concurrency"], int)
    r = client.put("/api/admin/settings", json={"visual_indexing": False, "default_chat_engine": "evidence",
                                                "visual_embedding_concurrency": 3, "classifier_concurrency": 2})
    assert r.status_code == 200, r.text
    s1 = r.json()
    assert s1["visual_indexing"] is False and s1["default_chat_engine"] == "evidence"
    from eidos.registry import get_profile

    prof = get_profile("generic")
    assert prof["visual"]["enabled"] is False and prof["visual"]["collection"] == "eidos_visual"  # others kept
    assert prof["query"]["default_engine"] == "evidence" and prof["query"]["llm_provider"] == "default_llm"
    models = {m["role"]: m for m in client.get("/api/admin/models").json()}
    assert models["visual_embedding"]["max_concurrency"] == 3 and models["classifier"]["max_concurrency"] == 2
    assert client.put("/api/admin/settings", json={"default_chat_engine": "agent"}).status_code == 422
    assert client.put("/api/admin/settings", json={"visual_embedding_concurrency": 0}).status_code == 422
