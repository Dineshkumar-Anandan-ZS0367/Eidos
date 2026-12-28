"""Admin models + settings: GET / PUT / test per role (mocked HTTP for both API styles), encrypted secrets,
precedence Admin > .env > seed through the one resolver (registry.get_provider + Docling client), settings toggles
persisted to the generic profile."""

from __future__ import annotations

import base64
import json
import os
import stat

import httpx
import pytest
from sqlalchemy import select

from eidos.db.models import AppSecret, ConfigAudit, ModelProvider, ProcessingProfile
from eidos.db.session import session_scope

ENTRY_KEYS = {"role", "provider_key", "api_style", "base_url", "model", "has_api_key", "api_key_source", "params",
              "timeout_s", "max_concurrency", "enabled", "supports_vision", "sources"}


@pytest.fixture()
def http(monkeypatch):
    """All httpx.Client instances go through a MockTransport; returns the list of captured requests."""
    class Seen(list):
        replies: dict

    seen = Seen()
    replies: dict = {"handler": None}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if replies["handler"]:
            return replies["handler"](req)
        path = req.url.path
        if path.endswith("/chat/completions"):
            body = json.loads(req.content)
            return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"content": "OK"}}]})
        if path.endswith("/v1/messages"):
            body = json.loads(req.content)
            return httpx.Response(200, json={"model": body["model"], "type": "message", "role": "assistant",
                                             "content": [{"type": "text", "text": "Red"}], "stop_reason": "end_turn"})
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/version":
            return httpx.Response(200, json={"docling-serve": "1.9.0"})
        if path == "/v1/capabilities":
            return httpx.Response(200, json={"presets": ["default"]})
        return httpx.Response(404, text="unexpected " + path)

    real = httpx.Client

    def client(*a, **kw):
        kw.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "Client", client)
    seen.replies = replies
    return seen


def _entry(client, role):
    return next(e for e in client.get("/api/admin/models").json() if e["role"] == role)


def test_get_models_roles(client, restore_config):
    got = client.get("/api/admin/models").json()
    assert [e["role"] for e in got] == ["reasoning", "vision", "verifier", "docling", "embedding",
                                        "visual_embedding", "classifier"]
    assert all(ENTRY_KEYS <= set(e) for e in got)
    by = {e["role"]: e for e in got}
    assert by["reasoning"]["provider_key"] == "default_llm" and by["reasoning"]["api_style"] == "openai_chat"
    assert by["vision"]["provider_key"] == "default_vlm" and by["vision"]["supports_vision"] is True
    assert by["verifier"]["provider_key"] == "verifier_llm" and by["verifier"]["enabled"] is False
    assert by["verifier"]["has_api_key"] is False and by["verifier"]["api_key_source"] == "none"
    assert by["verifier"]["model"] == by["reasoning"]["model"] and by["verifier"]["base_url"] == by["reasoning"]["base_url"]
    assert by["docling"]["api_style"] == "docling_serve" and by["embedding"]["api_style"] == "fastembed"
    assert by["reasoning"]["sources"]["base_url"] == "seed"
    assert by["reasoning"]["params"]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert all("api_key" not in e for e in got)  # write-only: never returned


def test_put_each_role_and_secret_round_trip(client, restore_config):
    r = client.put("/api/admin/models/verifier", json={
        "api_style": "anthropic_messages", "base_url": "https://anthropic.test/", "model": "claude-test",
        "api_key": "sk-ant-SECRET-123", "params": {"temperature": 0.2, "max_tokens": 512, "extra_body": {}},
        "timeout_s": 30, "max_concurrency": 2, "enabled": True, "supports_vision": True})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["api_style"] == "anthropic_messages" and e["base_url"] == "https://anthropic.test"
    assert e["model"] == "claude-test" and e["enabled"] is True and e["supports_vision"] is True
    assert e["has_api_key"] is True and e["api_key_source"] == "admin" and "sk-ant" not in r.text
    assert e["params"] == {"temperature": 0.2, "max_tokens": 512, "extra_body": {}}
    assert e["sources"]["model"] == "admin" and e["sources"]["api_key"] == "admin"
    # encrypted at rest, decrypts with the key file (generated, mode 600)
    from eidos.providers.resolve import secret_name
    from eidos.secrets import decrypt, get_secret, key_file

    name = secret_name("verifier_llm")
    with session_scope() as s:
        row = s.get(AppSecret, name)
        assert row is not None and "SECRET" not in row.ciphertext and row.ciphertext != "sk-ant-SECRET-123"
        prov = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "verifier_llm"))
        assert prov.secret_ref == name and "SECRET" not in json.dumps(prov.params)
        audit = s.scalars(select(ConfigAudit).where(ConfigAudit.row_id == prov.id,
                                                    ConfigAudit.action == "admin_update")
                                       .order_by(ConfigAudit.created_at)).all()  # newest last (persistent test DB)
        assert audit and audit[-1].after["api_key"] == "set" and "SECRET" not in json.dumps(audit[-1].after)
    assert decrypt(row.ciphertext) == "sk-ant-SECRET-123" == get_secret(name)
    kf = key_file()
    assert kf.exists() and stat.S_IMODE(os.stat(kf).st_mode) == 0o600
    # registry returns the effective row with the key
    from eidos.registry import get_provider

    p = get_provider("verifier_llm")
    assert p.api_style == "anthropic_messages" and p.api_key == "sk-ant-SECRET-123" and p.model_name == "claude-test"
    assert "_admin_fields" not in p.params
    # clear the key
    e = client.put("/api/admin/models/verifier", json={"clear_api_key": True}).json()
    assert e["has_api_key"] is False and e["api_key_source"] == "none" and get_secret(name) is None
    # other roles
    e = client.put("/api/admin/models/reasoning", json={"model": "other-llm", "params": {"temperature": 0.5}}).json()
    assert e["model"] == "other-llm" and e["params"]["temperature"] == 0.5 and e["params"]["max_tokens"] == 2048
    e = client.put("/api/admin/models/vision", json={"base_url": "http://vlm.test/v1", "max_concurrency": 3}).json()
    assert e["base_url"] == "http://vlm.test/v1" and e["max_concurrency"] == 3 and e["sources"]["max_concurrency"] == "admin"
    e = client.put("/api/admin/models/docling", json={"base_url": "http://docling.test:5001", "api_key": "dk",
                                                      "params": {"extra_body": {"do_ocr": True}}}).json()
    assert e["base_url"] == "http://docling.test:5001" and e["has_api_key"] and e["params"]["extra_body"] == {"do_ocr": True}
    assert client.put("/api/admin/models/embedding", json={"model": "x"}).status_code == 409
    assert client.put("/api/admin/models/docling", json={"api_style": "openai_chat"}).status_code == 422
    assert client.put("/api/admin/models/reasoning", json={"api_style": "docling_serve"}).status_code == 422
    assert client.put("/api/admin/models/reasoning", json={"base_url": "ftp://x"}).status_code == 422
    assert client.put("/api/admin/models/nope", json={}).status_code == 404


def test_secret_key_from_env(monkeypatch, restore_config):
    from cryptography.fernet import Fernet

    from eidos.secrets import decrypt, encrypt, fernet

    k = Fernet.generate_key().decode()
    monkeypatch.setenv("EIDOS_SECRET_KEY", k)
    tok = encrypt("hello")
    assert Fernet(k.encode()).decrypt(tok.encode()) == b"hello"
    monkeypatch.setenv("EIDOS_SECRET_KEY", "a passphrase, not a fernet key")
    assert fernet().decrypt(fernet().encrypt(b"x")) == b"x"  # a passphrase is stretched into a valid key
    assert decrypt(tok) is None  # wrong key: reads as missing, never as garbage
    assert decrypt(encrypt("again")) == "again"


def test_precedence_admin_env_seed(client, restore_config, monkeypatch):
    from eidos.docling.client import DoclingClient
    from eidos.registry import get_provider

    seed = get_provider("default_llm")
    assert seed.sources["model"] == "seed" and seed.api_key is None
    monkeypatch.setenv("EIDOS_LLM_MODEL", "env-model")
    monkeypatch.setenv("EIDOS_LLM_BASE_URL", "http://env-llm/v1")
    monkeypatch.setenv("EIDOS_LLM_API_STYLE", "anthropic_messages")
    monkeypatch.setenv("EIDOS_LLM_API_KEY", "env-key")
    p = get_provider("default_llm")
    assert (p.model_name, p.base_url, p.api_style, p.api_key) == ("env-model", "http://env-llm/v1",
                                                                  "anthropic_messages", "env-key")
    assert p.sources["model"] == "env" and p.api_key_source == "env"
    e = _entry(client, "reasoning")
    assert e["sources"]["base_url"] == "env" and e["api_key_source"] == "env" and e["model"] == "env-model"
    # Admin beats env (field by field)
    client.put("/api/admin/models/reasoning", json={"model": "admin-model", "api_key": "admin-key"})
    p = get_provider("default_llm")
    assert p.model_name == "admin-model" and p.sources["model"] == "admin" and p.api_key == "admin-key"
    assert p.base_url == "http://env-llm/v1" and p.sources["base_url"] == "env"  # not saved in Admin
    monkeypatch.delenv("EIDOS_LLM_BASE_URL")
    assert get_provider("default_llm").base_url == seed.base_url  # back to the seed

    # Docling: Admin > EIDOS_DOCLING_URL > seed row, through the same resolver
    monkeypatch.setenv("EIDOS_DOCLING_URL", "http://env-docling:5001")
    monkeypatch.setenv("EIDOS_DOCLING_API_KEY", "env-dk")
    from eidos.settings import get_settings

    get_settings.cache_clear()
    c = DoclingClient()
    assert c.base_url == "http://env-docling:5001" and c.url_source.startswith("env")
    assert c.headers == {"X-Api-Key": "env-dk"}
    client.put("/api/admin/models/docling", json={"base_url": "http://admin-docling:5001", "api_key": "admin-dk"})
    c = DoclingClient()
    assert c.base_url == "http://admin-docling:5001" and c.url_source == "admin" and c.headers["X-Api-Key"] == "admin-dk"
    assert DoclingClient(base_url="http://arg:1").base_url == "http://arg:1"


def test_test_endpoint_openai_and_anthropic(client, restore_config, http):
    r = client.post("/api/admin/models/reasoning/test").json()
    assert r["ok"] is True and r["model_reply"] == "OK" and r["latency_ms"] >= 0
    req = http[-1]
    assert req.url.path.endswith("/chat/completions")
    body = json.loads(req.content)
    assert body["max_tokens"] == 16 and body["messages"][0]["content"].startswith("Reply")
    # vision role sends a tiny generated PNG
    client.put("/api/admin/models/vision", json={"api_style": "anthropic_messages",
                                                 "base_url": "https://anthropic.test", "api_key": "k-vis"})
    r = client.post("/api/admin/models/vision/test").json()
    assert r["ok"] is True and r["model_reply"] == "Red" and "anthropic_messages" in r["detail"]
    req = http[-1]
    assert str(req.url) == "https://anthropic.test/v1/messages"
    assert req.headers["x-api-key"] == "k-vis" and req.headers["anthropic-version"] == "2023-06-01"
    img = json.loads(req.content)["messages"][0]["content"][1]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/png"
    assert base64.b64decode(img["source"]["data"]).startswith(b"\x89PNG")
    # verifier: testable while disabled; a failure is reported, not raised
    http.replies["handler"] = lambda req: httpx.Response(401, text="bad key")
    r = client.post("/api/admin/models/verifier/test").json()
    assert r["ok"] is False and "401" in r["detail"]
    http.replies["handler"] = None
    # docling: health + version + capabilities
    r = client.post("/api/admin/models/docling/test").json()
    assert r["ok"] is True and r["capabilities"] == {"presets": ["default"]} and "1.9.0" in r["detail"]
    assert client.post("/api/admin/models/embedding/test").json()["ok"] is True


def test_settings_toggles_persisted_to_profile(client, restore_config):
    s0 = client.get("/api/admin/settings").json()
    assert set(s0) >= {"vision_extraction", "cross_model_confirmation", "chat_use_llm", "workers",
                       "docling_concurrency"}
    assert s0["cross_model_confirmation"] == {"extraction": False, "chat": False} and s0["vision_extraction"] is True
    r = client.put("/api/admin/settings", json={"cross_model_confirmation": {"chat": True}, "workers": 3,
                                                "docling_concurrency": 4, "vision_extraction": False,
                                                "chat_use_llm": False})
    assert r.status_code == 200, r.text
    s1 = r.json()
    assert s1["cross_model_confirmation"] == {"extraction": False, "chat": True} and s1["workers"] == 3
    assert s1["profile_version"] > (s0["profile_version"] or 0)
    from eidos.registry import get_profile

    prof = get_profile("generic")
    assert prof["cross_model_confirmation"]["chat"] is True and prof["concurrency"]["pages"] == 3
    assert prof["concurrency"]["docling"] == 4 and prof["vlm"]["enabled"] is False
    assert prof["query"]["use_llm_answer"] is False
    assert prof["vlm"]["provider_key"] == "default_vlm"  # untouched keys are kept
    with session_scope() as s:
        row = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                       ProcessingProfile.active.is_(True)))
        assert row.version == s1["profile_version"]
        assert s.scalar(select(ConfigAudit).where(ConfigAudit.row_id == row.id)) is not None
    assert client.get("/api/admin/settings").json() == s1
    s2 = client.put("/api/admin/settings", json={"cross_model_confirmation": {"extraction": True}}).json()
    assert s2["cross_model_confirmation"] == {"extraction": True, "chat": True}
    assert client.put("/api/admin/settings", json={"workers": 0}).status_code == 422


def test_admin_sets_parallel_api_calls_per_model(client):
    r = client.put("/api/admin/settings", json={"vision_concurrency": 12})
    assert r.status_code == 200, r.text
    out = client.get("/api/admin/settings").json()
    assert out["vision_concurrency"] == 12
    models = {m["role"]: m for m in client.get("/api/admin/models").json()}
    assert models["vision"]["max_concurrency"] == 12  # the same value as the model card's limit
    assert client.put("/api/admin/settings", json={"vision_concurrency": 0}).status_code == 422
    rows = client.get("/api/admin/audit", params={"action": "admin.concurrency_update"}).json()
    assert rows and "vision 12" in rows[0]["summary"]



def test_docling_vlm_scope_and_presets(client, monkeypatch):
    r = client.put("/api/admin/settings", json={"docling_vlm_scope": "all", "docling_vlm_preset": "granite_docling"})
    assert r.status_code == 200, r.text
    out = client.get("/api/admin/settings").json()
    assert out["docling_vlm_scope"] == "all" and out["docling_vlm_preset"] == "granite_docling"
    assert client.put("/api/admin/settings", json={"docling_vlm_scope": "some"}).status_code == 422
    from eidos.docling import client as dc

    cap = {"stages": {"vlm_pipeline": {"default": "granite_docling_v2_500m", "presets": [
        {"id": "default", "name": "Server default"}, {"id": "granite_docling", "name": "Granite-Docling"},
        {"id": "granite_docling_v2_500m", "name": "Granite-Docling-v2-500M"}]}}}
    monkeypatch.setattr(dc.DoclingClient, "capabilities", lambda self: cap)
    r = client.get("/api/admin/docling/presets").json()
    assert r["reachable"] and r["default"] == "granite_docling_v2_500m"
    assert [p["id"] for p in r["presets"]] == ["granite_docling", "granite_docling_v2_500m"]
