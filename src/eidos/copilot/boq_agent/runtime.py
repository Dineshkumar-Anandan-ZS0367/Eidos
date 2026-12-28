"""Per-row runtime of the BOQ agent: model clients (counted), structured JSON calls, budgets.

Clients are never part of the graph state (not serialisable): nodes ask for them here. Every call goes through a
CountingClient so the row's model calls and tokens are known (state.token_usage) and its budgets enforced.
Tests replace clients through OVERRIDES ("reasoning", "vision", "critic": a client object or a factory).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

OVERRIDES: dict[str, Any] = {}  # role -> client | callable() -> client (tests / hooks)


@dataclass
class Meter:
    """Model calls and tokens of one node execution (thread-safe; merged into state.token_usage)."""

    llm_calls: int = 0
    vlm_calls: int = 0
    critic_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    errors: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, kind: str, raw: Any = None, *, error: bool = False) -> None:
        usage = (raw or {}).get("usage") if isinstance(raw, dict) else None
        with self._lock:
            setattr(self, f"{kind}_calls", getattr(self, f"{kind}_calls") + 1)
            if error:
                self.errors += 1
            if isinstance(usage, dict):
                self.prompt_tokens += int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
                self.completion_tokens += int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("llm_calls", "vlm_calls", "critic_calls", "prompt_tokens",
                                              "completion_tokens", "errors")}


def merge_usage(total: dict | None, meter: Meter | dict | None) -> dict:
    out = dict(total or {})
    for k, v in (meter.as_dict() if isinstance(meter, Meter) else (meter or {})).items():
        out[k] = int(out.get(k) or 0) + int(v or 0)
    out["tokens"] = int(out.get("prompt_tokens") or 0) + int(out.get("completion_tokens") or 0)
    return out


class CountingClient:
    """Wraps a chat client: counts calls / tokens into a Meter; refuses calls once the row budget says so."""

    def __init__(self, inner, meter: Meter, kind: str = "llm", allow=None):
        self.inner, self.meter, self.kind, self.allow = inner, meter, kind, allow
        self.model_name = getattr(inner, "model_name", None) or getattr(getattr(inner, "provider", None),
                                                                         "model_name", None)

    def chat(self, *a, **k):
        if self.allow is not None and not self.allow(self.kind):
            raise RuntimeError(f"budget exhausted ({self.kind})")
        try:
            res = self.inner.chat(*a, **k)
        except Exception:
            self.meter.add(self.kind, error=True)
            raise
        self.meter.add(self.kind, getattr(res, "raw", None))
        return res

    def __getattr__(self, name):  # provider attributes (supports_vision, provider ...)
        return getattr(self.inner, name)


def _provider_client(key: str | None):
    if not key:
        return None
    try:
        from eidos.providers import get_chat_client

        return get_chat_client(key)
    except Exception as e:  # noqa: BLE001 - not configured: the caller degrades (deterministic path)
        log.info("chat client %s unavailable: %s", key, e)
        return None


def _override(role: str):
    o = OVERRIDES.get(role)
    if o is None:
        return None
    return o() if callable(o) and not hasattr(o, "chat") else o


def reasoning_client(meter: Meter, allow=None):
    inner = _override("reasoning")
    if inner is None:
        from eidos.copilot import caches

        inner = _provider_client(caches.copilot_settings().get("reasoning_provider") or "default_llm")
    return CountingClient(inner, meter, "llm", allow) if inner is not None else None


def vision_client(meter: Meter, allow=None):
    inner = _override("vision")
    if inner is None:
        from eidos.copilot import caches

        inner = _provider_client(caches.copilot_settings().get("vision_provider") or "default_vlm")
    return CountingClient(inner, meter, "vlm", allow) if inner is not None else None


def critic_client(meter: Meter, cfg: dict, allow=None) -> tuple[Any, dict]:
    """(client, info): the verifier role (independent model), else the fallback provider with a warning."""
    inner = _override("critic")
    info: dict = {"role": cfg.get("provider_role") or "verifier"}
    if inner is not None:
        info.update(provider="override", fallback=False)
        return CountingClient(inner, meter, "critic", allow), info
    from eidos.providers.resolve import ROLES

    key = ROLES.get(str(info["role"]), str(info["role"]))
    inner = _provider_client(key)
    info.update(provider=key, fallback=False)
    if inner is None and cfg.get("fallback_provider"):
        log.warning("critic provider %s unavailable; falling back to %s (less independent)", key,
                    cfg["fallback_provider"])
        inner = _provider_client(cfg["fallback_provider"])
        info.update(provider=cfg["fallback_provider"], fallback=True)
    if inner is None:
        return None, {**info, "provider": None}
    return CountingClient(inner, meter, "critic", allow), info


def _parse(res) -> dict | None:
    parsed = getattr(res, "parsed", None)
    if parsed is None:
        try:
            from eidos.rag.llm import extract_json

            parsed = extract_json(getattr(res, "content", "") or "")
        except Exception:  # noqa: BLE001
            parsed = None
    return parsed if isinstance(parsed, dict) else None


def _finish_reason(res) -> str | None:
    try:
        return (getattr(res, "raw", None) or {})["choices"][0].get("finish_reason")
    except Exception:  # noqa: BLE001
        return None


def json_call(client, system: str, user: str, schema: dict, *, name: str = "output",
              max_tokens: int | None = None, retries: int = 1) -> tuple[dict | None, dict]:
    """One structured call -> (parsed JSON or None, info {model, latency_s, error, retried, finish_reason}).
    A reply without a JSON object is asked again once (`retries`) with a JSON-only reminder - and twice the token
    limit when the reply was cut (finish_reason length); each retry is a counted model call."""
    if client is None:
        return None, {"error": "no model configured"}
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    kw = {"json_schema": schema, "schema_name": name}
    if max_tokens:
        kw["max_tokens"] = max_tokens
    info: dict = {}
    for attempt in range(retries + 1):
        try:
            res = client.chat(msgs, **kw)
        except Exception as e:  # noqa: BLE001 - one failed call never fails the row
            return None, {**info, "error": f"{type(e).__name__}: {e}"[:300]}
        info.update(model=getattr(res, "model", None), latency_s=getattr(res, "latency_s", None))
        parsed = _parse(res)
        if parsed is not None:
            info.pop("error", None)
            return parsed, info
        fr = _finish_reason(res)
        info.update(error="no JSON object in the reply", finish_reason=fr)
        if attempt < retries:
            info["retried"] = attempt + 1
            if fr == "length" and kw.get("max_tokens"):
                kw["max_tokens"] = int(kw["max_tokens"]) * 2
            msgs = [*msgs[:2], {"role": "assistant", "content": (getattr(res, "content", "") or "")[-2000:]},
                    {"role": "user", "content": "Your reply did not contain the JSON object. Reply again with ONLY "
                                                "the JSON object that follows the schema - no prose, no code fence."}]
    return None, info


@dataclass
class RowBudget:
    """Budgets of one row from the agent settings and the usage so far (state.token_usage, retry counters)."""

    cfg: dict
    usage: dict
    deadline: float | None
    queries_run: int = 0

    def remaining(self, kind: str) -> int | None:
        b = self.cfg or {}
        if kind == "llm":
            lim, used = b.get("max_llm_calls_per_row"), int(self.usage.get("llm_calls") or 0) + int(
                self.usage.get("critic_calls") or 0)
        elif kind == "vlm":
            lim, used = b.get("max_vlm_calls_per_row"), int(self.usage.get("vlm_calls") or 0)
        elif kind == "critic":
            return self.remaining("llm")
        elif kind == "queries":
            lim, used = b.get("max_queries_per_row"), self.queries_run
        elif kind == "tokens":
            lim, used = b.get("max_tokens_per_row"), int(self.usage.get("tokens") or 0)
        else:
            return None
        return None if lim is None else max(0, int(lim) - used)

    def allows(self, kind: str) -> bool:
        if self.timed_out():
            return False
        if kind in ("llm", "critic", "vlm") and (self.remaining("tokens") == 0):
            return False
        r = self.remaining(kind)
        return r is None or r > 0

    def timed_out(self) -> bool:
        return self.deadline is not None and time.time() > self.deadline


def budget_of(state: dict, cfg: dict) -> RowBudget:
    return RowBudget(cfg=cfg.get("budgets") or {}, usage=dict(state.get("token_usage") or {}),
                     deadline=state.get("deadline"),
                     queries_run=len(state.get("executed_queries") or []))


__all__ = ["OVERRIDES", "CountingClient", "Meter", "RowBudget", "budget_of", "critic_client", "json_call",
           "merge_usage", "reasoning_client", "vision_client"]
