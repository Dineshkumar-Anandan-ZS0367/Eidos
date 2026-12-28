"""Agent memory API (`/api/memory`): review, curate and preview the notes agents read. Contract:
docs/MEMORY_CONTRACTS.md (package C).

    GET  /entries?scope_kind&scope_key&status&q&limit&offset   -> {total, items:[entry + scope_label]}
    GET  /entries/{id}                                         -> entry (404)
    POST /entries {scope_kind, scope_key, topic, content}      -> admin note (active); 422 on bad input
    POST /entries/{id}/review {action, comment?, content?, topic?} -> entry; 409 bad transition; 404; 422
    GET  /preview?version_id&header_signature&user             -> {enabled, scopes:[{kind,key,label}], files, version}
    GET  /scopes                                               -> [{kind, key, label, counts:{status: n}}]

Memory is never evidence: it says where and how to look. The preview is exactly what an agent reads
(service.scopes_for + service.render + service.memory_version). A template scope may also be named by `workbook_id`
(resolved to the workbook's header signature). The actor is the `memory.user_header` request header, else
`memory.default_user`."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from eidos.api.common import uid
from eidos.db.models import AgentMemoryEntry, ChatSession, Document, Workbook, WorkbookProfile
from eidos.db.session import session_scope
from eidos.memory import service

router = APIRouter(prefix="/api/memory", tags=["memory"])


# ---------------------------------------------------------------------------------------------- helpers
def _actor(request: Request, cfg: dict) -> str:
    h = request.headers.get(str(cfg.get("user_header") or service.DEFAULTS["user_header"]))
    return (h or str(cfg.get("default_user") or service.DEFAULTS["default_user"]))[:128]


def _call(fn, *args, **kwargs):
    """Memory service errors -> HTTP: MemoryInputError 422, MemoryConflict 409, LookupError 404."""
    try:
        return fn(*args, **kwargs)
    except service.MemoryInputError as e:
        raise HTTPException(422, str(e)) from None
    except service.MemoryConflict as e:
        raise HTTPException(409, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


def _check(value: str | None, allowed: tuple[str, ...], what: str) -> str | None:
    if value and value not in allowed:
        raise HTTPException(422, f"unknown {what} {value!r}; use one of {', '.join(allowed)}")
    return value or None


def _as_uuid(v: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v))
    except (ValueError, TypeError):
        return None


def _workbook_signature(s: Session, workbook_id: str) -> str:
    """Header signature of a workbook: the approved profile's, else the newest profile row that has one."""
    wid = uuid.UUID(uid(workbook_id, "workbook id"))
    rows = s.execute(select(WorkbookProfile.kind, WorkbookProfile.header_signature)
                     .where(WorkbookProfile.workbook_id == wid, WorkbookProfile.header_signature.is_not(None))
                     .order_by(WorkbookProfile.created_at.desc())).all()
    if not rows:
        raise HTTPException(404, "this workbook has no header signature yet (profile it first)")
    return next((sig for kind, sig in rows if kind == "approved"), rows[0][1])


def labels(s: Session, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Human labels per scope: document title / filename (pack), workbook filename(s) (template), chat title
    (thread), the user key (user), "Global" (global)."""
    out: dict[tuple[str, str], str] = {}
    packs = {k: u for kind, k in pairs if kind == "pack" and (u := _as_uuid(k))}
    if packs:
        docs = {str(d.id): d for d in s.scalars(select(Document).where(Document.id.in_(list(packs.values()))))}
        for k, u in packs.items():
            d = docs.get(str(u))
            if d is not None:
                out[("pack", k)] = d.title or d.filename
    sigs = [k for kind, k in pairs if kind == "template"]
    if sigs:
        names: dict[str, list[str]] = {}
        for sig, fname in s.execute(select(WorkbookProfile.header_signature, Workbook.filename)
                                    .join(Workbook, Workbook.id == WorkbookProfile.workbook_id)
                                    .where(WorkbookProfile.header_signature.in_(sigs))
                                    .distinct().order_by(Workbook.filename)):
            names.setdefault(sig, []).append(fname)
        for sig, fs in names.items():
            out[("template", sig)] = ", ".join(fs)
    threads = {k: u for kind, k in pairs if kind == "thread" and (u := _as_uuid(k))}
    if threads:
        for c in s.scalars(select(ChatSession).where(ChatSession.id.in_(list(threads.values())))):
            out[("thread", str(c.id))] = c.title
    for kind, k in pairs:
        if (kind, k) in out:
            continue
        if kind == "global":
            out[(kind, k)] = "Global"
        elif kind == "user":
            out[(kind, k)] = f"User {k}"
        elif kind == "pack":
            out[(kind, k)] = f"Deleted document {k[:8]}"
        elif kind == "template":
            out[(kind, k)] = f"Workbook template {k[:12]}"
        else:
            out[(kind, k)] = f"Chat {k[:8]}"
    return out


def _with_labels(s: Session, items: list[dict]) -> list[dict]:
    lab = labels(s, {(e["scope_kind"], e["scope_key"]) for e in items})
    return [{**e, "scope_label": lab.get((e["scope_kind"], e["scope_key"]))} for e in items]


# ---------------------------------------------------------------------------------------------- entries
@router.get("/entries")
def list_entries(scope_kind: str | None = Query(None), scope_key: str | None = Query(None),
                 status: str | None = Query(None), q: str | None = Query(None),
                 limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)) -> dict:
    _check(scope_kind, service.SCOPE_KINDS, "scope kind")
    _check(status, service.STATUSES, "status")
    with session_scope() as s:
        out = service.list_entries(s, scope_kind=scope_kind or None, scope_key=scope_key or None,
                                   status=status or None, q=(q or "").strip() or None, limit=limit, offset=offset)
        return {"total": out["total"], "items": _with_labels(s, out["items"])}


@router.get("/entries/{eid}")
def get_entry(eid: str) -> dict:
    eid = uid(eid, "memory entry id")
    with session_scope() as s:
        e = service.get(s, eid)
        if e is None:
            raise HTTPException(404, f"memory entry {eid} not found")
        return _with_labels(s, [e])[0]


class EntryBody(BaseModel):
    scope_kind: str = Field(..., max_length=16)
    scope_key: str | None = Field(None, max_length=128)  # global: optional ("global")
    topic: str | None = Field(None, max_length=200)
    content: str
    workbook_id: str | None = None  # template scope named by workbook (resolved to its header signature)


@router.post("/entries", status_code=201)
def create_entry(body: EntryBody, request: Request) -> dict:
    """An admin note: active immediately; values are allowed (only agent / HITL notes are value-checked)."""
    if body.scope_kind not in service.LONG_TERM:
        raise HTTPException(422, f"notes can be added to {', '.join(service.LONG_TERM)} scopes only")
    with session_scope() as s:
        key = (body.scope_key or "").strip()
        if not key and body.scope_kind == "template" and body.workbook_id:
            key = _workbook_signature(s, body.workbook_id)
        if not key and body.scope_kind == "global":
            key = "global"
        cfg = service.settings(s)
        scope = _call(service.Scope, body.scope_kind, key)
        e = _call(service.create, s, scope, body.content, topic=body.topic or "general", actor=_actor(request, cfg),
                  cfg=cfg, request=request)
        return _with_labels(s, [e])[0]


class ReviewBody(BaseModel):
    action: Literal["approve", "reject", "disable", "enable", "edit"]
    comment: str | None = Field(None, max_length=2000)
    content: str | None = None
    topic: str | None = Field(None, max_length=200)


@router.post("/entries/{eid}/review")
def review_entry(eid: str, body: ReviewBody, request: Request) -> dict:
    eid = uid(eid, "memory entry id")
    with session_scope() as s:
        cfg = service.settings(s)
        e = _call(service.review, s, eid, body.action, actor=_actor(request, cfg), comment=body.comment or None,
                  content=body.content, topic=body.topic or None, cfg=cfg, request=request)
        return _with_labels(s, [e])[0]


# ---------------------------------------------------------------------------------------------- preview / scopes
@router.get("/preview")
def preview(version_id: Annotated[list[str] | None, Query()] = None, header_signature: str | None = Query(None),
            workbook_id: str | None = Query(None), user: str | None = Query(None)) -> dict:
    """Exactly what an agent reads for these documents / workbook / user: the rendered /memories files and the
    memory version that goes into cache keys. `enabled` says whether agents read memory at all right now."""
    vids = [uid(v, "version id") for v in (version_id or []) if v]
    with session_scope() as s:
        sig = (header_signature or "").strip() or (_workbook_signature(s, workbook_id) if workbook_id else None)
        cfg = service.settings(s, version_id=vids[0] if vids else None)
        scopes = service.scopes_for(s, version_ids=vids, header_signature=sig, user=(user or "").strip() or None,
                                    cfg=cfg)
        lab = labels(s, {(sc.kind, sc.key) for sc in scopes})
        return {"enabled": bool(cfg.get("enabled")),
                "scopes": [{"kind": sc.kind, "key": sc.key, "label": lab.get((sc.kind, sc.key))} for sc in scopes],
                "files": service.render(s, scopes, cfg), "version": service.memory_version(s, scopes)}


@router.get("/scopes")
def scopes() -> list[dict]:
    """Every long-term scope that has notes, with its label and the number of notes per status."""
    with session_scope() as s:
        rows = s.execute(select(AgentMemoryEntry.scope_kind, AgentMemoryEntry.scope_key, AgentMemoryEntry.status,
                                func.count()).where(AgentMemoryEntry.scope_kind.in_(service.LONG_TERM))
                         .group_by(AgentMemoryEntry.scope_kind, AgentMemoryEntry.scope_key,
                                   AgentMemoryEntry.status)).all()
        counts: dict[tuple[str, str], dict[str, int]] = {}
        for kind, key, status, n in rows:
            counts.setdefault((kind, key), {st: 0 for st in service.STATUSES})[status] = int(n)
        lab = labels(s, set(counts))
        order = {k: i for i, k in enumerate(service.SCOPE_KINDS)}
        return sorted(({"kind": k, "key": key, "label": lab.get((k, key)), "counts": c}
                       for (k, key), c in counts.items()),
                      key=lambda r: (order.get(r["kind"], 99), (r["label"] or "").lower(), r["key"]))
