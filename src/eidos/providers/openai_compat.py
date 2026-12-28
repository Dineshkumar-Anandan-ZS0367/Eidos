"""OpenAI-compatible chat adapter (vLLM, OpenAI, etc.). Endpoint/model/params come from model_providers (the
effective values of eidos.providers.resolve). Use eidos.providers.get_chat_client() to pick the adapter."""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass

import httpx

from eidos import usage
from eidos.db.models import ModelProvider
from eidos.registry import get_provider

_SEMAPHORES: dict[str, threading.BoundedSemaphore] = {}
# provider params that configure Eidos itself and must never be sent to a model server
EIDOS_ONLY_PARAMS = frozenset({"native_tools", "model_size_b", "dim", "pooling_path", "page_max_side",
                               "view_max_side", "batch_size", "distance"})


@dataclass
class ChatResult:
    content: str
    parsed: dict | list | None
    raw: dict
    model: str
    latency_s: float
    attempts: int


class ProviderError(RuntimeError):
    def __init__(self, msg: str, *, retryable: bool):
        super().__init__(msg)
        self.retryable = retryable


def image_part(png_bytes: bytes, mime: str = "image/png") -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(png_bytes).decode()}"}}


class OpenAICompatClient:
    def __init__(self, provider: ModelProvider | str):
        p = get_provider(provider) if isinstance(provider, str) else provider
        if p is None:
            raise ValueError(f"provider not configured/active: {provider}")
        from eidos.providers.resolve import api_key_for

        self.p = p
        self.key = api_key_for(p)
        self._sem = _SEMAPHORES.setdefault(f"{p.provider_key}:{max(1, p.max_concurrency or 1)}",
                                          threading.BoundedSemaphore(max(1, p.max_concurrency or 1)))

    def chat(self, messages: list[dict], *, json_schema: dict | None = None, schema_name: str = "output",
             **overrides) -> ChatResult:
        params = {k: v for k, v in (self.p.params or {}).items()
                  if not str(k).startswith("_") and k not in EIDOS_ONLY_PARAMS}
        extra = params.pop("extra_body", {}) or {}
        body = {"model": self.p.model_name, "messages": messages, **params, **extra, **overrides}
        if json_schema and self.p.supports_json_schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": schema_name, "schema": json_schema}}
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        pol = self.p.retry_policy or {}
        max_attempts = int(pol.get("max_attempts", 3))
        retry_status = set(pol.get("retry_on_status", [429, 500, 502, 503, 504]))
        delay = float(pol.get("backoff_s", 2.0))
        last: Exception | None = None
        t0 = time.time()
        meta = {"images": count_images(messages), "json_schema": json_schema is not None}
        for attempt in range(1, max_attempts + 1):
            t = time.time()
            try:
                with self._sem, httpx.Client(timeout=self.p.timeout_s) as c:
                    r = c.post(self.p.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers)
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}: {r.text[:500]}", retryable=r.status_code in retry_status)
                data = r.json()
                content = data["choices"][0]["message"].get("content") or ""
                parsed = None
                if json_schema is not None:
                    parsed = _parse_json(content)
                res = ChatResult(content, parsed, data, data.get("model", self.p.model_name),
                                 round(time.time() - t, 3), attempt)
                usage.record_llm(self.p, data=data, latency_s=time.time() - t0, model=res.model, attempts=attempt,
                                 api="openai_chat", **meta)
                return res
            except (httpx.TransportError, httpx.TimeoutException) as e:
                last = ProviderError(repr(e), retryable=True)
            except ProviderError as e:
                last = e
                if not e.retryable:
                    usage.record_llm(self.p, latency_s=time.time() - t0, ok=False, error=str(e), attempts=attempt,
                                     api="openai_chat", **meta)
                    raise
            if attempt < max_attempts:
                time.sleep(min(delay, float(pol.get("backoff_max_s", 30))))
                delay *= 2
        usage.record_llm(self.p, latency_s=time.time() - t0, ok=False, error=str(last or "unknown provider failure"),
                         attempts=max_attempts, api="openai_chat", **meta)
        raise last or ProviderError("unknown provider failure", retryable=False)


def count_images(messages: list[dict]) -> int:
    """Image parts in OpenAI-style messages (vision calls), for usage telemetry."""
    try:
        return sum(1 for m in messages or [] if isinstance(m.get("content"), list)
                   for part in m["content"] if isinstance(part, dict) and part.get("type") in ("image_url", "image"))
    except Exception:  # noqa: BLE001
        return 0


def _parse_json(text: str):
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("\n") + 1:] if "\n" in t else t
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        s, e = t.find("{"), t.rfind("}")
        if s != -1 and e > s:
            try:
                return json.loads(t[s:e + 1])
            except json.JSONDecodeError:
                return None
        return None
