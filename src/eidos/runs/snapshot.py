"""Config snapshot of a run: providers, processing profiles and prompt templates, frozen when the run is created.

The worker runs with env EIDOS_RUN_ID; eidos.registry.get_provider / get_profile / get_prompt then read the
snapshot instead of the live config tables, so Admin edits only affect new runs (resumes keep the snapshot).

Secrets are never stored: a provider keeps its `secret_ref` (a reference name) and `has_key` (whether a key
was resolvable when the run was created). The key itself is resolved live by the client, as before.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from eidos.db.models import (
    AppSecret,
    ModelProvider,
    PipelineRun,
    ProcessingProfile,
    PromptAssignment,
    PromptTemplate,
)
from eidos.db.session import session_scope

log = logging.getLogger("eidos.runs.snapshot")

SNAPSHOT_VERSION = 1
_PROVIDER_SKIP = {"created_at", "updated_at"}
_SECRET_KEYS = {"api_key", "apikey", "password", "secret", "x-api-key", "authorization", "access_token"}


# ---------------------------------------------------------------------------------------------- capture
def _jsonable(v, strip_secrets: bool = False):
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x, strip_secrets) for k, x in v.items() if not (strip_secrets and _secretish(k))}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x, strip_secrets) for x in v]
    return v


def _secretish(key) -> bool:
    k = str(key).lower()
    return k in _SECRET_KEYS or k.endswith("_api_key")


def _has_key(s: Session, secret_ref: str | None) -> bool:
    if not secret_ref:
        return False
    from eidos.settings import resolve_secret

    if resolve_secret(secret_ref):
        return True
    try:
        return s.get(AppSecret, secret_ref) is not None
    except Exception:  # noqa: BLE001 - app_secrets missing on an old database
        return False


def provider_dict(s: Session, p) -> dict:
    """Every mapped column of a provider row (or of the effective row the registry returns), minus secrets."""
    out = {}
    for col in ModelProvider.__table__.columns:
        if col.key in _PROVIDER_SKIP or _secretish(col.key):
            continue
        out[col.key] = _jsonable(getattr(p, col.key, None), strip_secrets=True)
    # non-column attributes an effective-config resolver may set on the row (e.g. api style, value sources)
    cols = {c.key for c in ModelProvider.__table__.columns}
    extra = {k: _jsonable(v, strip_secrets=True) for k, v in vars(p).items()
             if not k.startswith("_") and k not in cols and not _secretish(k)
             and isinstance(v, (str, int, float, bool, dict, list, type(None)))}
    if extra:
        out["extra"] = extra
    out["has_key"] = _has_key(s, getattr(p, "secret_ref", None))
    return out


def capture(s: Session) -> dict:
    """Snapshot of the effective config now (call outside a worker, i.e. without EIDOS_RUN_ID)."""
    from eidos import registry

    providers = {}
    for key in s.scalars(select(ModelProvider.provider_key).where(ModelProvider.active.is_(True))):
        p = registry.get_provider(key, s)
        if p is not None:
            providers[key] = provider_dict(s, p)
    profiles = {}
    for key in s.scalars(select(ProcessingProfile.profile_key).where(ProcessingProfile.active.is_(True))
                         .distinct()):
        prof = registry.get_profile(key, s)
        if prof:
            profiles[key] = _jsonable(prof)
    templates = {}
    for t in s.scalars(select(PromptTemplate).where(PromptTemplate.status == "active")
                       .order_by(PromptTemplate.prompt_key, PromptTemplate.version)):
        templates[t.prompt_key] = {"template_id": str(t.id), "version": t.version}  # highest version wins
    assignments = [{"prompt_key": a.prompt_key, "domain": a.domain, "object_type": a.object_type,
                    "priority": a.priority, "template_id": str(a.prompt_template_id)}
                   for a in s.scalars(select(PromptAssignment).where(PromptAssignment.active.is_(True))
                                      .order_by(PromptAssignment.priority))]
    return {"version": SNAPSHOT_VERSION, "captured_at": datetime.now().astimezone().isoformat(),
            "providers": providers, "profiles": profiles,
            "prompts": {"templates": templates, "assignments": assignments}}


# ---------------------------------------------------------------------------------------------- reads
_CACHE: dict[str, dict] = {}
_LOCK = threading.Lock()


def current_run_id() -> str | None:
    rid = (os.environ.get("EIDOS_RUN_ID") or "").strip()
    return rid or None


def active_snapshot() -> dict | None:
    """The config snapshot of the run this process executes (env EIDOS_RUN_ID), else None. Cached per run."""
    rid = current_run_id()
    if not rid:
        return None
    with _LOCK:
        if rid in _CACHE:
            return _CACHE[rid] or None
    snap: dict = {}
    try:
        with session_scope() as s:
            run = s.get(PipelineRun, uuid.UUID(rid))
            snap = dict(run.config_snapshot or {}) if run is not None else {}
    except Exception as e:  # noqa: BLE001 - a broken snapshot falls back to the live config
        log.warning("run %s: config snapshot unavailable (%s); using the live config", rid, e)
    with _LOCK:
        _CACHE[rid] = snap
    return snap or None


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def snapshot_provider(key: str) -> ModelProvider | None:
    """A transient (never added to a session) ModelProvider built from the snapshot, or None when the run has
    no snapshot entry for this key (the caller then reads the live row)."""
    snap = active_snapshot()
    d = ((snap or {}).get("providers") or {}).get(key)
    if not d:
        return None
    cols = {c.key for c in ModelProvider.__table__.columns}
    kw = {k: v for k, v in d.items() if k in cols}
    if kw.get("id"):
        try:
            kw["id"] = uuid.UUID(str(kw["id"]))
        except ValueError:
            kw.pop("id")
    prov = ModelProvider(**kw)
    for k, v in (d.get("extra") or {}).items():
        if k not in cols:
            setattr(prov, k, v)
    prov.has_key = bool(d.get("has_key"))
    return prov


def snapshot_profile(key: str) -> dict | None:
    snap = active_snapshot()
    d = ((snap or {}).get("profiles") or {}).get(key)
    return dict(d) if d else None


def snapshot_prompt_template(s: Session, prompt_key: str, domain: str | None,
                             object_type: str | None) -> PromptTemplate | None:
    """The prompt template pinned by the run's snapshot (assignment match first, else the key's template)."""
    snap = active_snapshot()
    prompts = (snap or {}).get("prompts") or {}
    if not prompts:
        return None
    tid = None
    for a in prompts.get("assignments") or []:
        if a.get("prompt_key") == prompt_key and a.get("domain") in (None, domain) \
                and a.get("object_type") in (None, object_type):
            tid = a.get("template_id")
            break
    if tid is None:
        tid = ((prompts.get("templates") or {}).get(prompt_key) or {}).get("template_id")
    if not tid:
        return None
    try:
        return s.get(PromptTemplate, uuid.UUID(str(tid)))
    except ValueError:
        return None
