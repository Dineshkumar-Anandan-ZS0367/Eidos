"""Usage telemetry: a tiny, failure-proof recorder for model calls, retrieval channels, caches and agent steps.

    from eidos import usage
    usage.record("llm_call", role="reasoning", provider="default_llm", model="m", prompt_tokens=812,
                 completion_tokens=96, latency_ms=2310, ok=True)
    with usage.context(source="copilot", run_id=run_id):   # attribution for everything recorded inside
        ...

Guarantees (docs/USAGE_CONTRACTS.md):
- `record()` never raises and never blocks on the database: events go to a bounded in-memory queue that a daemon
  thread writes to `usage_events` in batches (every FLUSH_S seconds or BATCH events). A full queue drops events
  (counted in `stats()`); a failed write drops that batch (logged at debug level).
- Attribution (source, chat_id, message_id, run_id, version_id) comes from the explicit arguments, else the
  innermost `context(...)`, else the process default (`set_default(...)`, e.g. the pipeline run worker).
- Unknown keyword arguments land in the JSONB `extra` column; strings are truncated.
- EIDOS_USAGE_DISABLED=1 turns recording off.
"""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import logging
import os
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterator
from datetime import UTC, datetime

log = logging.getLogger(__name__)

KINDS = ("llm_call", "embedding", "retrieval", "cache", "agent_step", "copilot_step", "other")
SOURCES = ("chat", "copilot", "pipeline", "admin", "api")
REF_KEYS = ("source", "chat_id", "message_id", "run_id", "version_id")
COLUMNS = ("role", "provider", "model", "name", "prompt_tokens", "completion_tokens", "latency_ms", "count", "ok",
           "error")
FLUSH_S = 2.0
BATCH = 500
MAX_QUEUE = 20000

_ctx: contextvars.ContextVar[dict | None] = contextvars.ContextVar("eidos_usage_ctx", default=None)
# measurement stage of the work in progress (Copilot: query_generation / retrieval / llm_reasoning / vision /
# calculation); recorded as extra.stage on every event inside `stage(...)` unless the event names its own
_stage: contextvars.ContextVar[str | None] = contextvars.ContextVar("eidos_usage_stage", default=None)
_default: dict = {}
_queue: deque = deque()
_lock = threading.Lock()
_wake = threading.Event()
_thread: threading.Thread | None = None
_pid: int | None = None
_stats = {"recorded": 0, "written": 0, "dropped": 0, "failed_batches": 0}

# signal (eidos.query.retrieval / eidos.rag.fusion) -> retrieval channel shown on the dashboard
SIGNAL_CHANNEL = {"fulltext": "lexical", "table_row": "lexical", "semantic": "text", "identifier": "identifier",
                  "entity": "identifier", "toc_node": "identifier", "visual": "visual", "visual_grounded": "visual",
                  "graph": "graph", "sheet_title": "sheet_title", "reference": "graph", "subquery": "text"}


def enabled() -> bool:
    return os.environ.get("EIDOS_USAGE_DISABLED", "").strip().lower() not in ("1", "true", "yes", "on")


# ------------------------------------------------------------------------------------------- attribution
@contextlib.contextmanager
def context(**refs) -> Iterator[None]:
    """Attribute every event recorded inside the block (same thread / asyncio task, or a context copied into a
    worker thread). Keys: source, chat_id, message_id, run_id, version_id (None values are ignored)."""
    cur = dict(_ctx.get() or {})
    cur.update({k: str(v) for k, v in refs.items() if v is not None})
    token = _ctx.set(cur)
    try:
        yield
    finally:
        _ctx.reset(token)


@contextlib.contextmanager
def stage(name: str | None) -> Iterator[None]:
    """Tag every event recorded inside the block (same thread / task, or a copied context) with extra.stage."""
    token = _stage.set(str(name)[:32] if name else _stage.get())
    try:
        yield
    finally:
        _stage.reset(token)


def current_stage() -> str | None:
    return _stage.get()


def set_default(**refs) -> None:
    """Process-wide attribution (e.g. the pipeline run worker: source="pipeline", run_id=...)."""
    _default.update({k: str(v) for k, v in refs.items() if v is not None})


def current() -> dict:
    return {**_default, **(_ctx.get() or {})}


# ------------------------------------------------------------------------------------------- recording
def _clip(v, n: int):
    if v is None:
        return None
    s = str(v)
    return s[:n]


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        return round(float(v), 2) if v is not None else None
    except (TypeError, ValueError):
        return None


def _jsonable(v, depth: int = 0):
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v[:500]
    if depth > 3:
        return str(v)[:200]
    if isinstance(v, dict):
        return {str(k)[:64]: _jsonable(x, depth + 1) for k, x in list(v.items())[:50]}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x, depth + 1) for x in list(v)[:50]]
    return str(v)[:200]


def record(kind: str, **fields) -> None:
    """Queue one usage event. Never raises. Columns: role, provider, model, name, prompt_tokens,
    completion_tokens, latency_ms, count, ok (default True), error, source, chat_id, message_id, run_id,
    version_id; anything else goes to `extra`."""
    try:
        if not enabled():
            return
        refs = current()
        row = {"id": uuid.uuid4(), "at": datetime.now(UTC), "kind": _clip(kind or "other", 24)}
        for k in REF_KEYS:
            v = fields.pop(k, None)
            row[k] = _clip(v if v is not None else refs.get(k), 16 if k == "source" else 64)
        row["role"] = _clip(fields.pop("role", None), 32)
        row["provider"] = _clip(fields.pop("provider", None), 64)
        row["model"] = _clip(fields.pop("model", None), 160)
        row["name"] = _clip(fields.pop("name", None), 64)
        row["prompt_tokens"] = _int(fields.pop("prompt_tokens", None))
        row["completion_tokens"] = _int(fields.pop("completion_tokens", None))
        row["latency_ms"] = _float(fields.pop("latency_ms", None))
        row["count"] = _int(fields.pop("count", None))
        ok = fields.pop("ok", True)
        row["ok"] = bool(ok) if ok is not None else True
        row["error"] = _clip(fields.pop("error", None), 500)
        extra = fields.pop("extra", None)
        merged = {**(extra if isinstance(extra, dict) else {}), **fields}
        if merged.get("stage") is None and _stage.get():
            merged["stage"] = _stage.get()
        row["extra"] = _jsonable({k: v for k, v in merged.items() if v is not None})
        with _lock:
            if len(_queue) >= MAX_QUEUE:
                _stats["dropped"] += 1
                return
            _queue.append(row)
            _stats["recorded"] += 1
            full = len(_queue) >= BATCH
        _ensure_thread()
        if full:
            _wake.set()
    except Exception:
        log.debug("usage.record failed", exc_info=True)


def usage_tokens(data) -> tuple[int | None, int | None]:
    """(prompt, completion) tokens of a provider response body: OpenAI-style `usage.prompt_tokens /
    completion_tokens`, Anthropic-style `usage.input_tokens / output_tokens` (+ cache tokens), vLLM pooling
    `usage.prompt_tokens`. (None, None) when the server sent no usage."""
    try:
        u = data.get("usage") if isinstance(data, dict) else None
        if not isinstance(u, dict):
            return None, None
        if "input_tokens" in u or "output_tokens" in u:
            inp = _int(u.get("input_tokens"))
            if inp is not None:
                inp += (_int(u.get("cache_read_input_tokens")) or 0) + (_int(u.get("cache_creation_input_tokens"))
                                                                        or 0)
            return inp, _int(u.get("output_tokens"))
        return _int(u.get("prompt_tokens")), _int(u.get("completion_tokens"))
    except Exception:  # noqa: BLE001
        return None, None


def role_of(provider_key: str | None) -> str | None:
    """Admin role of a provider key (default_llm -> reasoning, default_vlm -> vision, colqwen -> visual_embedding)."""
    if not provider_key:
        return None
    try:
        from eidos.providers.resolve import ROLES

        for role, key in ROLES.items():
            if key == provider_key:
                return role
    except Exception:
        log.debug("usage.role_of failed", exc_info=True)
    return None


def record_llm(provider, *, kind: str = "llm_call", data=None, latency_s: float | None = None, ok: bool = True,
               error: str | None = None, model: str | None = None, **extra) -> None:
    """Helper for the chat / embedding clients: provider row (or a view of it) + response body."""
    try:
        key = getattr(provider, "provider_key", None)
        pt, ct = usage_tokens(data) if data is not None else (None, None)
        record(kind, role=role_of(key) or getattr(provider, "kind", None), provider=key,
               model=model or getattr(provider, "model_name", None), prompt_tokens=pt, completion_tokens=ct,
               latency_ms=latency_s * 1000 if latency_s is not None else None, ok=ok, error=error,
               tokens_reported=pt is not None or ct is not None, **extra)
    except Exception:
        log.debug("usage.record_llm failed", exc_info=True)


def record_retrieval(hits: dict | None, *, ms: dict | None = None, engine: str | None = None,
                     notes: dict | None = None) -> None:
    """One `retrieval` event per channel of one search: name = channel (SIGNAL_CHANNEL), count = results of its
    signals, latency_ms = their summed time, extra.signals = {signal: results}; ok=False when a signal errored."""
    try:
        groups: dict[str, dict] = {}
        for sig, n in (hits or {}).items():
            g = groups.setdefault(SIGNAL_CHANNEL.get(sig, sig), {"count": 0, "ms": None, "signals": {}, "errors": []})
            g["count"] += int(n or 0)
            g["signals"][sig] = int(n or 0)
            t = (ms or {}).get(sig)
            if t is not None:
                g["ms"] = (g["ms"] or 0.0) + float(t)
            note = (notes or {}).get(sig)
            if isinstance(note, str) and note.startswith("error"):
                g["errors"].append(f"{sig}: {note}")
        for ch, g in groups.items():
            record("retrieval", name=ch, count=g["count"], latency_ms=g["ms"], signals=g["signals"], engine=engine,
                   ok=not g["errors"], error="; ".join(g["errors"]) or None)
    except Exception:
        log.debug("usage.record_retrieval failed", exc_info=True)


def cache(name: str, hit: bool, **fields) -> None:
    """One cache lookup: name = plan_cache | retrieval_cache | ..., count = 1 on a hit / 0 on a miss."""
    record("cache", name=name, count=1 if hit else 0, hit=bool(hit), **fields)


def agent_step(step: dict) -> None:
    """The Evidence agent's ToolContext.step hook: one `agent_step` event (name = tool)."""
    try:
        record("agent_step", name=step.get("tool"), latency_ms=step.get("ms"), n=step.get("n"),
               ok=" failed: " not in str(step.get("summary") or ""))
    except Exception:
        log.debug("usage.agent_step failed", exc_info=True)


# ------------------------------------------------------------------------------------------- writer
def _ensure_thread() -> None:
    global _thread, _pid
    if _thread is not None and _thread.is_alive() and _pid == os.getpid():
        return
    with _lock:
        if _thread is not None and _thread.is_alive() and _pid == os.getpid():
            return
        _pid = os.getpid()
        _thread = threading.Thread(target=_loop, name="eidos-usage-writer", daemon=True)
        _thread.start()


def _loop() -> None:
    while True:
        _wake.wait(FLUSH_S)
        _wake.clear()
        try:
            _write_pending()
        except Exception:
            log.debug("usage writer failed", exc_info=True)


_write_lock = threading.Lock()


def _write_pending() -> int:
    written = 0
    with _write_lock:
        while True:
            with _lock:
                batch = [_queue.popleft() for _ in range(min(BATCH, len(_queue)))]
            if not batch:
                return written
            try:
                from sqlalchemy import insert

                from eidos.db.models import UsageEvent
                from eidos.db.session import session_scope

                with session_scope() as s:
                    s.execute(insert(UsageEvent), batch)
                written += len(batch)
                _stats["written"] += len(batch)
            except Exception as e:  # noqa: BLE001 - e.g. table missing before `eidos db-migrate`
                _stats["failed_batches"] += 1
                log.debug("usage batch of %d dropped: %s", len(batch), e)
                return written


def flush(timeout: float = 5.0) -> int:
    """Write everything queued now (tests, process exit). Returns the number of rows written. Never raises."""
    t = time.monotonic()
    n = 0
    try:
        while time.monotonic() - t < timeout:
            got = _write_pending()
            n += got
            with _lock:
                if not _queue:
                    break
            if not got:
                break
    except Exception:
        log.debug("usage.flush failed", exc_info=True)
    return n


def discard() -> None:
    """Drop queued events (tests)."""
    with _lock:
        _queue.clear()


def stats() -> dict:
    with _lock:
        return {**_stats, "queued": len(_queue)}


atexit.register(flush, 3.0)

__all__ = ["KINDS", "SIGNAL_CHANNEL", "SOURCES", "agent_step", "cache", "context", "current", "current_stage", "discard", "enabled", "flush",
           "record", "record_llm", "record_retrieval", "role_of", "set_default", "stage", "stats", "usage_tokens"]
