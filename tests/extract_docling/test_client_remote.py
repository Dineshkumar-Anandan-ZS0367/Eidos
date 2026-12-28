"""Docling on another machine: URL precedence (arg > EIDOS_DOCLING_URL > provider row > default) and the
X-Api-Key header on every request. No network: httpx MockTransport."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from eidos.docling import client as dc
from eidos.settings import get_settings


@pytest.fixture
def env(monkeypatch):
    def _set(**kv):
        for k in ("EIDOS_DOCLING_URL", "EIDOS_DOCLING_API_KEY"):
            monkeypatch.delenv(k, raising=False)
        for k, v in kv.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(dc, "get_provider", lambda key: SimpleNamespace(
            base_url="http://provider-host:5001", secret_ref=None, timeout_s=60, params={}, retry_policy={}))
        get_settings.cache_clear()
    yield _set
    get_settings.cache_clear()


def _no_env_file(monkeypatch):
    # the developer's .env must not leak into these tests
    from eidos.settings import Settings
    monkeypatch.setitem(Settings.model_config, "env_file", None)


def test_url_precedence(env, monkeypatch):
    _no_env_file(monkeypatch)
    env()
    assert dc.DoclingClient().base_url == "http://provider-host:5001"
    env(EIDOS_DOCLING_URL="http://gpu-box:5001/")
    c = dc.DoclingClient()
    assert c.base_url == "http://gpu-box:5001" and c.url_source.startswith("env")
    assert dc.DoclingClient(base_url="http://explicit:9").base_url == "http://explicit:9"


def test_api_key_header_sent_and_401_explained(env, monkeypatch):
    _no_env_file(monkeypatch)
    env(EIDOS_DOCLING_URL="http://gpu-box:5001", EIDOS_DOCLING_API_KEY="s3cret")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.headers.get("x-api-key")))
        if req.url.path == "/v1/convert/file":
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200, json={"status": "ok"})

    real = httpx.Client
    monkeypatch.setattr(dc.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    c = dc.DoclingClient()
    h = c.health()
    assert h["ok"] and h["api_key"] is True and h["url"] == "http://gpu-box:5001"
    with pytest.raises(dc.DoclingError, match="API key"):
        c.convert(b"%PDF-1.4", "x.pdf")
    assert all(k == "s3cret" for _, k in seen) and ("/v1/convert/file", "s3cret") in seen
    assert sum(1 for p, _ in seen if p == "/v1/convert/file") == 1  # auth errors are not retried


def test_vlm_pipeline_fields_reach_docling_serve(env, monkeypatch):
    """The stage sends pipeline=vlm + vlm_pipeline_preset as form fields of /v1/convert/file (real client)."""
    from eidos.extract import docling_stage as ds

    _no_env_file(monkeypatch)
    env(EIDOS_DOCLING_URL="http://gpu-box:5001")
    sent = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = req.content.decode("latin-1")
        sent["pipeline_vlm"] = 'name="pipeline"\r\n\r\nvlm' in body
        sent["preset"] = 'name="vlm_pipeline_preset"\r\n\r\ngranite_docling_v2_500m' in body
        return httpx.Response(200, json={"status": "success", "document": {"json_content": {"texts": []}}})

    real = httpx.Client
    monkeypatch.setattr(dc.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    src = __import__("pathlib").Path(__import__("tempfile").mkdtemp()) / "x.pdf"
    doc.save(src)
    chunk = ds.Chunk("n", 1, 1, ["p"], options={"do_picture_classification": True, "pipeline": "vlm",
                                                "vlm_pipeline_preset": "granite_docling_v2_500m"}, pipeline="vlm")
    conv = ds.convert_chunk(dc.DoclingClient(), src, chunk)
    assert conv.error is None, conv.error
    assert sent == {"pipeline_vlm": True, "preset": True}
