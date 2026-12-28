"""Regression: inside a run worker providers come from the snapshot, which never stores secrets. The API key must
still be sent (Docling X-Api-Key, model Authorization) - it is looked up live from Admin / .env."""

from __future__ import annotations

from types import SimpleNamespace

from eidos.docling.client import resolve_endpoint
from eidos.providers.resolve import api_key_for


def test_snapshot_provider_without_key_resolves_env_key(monkeypatch):
    monkeypatch.setenv("EIDOS_DOCLING_API_KEY", "s3cret-docling")
    snap = SimpleNamespace(provider_key="docling", base_url="http://gpu:5001", secret_ref=None,
                           sources={"base_url": "env", "api_key": "env"}, api_key_source="env", has_key=True)
    url, _src, key = resolve_endpoint(snap)
    assert url == "http://gpu:5001" and key == "s3cret-docling"


def test_model_key_resolved_in_worker(monkeypatch):
    monkeypatch.setenv("EIDOS_VLM_API_KEY", "s3cret-vlm")
    snap = SimpleNamespace(provider_key="default_vlm", secret_ref=None, api_key_source="env", has_key=True)
    assert api_key_for(snap) == "s3cret-vlm"
    none = SimpleNamespace(provider_key="default_vlm", secret_ref=None, api_key_source="none", has_key=False)
    monkeypatch.delenv("EIDOS_VLM_API_KEY")
    assert api_key_for(none) is None


def test_pasted_env_line_is_cleaned():
    from eidos.providers.resolve import clean_key

    assert clean_key("DOCLING_API_KEY=abc123") == "abc123"
    assert clean_key("  export DOCLING_SERVE_API_KEY='abc123'\n") == "abc123"
    assert clean_key('"abc123"') == "abc123"
    assert clean_key("abc123") == "abc123"
    assert clean_key("a=b=c") == "b=c"  # only one NAME= prefix is removed
