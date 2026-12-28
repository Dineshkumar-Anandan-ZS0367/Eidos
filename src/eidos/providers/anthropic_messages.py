"""Anthropic Messages adapter: same interface and ChatResult as OpenAICompatClient.

- POST {base_url}/v1/messages (a base_url that already ends in /v1 is not doubled), headers `x-api-key` and
  `anthropic-version: 2023-06-01`;
- OpenAI-style messages are converted: system messages become the top-level `system` text, text parts stay text
  blocks, `image_url` data URLs become base64 `image` blocks (other URLs become `url` image sources);
- json_schema is handled by an instruction appended to the system text plus JSON parsing of the reply
  (`parsed`), since the Messages API has no OpenAI-style response_format;
- params: max_tokens (required by the API; default 1024), temperature, extra_body merged into the body (vLLM-only
  keys such as chat_template_kwargs are dropped).
"""

from __future__ import annotations

import json
import threading
import time

import httpx

from eidos import usage
from eidos.db.models import ModelProvider
from eidos.providers.openai_compat import _SEMAPHORES, ChatResult, ProviderError, _parse_json, count_images

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 1024
OPENAI_ONLY_KEYS = {"chat_template_kwargs", "response_format", "frequency_penalty", "presence_penalty", "n",
                    "logprobs", "seed", "guided_json"}


def messages_url(base_url: str) -> str:
    b = (base_url or "https://api.anthropic.com").rstrip("/")
    return b + ("/messages" if b.endswith("/v1") else "/v1/messages")


def _image_block(url: str) -> dict:
    if url.startswith("data:") and ";base64," in url:
        head, data = url.split(",", 1)
        mime = head[5:].split(";", 1)[0] or "image/png"
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _blocks(content) -> list[dict] | str:
    if isinstance(content, str):
        return content
    out: list[dict] = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            out.append({"type": "text", "text": str(part.get("text") or "")})
        elif part.get("type") == "image_url":
            iu = part.get("image_url")
            out.append(_image_block(iu.get("url", "") if isinstance(iu, dict) else str(iu or "")))
        elif part.get("type") == "image":  # already an Anthropic block
            out.append(part)
    return out


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


def json_instruction(schema: dict, name: str) -> str:
    return ("Respond with a single JSON object only (no prose, no markdown fences) that validates against this "
            f"JSON schema named {name!r}:\n{json.dumps(schema, ensure_ascii=False)}")


def build_request(model: str, messages: list[dict], params: dict, *, json_schema: dict | None = None,
                  schema_name: str = "output", overrides: dict | None = None) -> dict:
    """OpenAI-style call -> Anthropic Messages request body."""
    params = dict(params or {})
    extra = {k: v for k, v in (params.pop("extra_body", None) or {}).items() if k not in OPENAI_ONLY_KEYS}
    overrides = dict(overrides or {})
    system = [_text_of(m.get("content")) for m in messages if m.get("role") == "system"]
    if json_schema is not None:
        system.append(json_instruction(json_schema, schema_name))
    conv = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": _blocks(m.get("content"))}
            for m in messages if m.get("role") != "system"]
    body: dict = {"model": model, "max_tokens": int(overrides.pop("max_tokens", None) or params.pop("max_tokens", None)
                                                    or DEFAULT_MAX_TOKENS), "messages": conv}
    params.pop("max_tokens", None)
    if any(t.strip() for t in system):
        body["system"] = "\n\n".join(t for t in system if t.strip())
    for k in ("temperature", "top_p", "top_k", "stop_sequences"):
        if k in params and params[k] is not None:
            body[k] = params[k]
    body.update(extra)
    body.update({k: v for k, v in overrides.items() if k not in OPENAI_ONLY_KEYS})
    return body


class AnthropicMessagesClient:
    def __init__(self, provider: ModelProvider | str):
        from eidos.providers.resolve import api_key_for
        from eidos.registry import get_provider

        p = get_provider(provider) if isinstance(provider, str) else provider
        if p is None:
            raise ValueError(f"provider not configured/active: {provider}")
        self.p = p
        self.key = api_key_for(p)
        self._sem = _SEMAPHORES.setdefault(f"{p.provider_key}:{max(1, p.max_concurrency or 1)}",
                                          threading.BoundedSemaphore(max(1, p.max_concurrency or 1)))

    def headers(self) -> dict:
        h = {"Content-Type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
        if self.key:
            h["x-api-key"] = self.key
        return h

    def chat(self, messages: list[dict], *, json_schema: dict | None = None, schema_name: str = "output",
             **overrides) -> ChatResult:
        body = build_request(self.p.model_name, messages, self.p.params or {}, json_schema=json_schema,
                             schema_name=schema_name, overrides=overrides)
        url = messages_url(self.p.base_url)
        pol = self.p.retry_policy or {}
        max_attempts = int(pol.get("max_attempts", 3))
        retry_status = set(pol.get("retry_on_status", [429, 500, 502, 503, 504])) | {529}
        delay = float(pol.get("backoff_s", 2.0))
        last: Exception | None = None
        t0 = time.time()
        meta = {"images": count_images(messages), "json_schema": json_schema is not None}
        for attempt in range(1, max_attempts + 1):
            t = time.time()
            try:
                with self._sem, httpx.Client(timeout=self.p.timeout_s or 120) as c:
                    r = c.post(url, json=body, headers=self.headers())
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}: {r.text[:500]}", retryable=r.status_code in retry_status)
                data = r.json()
                content = "".join(b.get("text") or "" for b in data.get("content") or []
                                  if isinstance(b, dict) and b.get("type") == "text")
                parsed = _parse_json(content) if json_schema is not None else None
                res = ChatResult(content, parsed, data, data.get("model", self.p.model_name),
                                 round(time.time() - t, 3), attempt)
                usage.record_llm(self.p, data=data, latency_s=time.time() - t0, model=res.model, attempts=attempt,
                                 api="anthropic_messages", **meta)
                return res
            except (httpx.TransportError, httpx.TimeoutException) as e:
                last = ProviderError(repr(e), retryable=True)
            except ProviderError as e:
                last = e
                if not e.retryable:
                    usage.record_llm(self.p, latency_s=time.time() - t0, ok=False, error=str(e), attempts=attempt,
                                     api="anthropic_messages", **meta)
                    raise
            if attempt < max_attempts:
                time.sleep(min(delay, float(pol.get("backoff_max_s", 30))))
                delay *= 2
        usage.record_llm(self.p, latency_s=time.time() - t0, ok=False, error=str(last or "unknown provider failure"),
                         attempts=max_attempts, api="anthropic_messages", **meta)
        raise last or ProviderError("unknown provider failure", retryable=False)
