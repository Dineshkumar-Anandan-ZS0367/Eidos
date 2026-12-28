"""Admin: AI model roles and processing settings.

    GET  /api/admin/models                 one entry per role (reasoning, vision, verifier, docling, embedding,
                                           visual_embedding, classifier)
    PUT  /api/admin/models/{role}          save fields (+ write-only api_key / clear_api_key) -> the role entry
    POST /api/admin/models/{role}/test     tiny live request -> {ok, latency_ms, detail, model_reply?}
    GET  /api/admin/settings               processing toggles (+ the agent `memory` block) from the `generic` profile
    PUT  /api/admin/settings               partial update -> a new `generic` profile version (+ config_audit)

Roles map to provider rows: reasoning -> default_llm, vision -> default_vlm, verifier -> verifier_llm,
docling -> docling, embedding -> default_embedding (read-only), visual_embedding -> colqwen (ColQwen pooling
endpoint, style colqwen_pooling; enabling it is audited because page images are sent to that host), classifier ->
classifier_llm (openai_chat; params.model_size_b declares the model size, at most 9B). Values shown are the EFFECTIVE ones
(Admin > .env > seed, eidos.providers.resolve) with their source per field. For docling, params.extra_body holds
the Docling request options (do_ocr, table_mode, ...). API keys are never returned: has_api_key / api_key_source.
"""

from __future__ import annotations

import copy
import io
import json
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from eidos.db.models import ConfigAudit, ModelProvider, ProcessingProfile
from eidos.db.session import session_scope
from eidos.providers.resolve import (
    ADMIN_MARK,
    CLASSIFIER_MAX_B,
    PREV_SECRET_REF,
    ROLE_KIND,
    ROLE_STYLES,
    ROLES,
    STYLE_ADAPTER,
    admin_fields,
    effective_provider,
    secret_name,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])
ROLE_ORDER = ("reasoning", "vision", "verifier", "docling", "embedding", "visual_embedding", "classifier")
DEFAULT_STYLE = {"docling": "docling_serve", "embedding": "fastembed", "visual_embedding": "colqwen_pooling"}
READ_ONLY_ROLES = ("embedding",)
PROFILE_KEY = "generic"


# ================================================================================ models
def _role(role: str) -> str:
    if role not in ROLES:
        raise HTTPException(404, f"unknown role {role!r}; use one of {', '.join(ROLE_ORDER)}")
    return role


def _row(s, role: str) -> ModelProvider | None:
    return s.scalar(select(ModelProvider).where(ModelProvider.provider_key == ROLES[role]))


def _params_out(role: str, params: dict) -> dict:
    params = dict(params or {})
    if role == "docling":
        return {"temperature": None, "max_tokens": None, "extra_body": params}
    if role == "visual_embedding":
        return {"temperature": None, "max_tokens": None, "extra_body": params.get("extra_body") or {},
                "dim": params.get("dim")}
    out = {"temperature": params.get("temperature"), "max_tokens": params.get("max_tokens"),
           "extra_body": params.get("extra_body") or {}}
    if role == "classifier":
        out["model_size_b"] = params.get("model_size_b")
    return out


def model_out(s, role: str) -> dict:
    row = _row(s, role)
    base = {"role": role, "provider_key": ROLES[role], "read_only": role in READ_ONLY_ROLES}
    if row is None:
        return {**base, "api_style": DEFAULT_STYLE.get(role, "openai_chat"), "base_url": None, "model": None, "has_api_key": False, "api_key_source": "none",
                "params": _params_out(role, {}), "timeout_s": None, "max_concurrency": None, "enabled": False,
                "supports_vision": False, "sources": {}, "configured": False}
    p = effective_provider(row, s)
    return {**base, "api_style": p.api_style, "base_url": p.base_url, "model": p.model_name,
            "has_api_key": bool(p.api_key), "api_key_source": p.api_key_source,
            "params": _params_out(role, p.params), "timeout_s": p.timeout_s, "max_concurrency": p.max_concurrency,
            "enabled": bool(p.active), "supports_vision": bool(p.supports_vision), "sources": p.sources,
            "configured": True}


@router.get("/models")
def list_models() -> list[dict]:
    with session_scope() as s:
        return [model_out(s, r) for r in ROLE_ORDER]


@router.get("/models/{role}")
def get_model(role: str) -> dict:
    with session_scope() as s:
        return model_out(s, _role(role))


class ParamsPut(BaseModel):
    temperature: float | None = Field(None, ge=0, le=2)
    max_tokens: int | None = Field(None, ge=1, le=200000)
    extra_body: dict | None = None
    model_size_b: float | None = Field(None, gt=0, le=10000)  # classifier role: declared model size (billions)


class ModelPut(BaseModel):
    api_style: Literal["openai_chat", "anthropic_messages", "docling_serve", "colqwen_pooling"] | None = None
    base_url: str | None = Field(None, max_length=1000)
    model: str | None = Field(None, max_length=256)
    api_key: str | None = Field(None, max_length=4000)  # write-only
    clear_api_key: bool = False
    params: ParamsPut | None = None
    timeout_s: float | None = Field(None, gt=0, le=36000)
    max_concurrency: int | None = Field(None, ge=1, le=256)
    enabled: bool | None = None
    supports_vision: bool | None = None


def _snapshot(row: ModelProvider) -> dict:
    return json.loads(json.dumps({k: getattr(row, k) for k in (
        "provider_key", "kind", "adapter", "base_url", "model_name", "secret_ref", "params", "timeout_s",
        "max_concurrency", "supports_vision", "active")}, default=str))


@router.put("/models/{role}")
def put_model(role: str, body: ModelPut, request: Request) -> dict:
    role = _role(role)
    if role in READ_ONLY_ROLES:
        raise HTTPException(409, f"the {role} role is read-only")
    sent = {k for k in body.model_fields_set if getattr(body, k) is not None}
    allowed = ROLE_STYLES[role]
    if "api_style" in sent and body.api_style not in allowed:
        if len(allowed) == 1:
            raise HTTPException(422, f"the {role} role only supports api_style {allowed[0]}")
        raise HTTPException(422, f"api_style must be one of {', '.join(allowed)}")
    if "base_url" in sent and body.base_url.strip() and not body.base_url.strip().startswith(("http://", "https://")):
        raise HTTPException(422, "base_url must start with http:// or https://")
    with session_scope() as s:
        row = _row(s, role)
        if row is None:  # e.g. verifier_llm on a database seeded before it existed
            row = ModelProvider(provider_key=ROLES[role], kind=ROLE_KIND[role],
                                adapter=STYLE_ADAPTER[DEFAULT_STYLE.get(role, "openai_chat")],
                                params={"dim": 320} if role == "visual_embedding" else {}, retry_policy={},
                                active=False,
                                supports_json_schema=role not in ("docling", "visual_embedding"),
                                supports_vision=role in ("vision", "visual_embedding"), timeout_s=120,
                                max_concurrency=4)
            s.add(row)
            s.flush()
        before = _snapshot(row)
        params = copy.deepcopy(row.params or {})
        marks = set(params.get(ADMIN_MARK) or [])
        if "api_style" in sent:
            row.adapter = STYLE_ADAPTER[body.api_style]
            marks.add("api_style")
        if "base_url" in sent:
            row.base_url = body.base_url.strip().rstrip("/") or None
            marks.add("base_url")
        if "model" in sent and role != "docling":
            row.model_name = body.model.strip() or None
            marks.add("model")
        if "timeout_s" in sent:
            row.timeout_s = float(body.timeout_s)
            marks.add("timeout_s")
        if "max_concurrency" in sent:
            row.max_concurrency = int(body.max_concurrency)
            marks.add("max_concurrency")
        if "enabled" in sent:
            row.active = bool(body.enabled)
            marks.add("enabled")
        if "supports_vision" in sent and role != "docling":
            row.supports_vision = bool(body.supports_vision)
            marks.add("supports_vision")
        if body.params is not None:
            ps = body.params.model_fields_set
            if role == "docling":
                if "extra_body" in ps:
                    params = {k: v for k, v in params.items() if str(k).startswith("_")} | (body.params.extra_body
                                                                                          or {})
            elif role == "visual_embedding":  # no sampling params; extra_body only (never `dimensions`)
                if "extra_body" in ps:
                    eb = dict(body.params.extra_body or {})
                    if "dimensions" in eb:
                        raise HTTPException(422, "the ColQwen pooling endpoint does not support `dimensions`")
                    params["extra_body"] = eb
            else:
                for k in ("temperature", "max_tokens") + (("model_size_b",) if role == "classifier" else ()):
                    if k in ps:
                        if getattr(body.params, k) is None:
                            params.pop(k, None)
                        else:
                            params[k] = getattr(body.params, k)
                if "extra_body" in ps:
                    params["extra_body"] = body.params.extra_body or {}
            marks.add("params")
        key_action = None
        name = secret_name(row.provider_key)
        if body.api_key and body.api_key.strip():
            from eidos.providers.resolve import clean_key
            from eidos.secrets import set_secret

            set_secret(name, clean_key(body.api_key) or body.api_key.strip(), s)
            if row.secret_ref != name:
                params[PREV_SECRET_REF] = row.secret_ref
                row.secret_ref = name
            key_action = "set"
        elif body.clear_api_key:
            from eidos.secrets import delete_secret

            delete_secret(name, s)
            if row.secret_ref == name:
                row.secret_ref = params.pop(PREV_SECRET_REF, None)
            key_action = "cleared"
        params[ADMIN_MARK] = sorted(marks)
        row.params = params
        s.flush()
        after = _snapshot(row)
        if before != after or key_action:
            s.add(ConfigAudit(table_name="model_providers", row_id=row.id, action="admin_update", before=before,
                              after={**after, **({"api_key": key_action} if key_action else {})}, actor="admin"))
            from eidos.audit import record

            fields = sorted(k for k in after if before.get(k) != after.get(k) and k != "params") + (
                ["params"] if before.get("params") != after.get("params") else [])
            record(s, "admin.model_update", "model_provider", row.provider_key,
                   f"Updated {role} model settings ({', '.join(fields + (['api key ' + key_action] if key_action else [])) or 'no field changes'})",
                   {"role": role, "fields": fields, "api_key": key_action,
                    "model": after.get("model_name"), "base_url": after.get("base_url")}, request=request)
            if role == "visual_embedding" and after.get("active") and (
                    not before.get("active") or before.get("base_url") != after.get("base_url")):
                host = _host(effective_provider(row, s).base_url)
                record(s, "admin.visual_embedding_enabled", "model_provider", row.provider_key,
                       f"Visual embedding enabled: page images will be sent to {host}",
                       {"role": role, "host": host, "model": after.get("model_name")}, request=request)
        s.flush()
        return model_out(s, role)


def _host(url: str | None) -> str:
    from urllib.parse import urlparse

    return (urlparse(url or "").netloc or url or "(no base URL)")


def _tiny_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (220, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _test_docling(p) -> dict:
    from eidos.docling.client import DoclingClient

    c = DoclingClient(base_url=p.base_url or "http://localhost:5001")
    c.headers = {"X-Api-Key": p.api_key} if p.api_key else {}
    t = time.perf_counter()
    h = c.health()
    caps = c.capabilities() if h.get("ok") else None
    ms = int((time.perf_counter() - t) * 1000)
    if not h.get("ok"):
        return {"ok": False, "latency_ms": ms, "detail": f"Docling not reachable at {c.base_url}: "
                f"{h.get('error') or h.get('status')}", "health": h}
    ver = h.get("version")
    vtxt = ""
    if isinstance(ver, dict):
        vtxt = " " + ", ".join(f"{k} {v}" for k, v in list(ver.items())[:3])
    return {"ok": True, "latency_ms": ms, "detail": f"Docling is up at {c.base_url}{vtxt}", "health": h,
            "version": ver, "capabilities": caps}


def _test_chat(role: str, p) -> dict:
    from eidos.providers import get_chat_client
    from eidos.providers.openai_compat import image_part

    p.retry_policy = {"max_attempts": 1}  # a test is one request, no retries
    if role == "vision":
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "What colour is this square? Reply with one word."}, image_part(_tiny_png())]}]
    else:
        messages = [{"role": "user", "content": "Reply with the single word OK."}]
    from eidos import usage

    t = time.perf_counter()
    try:
        with usage.context(source="admin"):
            res = get_chat_client(p).chat(messages, max_tokens=16)
    except Exception as e:  # noqa: BLE001 - reported to the Admin screen
        return {"ok": False, "latency_ms": int((time.perf_counter() - t) * 1000),
                "detail": f"{type(e).__name__}: {str(e)[:300]}"}
    return {"ok": True, "latency_ms": int((time.perf_counter() - t) * 1000),
            "detail": f"{res.model or p.model_name} answered ({p.api_style})", "model_reply": (res.content or "")[:300]}


def _test_visual(p) -> dict:
    """ColQwen: one short text and one tiny synthetic image -> vector counts, dim, latency."""
    from eidos.providers import colqwen

    p.retry_policy = {"max_attempts": 1}  # a test is one request each, no retries
    t = time.perf_counter()
    try:
        c = colqwen.client_for(p)
        q = c.embed_query("pump P-101 suction line")
        tq = int((time.perf_counter() - t) * 1000)
        img = c.embed_image(_tiny_png())
    except Exception as e:  # noqa: BLE001 - reported to the Admin screen
        return {"ok": False, "latency_ms": int((time.perf_counter() - t) * 1000),
                "detail": f"{type(e).__name__}: {str(e)[:300]}"}
    ms = int((time.perf_counter() - t) * 1000)
    return {"ok": True, "latency_ms": ms,
            "detail": f"{p.model_name}: text -> {q.shape[0]} vectors x {q.shape[1]}, image -> {img.shape[0]} "
                      f"vectors x {img.shape[1]} (text {tq} ms, image {ms - tq} ms) at {_host(p.base_url)}",
            "vectors": {"text": int(q.shape[0]), "image": int(img.shape[0]), "dim": int(q.shape[1])}}


def _classifier_warning(p) -> str | None:
    from eidos.providers import classifier_size_b

    size = classifier_size_b(p)
    if size is None:
        return f"params.model_size_b is not set: declare the model size (at most {CLASSIFIER_MAX_B:g}B)"
    if size > CLASSIFIER_MAX_B:
        return f"model_size_b {size:g} is above the {CLASSIFIER_MAX_B:g}B limit for the classifier role"
    return None


@router.post("/models/{role}/test")
def test_model(role: str) -> dict:
    """Live check of the saved (effective) configuration, also when the role is disabled."""
    role = _role(role)
    with session_scope() as s:
        row = _row(s, role)
        if row is None:
            raise HTTPException(404, f"no provider configured for {role}")
        p = effective_provider(row, s)
    if role == "embedding":
        return {"ok": True, "latency_ms": 0, "detail": f"local {p.adapter} model {p.model_name} (read-only, "
                "not tested here)"}
    if role == "docling":
        return _test_docling(p)
    if not p.base_url or not p.model_name:
        return {"ok": False, "latency_ms": 0, "detail": "base URL and model must be set"}
    if role == "visual_embedding":
        return _test_visual(p)
    if role == "classifier":
        from eidos.providers import _Override
        from eidos.providers.resolve import META_PARAMS

        out = _test_chat(role, _Override(p, params={k: v for k, v in (p.params or {}).items()
                                                    if k not in META_PARAMS}))
        warn = _classifier_warning(p)
        if warn:
            out["warning"] = warn
            out["detail"] = f"{out.get('detail') or ''} - warning: {warn}".strip(" -")
        return out
    return _test_chat(role, p)


# ================================================================================ settings
def _profile_row(s) -> ProcessingProfile | None:
    return s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == PROFILE_KEY,
                                                    ProcessingProfile.active.is_(True))
                    .order_by(ProcessingProfile.version.desc()).limit(1))


def settings_out(settings: dict, version: int | None) -> dict:
    vlm = settings.get("vlm") or {}
    cmc = settings.get("cross_model_confirmation") or {}
    q = settings.get("query") or {}
    conc = settings.get("concurrency") or {}
    dvlm = ((settings.get("docling") or {}).get("vlm_pipeline") or {})
    from eidos.extract.docling_stage import DEFAULT_VLM_PIPELINE

    return {"vision_extraction": bool(vlm.get("enabled", True)),
            "docling_vlm_pipeline": bool(dvlm.get("enabled", DEFAULT_VLM_PIPELINE["enabled"])),
            "docling_vlm_preset": str(dvlm.get("preset") or DEFAULT_VLM_PIPELINE["preset"]),
            "docling_vlm_scope": "all" if dvlm.get("scope") == "all" else "drawings",
            "cross_model_confirmation": {"extraction": bool(cmc.get("extraction", False)),
                                         "chat": bool(cmc.get("chat", False))},
            "chat_use_llm": bool(q.get("use_llm_answer", True)), "workers": int(conc.get("pages", 8)),
            "visual_indexing": bool((settings.get("visual") or {}).get("enabled", True)),
            "default_chat_engine": "evidence" if q.get("default_engine") == "evidence" else "toc",
            "evidence_pipeline": "v2" if (settings.get("rag") or {}).get("pipeline") == "v2" else "v1",
            "docling_concurrency": int(conc.get("docling", 2)), "profile_key": PROFILE_KEY,
            "profile_version": version, "memory": memory_out(settings), **_model_concurrency()}


MEMORY_SWITCHES = ("enabled", "agent_proposals", "auto_activate_from_hitl")
MEMORY_LIMITS = ("max_entry_chars", "max_chars_per_scope", "max_proposals_per_answer")
MEMORY_COPILOT = ("plan_hints", "learn_from_schema", "learn_from_corrections", "learn_from_aliases")


def memory_out(settings: dict) -> dict:
    """The agent-memory switches and limits of the profile `memory` block (missing keys: eidos.memory DEFAULTS)."""
    from eidos.index.config import deep_merge
    from eidos.memory.service import DEFAULTS

    m = deep_merge(DEFAULTS, settings.get("memory") or {})
    return {**{k: bool(m.get(k)) for k in MEMORY_SWITCHES}, **{k: int(m.get(k) or 0) for k in MEMORY_LIMITS},
            "conversation": {"enabled": bool((m.get("conversation") or {}).get("enabled"))},
            "copilot": {k: bool((m.get("copilot") or {}).get(k)) for k in MEMORY_COPILOT}}


CONC_ROLES = {"vision_concurrency": "vision", "verifier_concurrency": "verifier",
              "reasoning_concurrency": "reasoning", "visual_embedding_concurrency": "visual_embedding",
              "classifier_concurrency": "classifier"}


def _model_concurrency() -> dict:
    """Parallel API calls per model (the provider's max_concurrency, as effectively resolved)."""
    from eidos.registry import get_provider

    out = {}
    for field, role in CONC_ROLES.items():
        try:
            p = get_provider(ROLES[role])
            out[field] = int(p.max_concurrency or 1) if p is not None else None
        except Exception:  # noqa: BLE001 - provider missing
            out[field] = None
    return out


def _set_model_concurrency(s, role: str, value: int) -> None:
    row = _row(s, role)
    if row is None or int(row.max_concurrency or 0) == value and "max_concurrency" in admin_fields(row):
        return
    params = copy.deepcopy(row.params or {})
    marks = set(params.get(ADMIN_MARK) or [])
    before = _snapshot(row)
    row.max_concurrency = value
    marks.add("max_concurrency")
    params[ADMIN_MARK] = sorted(marks)
    row.params = params
    s.flush()
    s.add(ConfigAudit(table_name="model_providers", row_id=row.id, action="admin_update", before=before,
                      after=_snapshot(row), actor="admin"))


@router.get("/docling/presets")
def docling_presets() -> dict:
    """VLM pipeline presets offered by the configured Docling Serve (GET /v1/capabilities)."""
    from eidos.docling.client import DoclingClient

    try:
        cap = DoclingClient().capabilities() or {}
    except Exception as e:  # noqa: BLE001 - server unreachable: the UI falls back to a text field
        return {"reachable": False, "error": str(e)[:200], "default": None, "presets": []}
    stage = ((cap.get("stages") or {}).get("vlm_pipeline") or {})
    presets = [{"id": p.get("id"), "name": p.get("name") or p.get("id"), "description": p.get("description")}
               for p in stage.get("presets") or [] if p.get("id") and p.get("id") != "default"]
    return {"reachable": bool(cap), "default": stage.get("default"), "presets": presets}


@router.get("/settings")
def get_settings_() -> dict:
    with session_scope() as s:
        row = _profile_row(s)
        return settings_out(dict(row.settings or {}) if row else {}, row.version if row else None)


class CrossModel(BaseModel):
    extraction: bool | None = None
    chat: bool | None = None


class MemoryConversationPut(BaseModel):
    enabled: bool | None = None


class MemoryCopilotPut(BaseModel):
    plan_hints: bool | None = None
    learn_from_schema: bool | None = None
    learn_from_corrections: bool | None = None
    learn_from_aliases: bool | None = None


class MemoryPut(BaseModel):
    """Profile `memory` block (agent memory: notes on how to find things; never evidence, never a value)."""
    enabled: bool | None = None
    agent_proposals: bool | None = None
    auto_activate_from_hitl: bool | None = None
    max_entry_chars: int | None = Field(None, ge=1)
    max_chars_per_scope: int | None = Field(None, ge=1)
    max_proposals_per_answer: int | None = Field(None, ge=0)
    conversation: MemoryConversationPut | None = None
    copilot: MemoryCopilotPut | None = None


class SettingsPut(BaseModel):
    vision_extraction: bool | None = None
    docling_vlm_pipeline: bool | None = None  # Granite Docling (VLM pipeline) for drawing / datasheet pages
    docling_vlm_preset: str | None = Field(None, max_length=64)
    docling_vlm_scope: Literal["drawings", "all"] | None = None  # drawing/datasheet pages only, or every page
    # parallel API calls per model (stored on the model provider, like the Models card's "max concurrent requests")
    vision_concurrency: int | None = Field(None, ge=1, le=256)
    verifier_concurrency: int | None = Field(None, ge=1, le=256)
    reasoning_concurrency: int | None = Field(None, ge=1, le=256)
    visual_embedding_concurrency: int | None = Field(None, ge=1, le=256)
    classifier_concurrency: int | None = Field(None, ge=1, le=256)
    visual_indexing: bool | None = None  # profile visual.enabled: the `visual_index` background stage runs
    default_chat_engine: Literal["toc", "evidence"] | None = None  # profile query.default_engine for new chats
    evidence_pipeline: Literal["v1", "v2"] | None = None  # profile rag.pipeline (eidos.rag.pipeline_v2)
    cross_model_confirmation: CrossModel | None = None
    chat_use_llm: bool | None = None
    workers: int | None = Field(None, ge=1, le=128)
    docling_concurrency: int | None = Field(None, ge=1, le=64)
    memory: MemoryPut | None = None  # profile memory block (agent memory switches and limits)


def _put_memory(new: dict, body: MemoryPut) -> None:
    """Changed memory fields into the profile `memory` block; every other key of the block is kept."""
    m = dict(new.get("memory") or {})
    for k in MEMORY_SWITCHES + MEMORY_LIMITS:
        v = getattr(body, k)
        if v is not None:
            m[k] = v
    for sub, fields in (("conversation", ("enabled",)), ("copilot", MEMORY_COPILOT)):
        part = getattr(body, sub)
        if part is None:
            continue
        d = dict(m.get(sub) or {})
        for k in fields:
            v = getattr(part, k)
            if v is not None:
                d[k] = v
        m[sub] = d
    if m != (new.get("memory") or {}):
        new["memory"] = m


@router.put("/settings")
def put_settings(body: SettingsPut, request: Request) -> dict:
    """Saves the changed toggles as a new version of the `generic` processing profile (config_audit row
    "new_version"). Runs already created keep their config snapshot."""
    from eidos.ui_data.write import new_profile_version

    with session_scope() as s:
        row = _profile_row(s)
        current = copy.deepcopy(dict(row.settings or {})) if row else {}
    new = copy.deepcopy(current)

    def block(k: str) -> dict:
        new[k] = dict(new.get(k) or {})
        return new[k]

    conc_sent = {f: getattr(body, f) for f in CONC_ROLES if getattr(body, f) is not None}
    if conc_sent:
        with session_scope() as s:
            missing = [CONC_ROLES[f] for f in conc_sent if _row(s, CONC_ROLES[f]) is None]
        if missing:
            raise HTTPException(409, f"configure the {', '.join(missing)} model(s) in Admin -> Models first")
        from eidos.audit import record

        with session_scope() as s:
            for f, v in conc_sent.items():
                _set_model_concurrency(s, CONC_ROLES[f], int(v))
            record(s, "admin.concurrency_update", "model_provider", None,
                   "Updated parallel API calls: " + ", ".join(f"{CONC_ROLES[f]} {v}" for f, v in conc_sent.items()),
                   conc_sent, request=request)
    if body.vision_extraction is not None:
        block("vlm")["enabled"] = body.vision_extraction
    if body.docling_vlm_pipeline is not None or body.docling_vlm_preset or body.docling_vlm_scope:
        d = block("docling")
        vp = dict(d.get("vlm_pipeline") or {})
        if body.docling_vlm_pipeline is not None:
            vp["enabled"] = body.docling_vlm_pipeline
        if body.docling_vlm_preset:
            vp["preset"] = body.docling_vlm_preset.strip()
        if body.docling_vlm_scope:
            vp["scope"] = body.docling_vlm_scope
        d["vlm_pipeline"] = vp
    if body.cross_model_confirmation is not None:
        cm = block("cross_model_confirmation")
        cm.setdefault("provider_key", "verifier_llm")
        for k in ("extraction", "chat"):
            v = getattr(body.cross_model_confirmation, k)
            if v is not None:
                cm[k] = v
    if body.chat_use_llm is not None:
        block("query")["use_llm_answer"] = body.chat_use_llm
    if body.visual_indexing is not None:
        block("visual")["enabled"] = body.visual_indexing
    if body.default_chat_engine is not None:
        block("query")["default_engine"] = body.default_chat_engine
    if body.evidence_pipeline is not None and body.evidence_pipeline != ((current.get("rag") or {}).get("pipeline")
                                                                         or "v1"):
        block("rag")["pipeline"] = body.evidence_pipeline
    if body.workers is not None:
        block("concurrency")["pages"] = body.workers
    if body.docling_concurrency is not None:
        block("concurrency")["docling"] = body.docling_concurrency
    if body.memory is not None:
        _put_memory(new, body.memory)
    if new == current and row is not None:
        return settings_out(current, row.version)
    out = new_profile_version(PROFILE_KEY, new, actor="admin")
    from eidos.audit import record

    with session_scope() as s:
        record(s, "admin.settings_update", "processing_profile", PROFILE_KEY,
               f"Updated processing settings (profile version {out['version']})",
               {k: v for k, v in body.model_dump(exclude_none=True).items()}, request=request)
    return settings_out(new, out["version"])


@router.get("/audit")
def audit_log(action: str | None = Query(None, description="exact action, or a prefix ending with *"),
              q: str | None = Query(None), target_id: str | None = Query(None),
              limit: int = Query(100, ge=1, le=500), before: str | None = Query(None)) -> list[dict]:
    """Audit trail (newest first): chat/project/file/document deletes, renames, moves, runs, Admin changes."""
    from datetime import datetime

    from eidos.audit import list_entries

    with session_scope() as s:
        return list_entries(s, action=action, q=q, target_id=target_id, limit=limit,
                            before=datetime.fromisoformat(before) if before else None)
