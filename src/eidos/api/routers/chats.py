"""Chat sessions of the standalone app (tables chat_sessions / chat_messages / chat_attachments), answers through
eidos.api.chat.

POST /api/chats/{id}/messages stores the user message, then streams SSE:
    event: start         {user_message_id, assistant_message_id, pending_files}  (sent at once)
    event: step          {n, tool, summary}              (Evidence engine only: one per agent step, before the
                                                          deltas; older clients ignore it)
    event: delta         {text}                          (the stored answer in ~40-character pieces)
    event: sources       {sources: [...]}                (Source objects, see eidos.api.chat.build_source)
    event: verification  {verdict, notes, model, ...}    (only when cross-model confirmation for chat is on;
                                                          also stored as meta.verification)
    event: done          {message, title}                (title only when auto-generated now)
    event: error         {detail}                        (on failure, before done; the assistant message
                                                          is still stored, with meta.error)
The assistant message is stored before any delta is sent, so a client that disconnects still finds it.
?stream=false returns {user_message, assistant_message, title} instead.

Answer scope: 1. an explicit scope_version_id (the message's, else the chat's); 2. otherwise the union of the chat's
attachments and its project's files that are processed (ready / needs_review); files still processing are listed
in pending_files and the answer says so; 3. otherwise all documents. A project's instructions go to the answer
prompt.

Answer engine (chat_sessions.engine): toc (eidos.query.ask, default from profile query.default_engine) or evidence
(eidos.rag.agent; any failure falls back to toc, meta.engine_fallback). Set on create / PATCH (audited
chat.engine_change), overridable per message / regenerate; stored in the assistant message's meta.engine.
Evidence pipeline (v1 default | v2, eidos.rag.pipeline_v2): profile rag.pipeline, overridable per message /
regenerate with body.pipeline (evaluation); stored in meta.evidence.pipeline.
POST /api/chats/{id}/evidence-index starts the `evidence` run (visual index, domains, KB) on the chat's processed
documents (409 when every document already has an open run).

Agent memory (profile memory.enabled, off by default): Evidence-engine answers get the chat id (conversation
memory: running summary + carried citations, eidos.rag.agent) and the user named by the memory.user_header request
header (else memory.default_user). Deleting a chat (single or bulk) purges its conversation memory.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from eidos import usage
from eidos.api import chat
from eidos.api.common import uid
from eidos.api.routers import projects as ws
from eidos.audit import record as audit
from eidos.db.models import (
    ChatAttachment,
    ChatMessage,
    ChatSession,
    Document,
    DocumentVersion,
    Project,
    ProjectDocument,
)
from eidos.db.session import session_scope
from eidos.ui_data.read import _rows

router = APIRouter(prefix="/api/chats", tags=["chats"])
log = logging.getLogger(__name__)
DEFAULT_TITLE = "New chat"
DELTA_CHARS = 40
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
KEEPALIVE_S = 15
Engine = Literal["toc", "evidence"]
Pipeline = Literal["v1", "v2"]  # Evidence engine answer pipeline (eidos.rag.pipeline_v2)


# ---------------------------------------------------------------------------------------------- serialisation
def _now() -> datetime:
    return datetime.now(UTC)


def _scope_name(s, vid) -> str | None:
    if not vid:
        return None
    row = s.execute(select(Document.title, Document.filename).join(DocumentVersion,
                                                                   DocumentVersion.document_id == Document.id)
                    .where(DocumentVersion.id == vid)).first()
    return (row.title or row.filename) if row else None


def attachment_out(a: ChatAttachment) -> dict:
    f = ws.file_info(str(a.document_version_id)) or {}
    return {"id": str(a.id), "version_id": str(a.document_version_id), "filename": a.filename,
            "pages": f.get("pages", 0), "status": f.get("status"), "frozen_at": f.get("frozen_at"),
            "run": f.get("run"), "message_id": str(a.message_id) if a.message_id else None,
            "created_at": a.created_at}


def _attachments(s, session_id) -> list[ChatAttachment]:
    return list(s.scalars(select(ChatAttachment).where(ChatAttachment.session_id == session_id)
                          .order_by(ChatAttachment.created_at, ChatAttachment.id)))


def session_out(s, cs: ChatSession, preview: str | None = None) -> dict:
    project = s.get(Project, cs.project_id) if cs.project_id else None
    return {"id": str(cs.id), "title": cs.title, "scope_version_id": str(cs.scope_version_id) if cs.scope_version_id
            else None, "scope_name": _scope_name(s, cs.scope_version_id), "pinned": cs.pinned,
            "archived": cs.archived, "locked": bool(cs.locked), "created_at": cs.created_at,
            "updated_at": cs.updated_at,
            "last_message_preview": preview, "project_id": str(cs.project_id) if cs.project_id else None,
            "project_name": project.name if project else None, "engine": cs.engine or "toc",
            "attachments": [attachment_out(a) for a in _attachments(s, cs.id)]}


def message_out(m: ChatMessage, attachments: list[dict] | None = None) -> dict:
    out = {"id": str(m.id), "role": m.role, "content": m.content, "sources": m.sources or [], "meta": m.meta or {},
           "created_at": m.created_at}
    if m.role == "user":
        out["attachments"] = attachments or []
    return out


def _get(s, chat_id: str) -> ChatSession:
    cs = s.get(ChatSession, uuid.UUID(uid(chat_id, "chat id")))
    if cs is None:
        raise HTTPException(404, "chat not found")
    return cs


def _check_version(s, vid: str | None) -> uuid.UUID | None:
    if not vid:
        return None
    v = uuid.UUID(uid(vid, "scope_version_id"))
    if s.get(DocumentVersion, v) is None:
        raise HTTPException(404, "scope document not found")
    return v


def _existing_version(s, vid: str | None) -> uuid.UUID | None:
    """The version id when it still exists (stored message metadata may point to a deleted version)."""
    try:
        v = uuid.UUID(str(vid)) if vid else None
    except ValueError:
        return None
    return v if v is not None and s.get(DocumentVersion, v) is not None else None


# ---------------------------------------------------------------------------------------------- CRUD
@router.get("")
def list_chats(q: str | None = Query(None, max_length=200), archived: bool = False,
               project_id: str | None = Query(None, description="a project id, or 'none' for chats outside "
                                                                "projects; omitted = all chats"),
               limit: int = Query(200, ge=1, le=1000)) -> list[dict]:
    pfilter, pid = "", None
    if project_id == "none":
        pfilter = " AND s.project_id IS NULL"
    elif project_id:
        pid = uid(project_id, "project id")
        pfilter = " AND s.project_id = :project_id"
    rows = _rows(f"""
        SELECT s.id, left(lm.content, 160) AS preview FROM chat_sessions s
        LEFT JOIN LATERAL (SELECT content FROM chat_messages m WHERE m.session_id = s.id
                           ORDER BY m.created_at DESC LIMIT 1) lm ON true
        WHERE s.archived = :arch{pfilter}
          AND (CAST(:pat AS text) IS NULL OR s.title ILIKE :pat OR EXISTS (
                SELECT 1 FROM chat_messages m WHERE m.session_id = s.id AND m.content ILIKE :pat))
        ORDER BY s.updated_at DESC LIMIT :lim""",
                 arch=archived, pat=f"%{q.strip()}%" if q and q.strip() else None, lim=limit,
                 **({"project_id": pid} if pid else {}))
    with session_scope() as s:
        out = []
        for r in rows:
            cs = s.get(ChatSession, uuid.UUID(r["id"]))
            if cs is not None:
                out.append(session_out(s, cs, r["preview"]))
        return out


class CreateBody(BaseModel):
    title: str | None = Field(None, max_length=300)
    scope_version_id: str | None = None
    project_id: str | None = None
    engine: Engine | None = None  # None = profile query.default_engine, else toc


@router.post("", status_code=201)
def create_chat(body: CreateBody | None = None) -> dict:
    body = body or CreateBody()
    with session_scope() as s:
        pid = ws.check_project(s, body.project_id)
        cs = ChatSession(title=(body.title or "").strip() or DEFAULT_TITLE, project_id=pid,
                         scope_version_id=_check_version(s, body.scope_version_id), created_at=_now(),
                         updated_at=_now(), engine=body.engine or chat.default_engine())
        s.add(cs)
        ws.touch_project(s, pid)
        s.flush()
        return session_out(s, cs)


def _ready_acks(s, cs: ChatSession) -> None:
    """Post one "file is ready" (or "stopped") assistant note per attachment whose latest run reached a final
    state, once (keyed by version:run in meta.ack_ready_for). Called when the chat is read."""
    from eidos.api import persona
    from eidos.db.models import PipelineRun

    atts = [a for a in _attachments(s, cs.id) if a.message_id is not None]
    if not atts:
        return
    done = {(m.meta or {}).get("ack_ready_for") for m in s.scalars(select(ChatMessage).where(
        ChatMessage.session_id == cs.id, ChatMessage.role == "assistant"))}
    for a in atts:
        run = s.scalar(select(PipelineRun).where(PipelineRun.document_version_id == a.document_version_id)
                       .order_by(PipelineRun.created_at.desc()).limit(1))
        if run is None or run.state not in ("completed", "failed", "killed"):
            continue
        key = f"{a.document_version_id}:{run.id}"
        if key in done:
            continue
        stats = _version_stats(str(a.document_version_id)) if run.state == "completed" else None
        s.add(ChatMessage(session_id=cs.id, role="assistant", content=persona.ready_ack(a.filename, run.state, stats),
                          sources=[], meta={"answer_mode": "ready_ack", "ack_ready_for": key, "uncertain": [],
                                            "version_id": str(a.document_version_id), "run_state": run.state},
                          created_at=_now()))
        done.add(key)
    s.flush()


def _version_stats(vid: str) -> dict:
    row = _rows("""
        SELECT (SELECT count(*) FROM pages WHERE document_version_id = :v) AS pages,
               (SELECT count(*) FROM toc_nodes WHERE document_version_id = :v AND node_type <> 'pack') AS sections,
               (SELECT count(*) FROM extracted_tables x JOIN pages p ON p.id = x.page_id
                 WHERE p.document_version_id = :v) AS tables,
               (SELECT count(*) FROM regions WHERE document_version_id = :v AND region_type = 'view') AS views,
               (SELECT count(*) FROM entities WHERE document_version_id = :v) AS entities""", v=vid)
    return {k: int(v or 0) for k, v in (row[0] if row else {}).items()}


@router.get("/{chat_id}")
def get_chat_route(chat_id: str) -> dict:
    with session_scope() as s:
        _ready_acks(s, _get(s, chat_id))
    return get_chat(chat_id)


def get_chat(chat_id: str) -> dict:
    with session_scope() as s:
        cs = _get(s, chat_id)
        msgs = list(s.scalars(select(ChatMessage).where(ChatMessage.session_id == cs.id)
                              .order_by(ChatMessage.created_at, ChatMessage.id)))
        out = session_out(s, cs, msgs[-1].content[:160] if msgs else None)
        out["workbooks"] = _workbooks_out(s, cs)
        by_msg: dict[str, list[dict]] = {}
        for a in out["attachments"]:
            if a["message_id"]:
                by_msg.setdefault(a["message_id"], []).append(a)
        return {**out, "messages": [message_out(m, by_msg.get(str(m.id))) for m in msgs]}


class PatchBody(BaseModel):
    title: str | None = Field(None, max_length=300)
    pinned: bool | None = None
    archived: bool | None = None
    locked: bool | None = None
    scope_version_id: str | None = None
    project_id: str | None = None
    engine: Engine | None = None


@router.patch("/{chat_id}")
def patch_chat(chat_id: str, body: PatchBody, request: Request) -> dict:
    with session_scope() as s:
        cs = _get(s, chat_id)
        sent = body.model_fields_set
        if "locked" in sent and body.locked is not None and body.locked != bool(cs.locked):
            cs.locked = body.locked
            audit(s, "chat.lock" if body.locked else "chat.unlock", "chat", cs.id,
                  f"{'Locked' if body.locked else 'Unlocked'} chat “{cs.title}”", request=request)
        guarded = [k for k in ("title", "archived", "project_id") if k in sent]
        if cs.locked and guarded:
            raise HTTPException(423, f"chat “{cs.title}” is locked; unlock it to change {', '.join(guarded)}")
        if "title" in sent and body.title is not None:
            old = cs.title
            cs.title = body.title.strip() or DEFAULT_TITLE
            if cs.title != old:
                audit(s, "chat.rename", "chat", cs.id, f"Renamed chat “{old}” → “{cs.title}”",
                      {"from": old, "to": cs.title}, request=request)
        if "pinned" in sent and body.pinned is not None and body.pinned != cs.pinned:
            cs.pinned = body.pinned
            audit(s, "chat.pin" if body.pinned else "chat.unpin", "chat", cs.id,
                  f"{'Pinned' if body.pinned else 'Unpinned'} chat “{cs.title}”", request=request)
        if "archived" in sent and body.archived is not None and body.archived != cs.archived:
            cs.archived = body.archived
            audit(s, "chat.archive" if body.archived else "chat.unarchive", "chat", cs.id,
                  f"{'Archived' if body.archived else 'Restored'} chat “{cs.title}”", request=request)
        if "engine" in sent and body.engine and body.engine != (cs.engine or "toc"):
            old_engine = cs.engine or "toc"
            cs.engine = body.engine
            audit(s, "chat.engine_change", "chat", cs.id,
                  f"Chat “{cs.title}” answer engine {old_engine} → {body.engine}",
                  {"from": old_engine, "to": body.engine}, request=request)
        if "scope_version_id" in sent:  # explicit null = all documents
            cs.scope_version_id = _check_version(s, body.scope_version_id)
        if "project_id" in sent:  # move to a project; explicit null = out of any project
            old_pid = cs.project_id
            cs.project_id = ws.check_project(s, body.project_id)
            ws.touch_project(s, cs.project_id)
            if old_pid != cs.project_id:
                names = {p.id: p.name for p in s.scalars(select(Project).where(
                    Project.id.in_([x for x in (old_pid, cs.project_id) if x])))}
                audit(s, "chat.move", "chat", cs.id,
                      f"Moved chat “{cs.title}” from {names.get(old_pid, 'no project')} to "
                      f"{names.get(cs.project_id, 'no project')}",
                      {"from_project_id": old_pid, "to_project_id": cs.project_id}, request=request)
        cs.updated_at = _now()
        s.flush()
        return session_out(s, cs)


def _delete_with_audit(s, cs: ChatSession, request, action: str = "chat.delete") -> dict:
    """Delete one chat (messages and attachments cascade) and keep an audit record of what was removed."""
    msgs = s.scalars(select(ChatMessage).where(ChatMessage.session_id == cs.id)
                     .order_by(ChatMessage.created_at)).all()
    first_q = next((m.content for m in msgs if m.role == "user"), "")
    atts = [a.filename for a in _attachments(s, cs.id)]
    proj = s.get(Project, cs.project_id) if cs.project_id else None
    info = {"title": cs.title, "messages": len(msgs), "first_question": first_q[:300], "attachments": atts,
            "project_id": cs.project_id, "project": proj.name if proj else None,
            "created_at": cs.created_at, "updated_at": cs.updated_at}
    if action == "chat.delete":
        audit(s, action, "chat", cs.id, f"Deleted chat “{cs.title}” ({len(msgs)} messages"
              f"{f', {len(atts)} attachment(s)' if atts else ''})", info, request=request)
    _purge_memory(s, cs.id)
    s.delete(cs)
    return info


def _purge_memory(s, chat_id) -> None:
    """The chat's conversation memory (eidos.memory thread scope) goes with the chat; a failure never blocks the
    delete."""
    from eidos.memory import service as memory

    try:
        with s.begin_nested():
            memory.purge_thread(s, chat_id)
    except Exception:  # e.g. the memory table is missing on an old database
        log.warning("conversation memory of chat %s not purged", chat_id, exc_info=True)


def _memory_context(s, cs: ChatSession, request: Request | None, scope: dict) -> dict | None:
    """{thread_id, user} for the Evidence engine when the profile memory.enabled is true (the profile of the
    scope's single document, like the agent), else None (memory off: nothing is passed and nothing changes)."""
    if scope.get("engine") != "evidence":
        return None
    from eidos.memory import service as memory

    cfg = memory.settings(s, scope.get("version_id"))
    if not cfg.get("enabled"):
        return None
    user = request.headers.get(str(cfg.get("user_header") or "")) if request is not None else None
    return {"thread_id": str(cs.id), "user": (user or "").strip() or cfg.get("default_user")}


@router.delete("/{chat_id}", status_code=204)
def delete_chat(chat_id: str, request: Request) -> Response:
    with session_scope() as s:
        cs = _get(s, chat_id)
        if cs.locked:
            raise HTTPException(423, f"chat “{cs.title}” is locked; unlock it before deleting")
        _delete_with_audit(s, cs, request)
    return Response(status_code=204)


@router.delete("", status_code=200)
def delete_chats(request: Request, confirm: bool = Query(False), project_id: str | None = Query(None),
                 include_projects: bool = Query(False)) -> dict:
    """Bulk delete ("Delete all chats" in Settings). Needs ?confirm=true. Default: chats not in a project;
    ?project_id=<id> = that project's chats; ?include_projects=true = every chat. One audit record lists them."""
    if not confirm:
        raise HTTPException(400, "add ?confirm=true to delete chats in bulk")
    with session_scope() as s:
        q = select(ChatSession)
        if project_id:
            q = q.where(ChatSession.project_id == ws.check_project(s, project_id))
        elif not include_projects:
            q = q.where(ChatSession.project_id.is_(None))
        q = q.where(ChatSession.locked.is_(False))  # locked chats are protected from bulk delete
        rows = s.scalars(q).all()
        removed = [_delete_with_audit(s, cs, request, action="chat.delete_bulk_item") for cs in rows]
        scope = "project" if project_id else ("all" if include_projects else "unfiled")
        audit(s, "chat.delete_all", "chat", None,
              f"Deleted {len(removed)} chat(s) ({'all chats' if scope == 'all' else scope + ' chats'})",
              {"scope": scope, "project_id": project_id, "count": len(removed),
               "chats": [{"title": r["title"], "messages": r["messages"]} for r in removed[:200]]},
              request=request)
    return {"deleted": len(removed)}


# ---------------------------------------------------------------------------------------------- attachments
def _attach(s, cs: ChatSession, vid: uuid.UUID, filename: str) -> ChatAttachment:
    a = s.scalar(select(ChatAttachment).where(ChatAttachment.session_id == cs.id,
                                              ChatAttachment.document_version_id == vid))
    if a is None:
        a = ChatAttachment(session_id=cs.id, document_version_id=vid, filename=filename, created_at=_now())
        s.add(a)
        s.flush()
    if cs.project_id:
        ws.link_version(s, cs.project_id, vid, "chat")
        ws.touch_project(s, cs.project_id)
    cs.updated_at = _now()
    return a


@router.post("/{chat_id}/attachments")
def upload_attachments(chat_id: str, files: Annotated[list[UploadFile], File()],
                       combine_images: Annotated[bool, Form()] = False,
                       process: Annotated[str, Form()] = "full") -> dict:
    """Upload files inside the chat ("+"): registered like POST /api/documents, attached to the chat (and to the
    next user message), linked to the chat's project, and processed in the background."""
    with session_scope() as s:
        cs = _get(s, chat_id)
        pid = str(cs.project_id) if cs.project_id else None
    docs, runs = ws.register_uploads(files, combine_images, None, process, pid)
    with session_scope() as s:
        cs = _get(s, chat_id)
        atts = [_attach(s, cs, uuid.UUID(d["version_id"]), d["filename"]) for d in docs]
        s.flush()
        return {"attachments": [attachment_out(a) for a in atts], "runs": runs}


class LinkBody(BaseModel):
    version_ids: list[str] = Field(..., min_length=1, max_length=100)


@router.post("/{chat_id}/attachments/link")
def link_attachments(chat_id: str, body: LinkBody) -> dict:
    """Attach documents that are already in the library ("Add from library"). No run is started."""
    with session_scope() as s:
        cs = _get(s, chat_id)
        atts = []
        for v in body.version_ids:
            vid = ws.check_version(s, v)
            fname = (ws.file_info(str(vid)) or {}).get("filename") or str(vid)
            atts.append(_attach(s, cs, vid, fname))
        s.flush()
        return {"attachments": [attachment_out(a) for a in atts], "runs": []}


@router.delete("/{chat_id}/attachments/{attachment_id}", status_code=204)
def delete_attachment(chat_id: str, attachment_id: str, request: Request) -> Response:
    """Removes the attachment from the chat (the document and any project link stay)."""
    with session_scope() as s:
        cs = _get(s, chat_id)
        a = s.get(ChatAttachment, uuid.UUID(uid(attachment_id, "attachment id")))
        if a is None or a.session_id != cs.id:
            raise HTTPException(404, "attachment not found")
        audit(s, "chat.attachment_remove", "chat", cs.id, f"Removed “{a.filename}” from chat “{cs.title}”",
              {"attachment_id": a.id, "version_id": a.document_version_id, "filename": a.filename},
              request=request)
        s.delete(a)
        cs.updated_at = _now()
    return Response(status_code=204)


# ---------------------------------------------------------------------------------------------- workbooks
def _workbooks_out(s, cs: ChatSession) -> list[dict]:
    from eidos.copilot import chat_context

    out = []
    for w in chat_context.linked_workbooks(s, cs.id):
        ctx = chat_context.workbook_context(w)
        if ctx:
            out.append({k: ctx[k] for k in ("workbook_id", "filename", "status", "rows", "answers", "evidence",
                                            "evidence_documents", "missing", "stale")})
    return out


def _link_workbook(s, cs: ChatSession, res: dict, request: Request | None) -> ChatMessage:
    """Link a recognised Copilot workbook to the chat: one assistant message (meta.answer_mode workbook_link). The
    workbook, its rows / answers / evidence and its evidence documents are used as stored: nothing is processed."""
    from eidos.copilot import chat_context

    wid = res["workbook"]["workbook_id"]
    if wid in chat_context.linked_workbooks(s, cs.id):
        m = s.scalar(select(ChatMessage).where(
            ChatMessage.session_id == cs.id, ChatMessage.role == "assistant",
            ChatMessage.meta["answer_mode"].astext == "workbook_link",
            ChatMessage.meta["workbook"]["workbook_id"].astext == wid).order_by(ChatMessage.created_at.desc()))
        if m is not None:
            return m
    content, meta = chat_context.link_message(res)
    m = ChatMessage(session_id=cs.id, role="assistant", content=content, sources=[], meta=meta, created_at=_now())
    s.add(m)
    audit(s, "chat.workbook_link", "chat", cs.id, f"Linked Copilot workbook “{res['workbook']['filename']}” to chat "
          f"“{cs.title}”", {"workbook_id": wid, "sha256": res.get("sha256")}, request=request)
    cs.updated_at = _now()
    s.flush()
    return m


@router.post("/{chat_id}/workbooks")
def upload_workbooks(chat_id: str, files: Annotated[list[UploadFile], File()], request: Request) -> dict:
    """Spreadsheets dropped in the chat: matched by content (sha256) to workbooks the BOQ Copilot already processed
    and linked with their stored context. Unmatched files are reported, never processed automatically."""
    from eidos.copilot import chat_context

    max_bytes = 200 * 1024 * 1024
    linked, unmatched, msgs = [], [], []
    with session_scope() as s:
        cs = _get(s, chat_id)
        for f in files:
            data = f.file.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise HTTPException(413, f"{f.filename}: larger than 200 MB")
            res = chat_context.resolve_upload(f.filename or "workbook.xlsx", data)
            if not res["matched"]:
                unmatched.append({k: res[k] for k in ("filename", "sha256", "reason")})
                if chat_context.is_spreadsheet(f.filename):
                    m = ChatMessage(session_id=cs.id, role="assistant", content=chat_context.unmatched_message(res),
                                    sources=[], meta={"answer_mode": "workbook_unmatched", "uncertain": [],
                                                      "sha256": res["sha256"]}, created_at=_now())
                    s.add(m)
                    s.flush()
                    msgs.append(message_out(m))
                continue
            m = _link_workbook(s, cs, res, request)
            linked.append({**res["workbook"], "also": res["also"]})
            msgs.append(message_out(m))
        s.flush()
        return jsonable_encoder({"workbooks": linked, "unmatched": unmatched, "messages": msgs})


class WorkbookLinkBody(BaseModel):
    workbook_id: str


@router.post("/{chat_id}/workbooks/link")
def link_workbook(chat_id: str, body: WorkbookLinkBody, request: Request) -> dict:
    """Link a Copilot workbook chosen by id (no upload)."""
    from eidos.copilot import chat_context

    ctx = chat_context.workbook_context(uid(body.workbook_id, "workbook id"))
    if ctx is None:
        raise HTTPException(404, "workbook not found")
    with session_scope() as s:
        cs = _get(s, chat_id)
        m = _link_workbook(s, cs, {"workbook": ctx, "also": [], "sha256": ctx["sha256"]}, request)
        return jsonable_encoder({"workbooks": [ctx], "unmatched": [], "messages": [message_out(m)]})


@router.get("/{chat_id}/workbooks")
def list_workbooks(chat_id: str) -> list[dict]:
    with session_scope() as s:
        return jsonable_encoder(_workbooks_out(s, _get(s, chat_id)))


@router.delete("/{chat_id}/workbooks/{workbook_id}", status_code=204)
def unlink_workbook(chat_id: str, workbook_id: str, request: Request) -> Response:
    """The workbook stops being chat context (its link message stays in the transcript, marked unlinked)."""
    wid = uid(workbook_id, "workbook id")
    with session_scope() as s:
        cs = _get(s, chat_id)
        found = False
        for m in s.scalars(select(ChatMessage).where(ChatMessage.session_id == cs.id, ChatMessage.role == "assistant",
                                                     ChatMessage.meta["answer_mode"].astext == "workbook_link")):
            if ((m.meta or {}).get("workbook") or {}).get("workbook_id") == wid and not (m.meta or {}).get("unlinked"):
                m.meta = {**(m.meta or {}), "unlinked": True}
                found = True
        if not found:
            raise HTTPException(404, "workbook is not linked to this chat")
        audit(s, "chat.workbook_unlink", "chat", cs.id, f"Unlinked a Copilot workbook from chat “{cs.title}”",
              {"workbook_id": wid}, request=request)
        cs.updated_at = _now()
    return Response(status_code=204)


# ---------------------------------------------------------------------------------------------- scope
def compute_scope(s, cs: ChatSession, explicit: uuid.UUID | None) -> dict:
    """{mode: explicit|files|pending|all, version_id, version_ids, pending_files, instructions, workbook_ids}.
    Linked Copilot workbooks (eidos.copilot.chat_context) add their evidence documents to the files in scope."""
    from eidos.copilot import chat_context

    project = s.get(Project, cs.project_id) if cs.project_id else None
    instructions = (project.instructions or "").strip() or None if project else None
    wb_ids = chat_context.linked_workbooks(s, cs.id)
    base = {"version_id": None, "version_ids": None, "pending_files": [], "instructions": instructions,
            "workbook_ids": wb_ids}
    if explicit:
        return {**base, "mode": "explicit", "version_id": str(explicit)}
    vids = [a.document_version_id for a in _attachments(s, cs.id)]
    if cs.project_id:
        vids += list(s.scalars(select(ProjectDocument.document_version_id).where(
            ProjectDocument.project_id == cs.project_id).order_by(ProjectDocument.added_at)))
    if wb_ids:
        from eidos.db.models import Workbook

        for w in wb_ids:
            wb = s.get(Workbook, uuid.UUID(w))
            for v in (wb.evidence_version_ids or []) if wb is not None else []:
                try:
                    vids.append(uuid.UUID(str(v)))
                except ValueError:
                    continue
    vids = list(dict.fromkeys(vids))
    if not vids:
        return {**base, "mode": "all"}
    status = dict(s.execute(select(DocumentVersion.id, DocumentVersion.status)
                            .where(DocumentVersion.id.in_(vids))).all())
    ready = [str(v) for v in vids if ws.is_processed(status.get(v))]
    pending = []
    for v in vids:
        if v in status and not ws.is_processed(status[v]) and status[v] != "failed":
            f = ws.file_info(str(v)) or {}
            pending.append({"version_id": str(v), "filename": f.get("filename"), "status": status[v],
                            "run": f.get("run")})
    if ready:
        return {**base, "mode": "files", "version_id": ready[0] if len(ready) == 1 else None,
                "version_ids": ready if len(ready) > 1 else None, "pending_files": pending}
    if pending:
        return {**base, "mode": "pending", "pending_files": pending}
    return {**base, "mode": "all"}  # only failed files in scope: all documents


def _scope_meta(scope: dict) -> dict:
    return {"scope_version_id": scope["version_id"] if scope["mode"] == "explicit" else None,
            "scope_mode": scope["mode"], "scope_version_ids": scope["version_ids"] or
            ([scope["version_id"]] if scope["version_id"] else None), "pending_files": scope["pending_files"],
            **({"scope_workbook_ids": scope["workbook_ids"]} if scope.get("workbook_ids") else {})}


# ---------------------------------------------------------------------------------------------- answering
class MessageBody(BaseModel):
    # empty content = "just the files": allowed when files were attached since the last message (upload ack)
    content: str = Field("", max_length=20000)
    scope_version_id: str | None = None
    use_llm: bool | None = None
    engine: Engine | None = None  # this message only; None = the chat's engine
    pipeline: Pipeline | None = None  # Evidence engine pipeline for this message (evaluation); None = rag.pipeline


class RegenerateBody(BaseModel):
    scope_version_id: str | None = None
    use_llm: bool | None = None
    engine: Engine | None = None
    pipeline: Pipeline | None = None


def _user_questions_before(s, session_id, before: datetime) -> list[str]:
    return [m.content for m in s.scalars(select(ChatMessage).where(
        ChatMessage.session_id == session_id, ChatMessage.role == "user", ChatMessage.created_at < before)
        .order_by(ChatMessage.created_at))]


def _answer(question: str, previous: list[str], scope: dict, use_llm: bool | None, on_step=None) -> dict:
    if scope.get("ack_files") is not None:  # files sent without a question: the assistant acknowledges them
        from eidos.api import persona

        return {"ok": True, "content": persona.upload_ack(scope["ack_files"]), "sources": [],
                "meta": {"intent": "upload", "latency_ms": 0, "uncertain": [], "answer_mode": "upload_ack",
                         "question_used": ""}}
    pending = scope["pending_files"]
    if scope["mode"] == "pending":
        return {"ok": True, "content": chat.pending_notice(pending, False), "sources": [],
                "meta": {"intent": None, "latency_ms": 0, "uncertain": [], "answer_mode": "pending",
                         "question_used": chat.question_for(previous, question)}}
    mem = {"memory": scope["memory"]} if scope.get("memory") else {}
    if scope.get("pipeline"):
        mem["pipeline"] = scope["pipeline"]
    if scope.get("workbook_ids"):  # rows of the chat's linked Copilot workbooks (their stored evidence)
        mem["workbook_ids"] = scope["workbook_ids"]
    out = chat.answer(question, previous, scope["version_id"], use_llm, version_ids=scope["version_ids"],
                      instructions=scope["instructions"], engine=scope.get("engine") or "toc", on_step=on_step,
                      **mem)
    if pending and out["ok"]:
        out["content"] = chat.pending_notice(pending, True) + "\n\n" + out["content"]
    return out


def _job(chat_id: str, user_mid: uuid.UUID, assistant_mid: uuid.UUID, replace: bool, scope: dict,
         use_llm: bool | None, on_step=None) -> dict:
    """Computes the answer and stores the assistant message (new, or replacing `assistant_mid`).
    Returns {message, title, ok, detail, question}. title is set when the chat title was auto-generated now."""
    with session_scope() as s:
        um = s.get(ChatMessage, user_mid)
        previous = _user_questions_before(s, um.session_id, um.created_at)
        question = um.content
    with usage.context(source="chat", chat_id=chat_id, message_id=str(assistant_mid),
                       version_id=scope.get("version_id")):  # attribution of model calls / retrieval / steps
        out = _answer(question, previous, scope, use_llm, on_step)
    meta = {"engine": scope.get("engine") or "toc", **out["meta"], **_scope_meta(scope)}
    with session_scope() as s:
        cs = s.get(ChatSession, um.session_id)
        if replace:
            am = s.get(ChatMessage, assistant_mid)
            am.content, am.sources, am.meta = out["content"], out["sources"], meta
        else:
            am = ChatMessage(id=assistant_mid, session_id=cs.id, role="assistant", content=out["content"],
                             sources=out["sources"], meta=meta, created_at=_now())
            s.add(am)
        title = None
        if not previous and (cs.title or DEFAULT_TITLE) == DEFAULT_TITLE:
            seed = question or ", ".join((f.get("filename") or "").rsplit(".", 1)[0]
                                         for f in (scope.get("ack_files") or []))
            if seed.strip():
                cs.title = title = chat.auto_title(seed)
        cs.updated_at = _now()
        s.flush()
        return {"message": message_out(am), "title": title, "ok": out["ok"], "detail": meta.get("error"),
                "question": question}


def _verify(res: dict) -> dict | None:
    """Cross-model confirmation of the stored answer (when enabled): stores meta.verification and returns it."""
    if not chat.verification_enabled():
        return None
    msg = res["message"]
    if not res["ok"] or msg["meta"].get("answer_mode") in ("pending", "structured", "extractive"):
        why = "no generated answer to verify" if res["ok"] else "the answer failed"
        ver = {"verdict": "skipped", "notes": why, "model": None, "latency_ms": None}
    else:
        with usage.context(source="chat", chat_id=msg.get("session_id"), message_id=msg["id"]):
            ver = chat.verify_answer(res["question"], msg["content"], msg["sources"])
    with session_scope() as s:
        am = s.get(ChatMessage, uuid.UUID(msg["id"]))
        am.meta = {**(am.meta or {}), "verification": ver}
        s.flush()
        res["message"] = message_out(am)
    return ver


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"


def _threaded_job(chat_id: str, user_mid, assistant_mid, replace: bool, scope: dict, use_llm,
                  out: dict) -> Iterator[str]:
    """Runs _job in a thread and yields `step` events (and keep-alive comments) while it works; the result (or
    the exception) lands in out["res"] / out["err"]."""
    q: queue.Queue = queue.Queue()

    def work():
        try:
            out["res"] = _job(chat_id, user_mid, assistant_mid, replace, scope, use_llm,
                              on_step=lambda st: q.put(("step", st)))
        except Exception as e:  # noqa: BLE001 - reported by the stream
            out["err"] = e
        finally:
            q.put(("end", None))

    threading.Thread(target=work, name=f"chat-answer-{str(assistant_mid)[:8]}", daemon=True).start()
    while True:
        try:
            kind, data = q.get(timeout=KEEPALIVE_S)
        except queue.Empty:
            yield ": keep-alive\n\n"
            continue
        if kind == "end":
            return
        yield _sse("step", data)


def _stream(chat_id: str, user_mid, assistant_mid, replace: bool, scope: dict, use_llm) -> Iterator[str]:
    yield _sse("start", {"user_message_id": str(user_mid), "assistant_message_id": str(assistant_mid),
                         "pending_files": scope["pending_files"]})
    try:
        if scope.get("engine") == "evidence":  # agent steps stream while the answer is computed
            box: dict = {}
            yield from _threaded_job(chat_id, user_mid, assistant_mid, replace, scope, use_llm, box)
            if "err" in box:
                raise box["err"]
            res = box["res"]
        else:
            res = _job(chat_id, user_mid, assistant_mid, replace, scope, use_llm)
    except Exception as e:  # noqa: BLE001 - e.g. the DB went away: report it in the stream
        yield _sse("error", {"detail": f"{type(e).__name__}: {str(e)[:200]}"})
        return
    if not res["ok"]:
        yield _sse("error", {"detail": res["detail"]})
    text = res["message"]["content"]
    for i in range(0, len(text), DELTA_CHARS):
        yield _sse("delta", {"text": text[i:i + DELTA_CHARS]})
    yield _sse("sources", {"sources": res["message"]["sources"]})
    try:
        ver = _verify(res)
    except Exception as e:  # noqa: BLE001 - verification never breaks the answer
        ver = {"verdict": "skipped", "notes": f"{type(e).__name__}: {str(e)[:160]}", "model": None,
               "latency_ms": None}
    if ver is not None:
        yield _sse("verification", ver)
    yield _sse("done", {"message": res["message"], "title": res["title"]})


def _respond(chat_id: str, user_mid, assistant_mid, replace: bool, scope: dict, use_llm, stream: bool):
    if stream:
        return StreamingResponse(_stream(chat_id, user_mid, assistant_mid, replace, scope, use_llm),
                                 media_type="text/event-stream", headers=SSE_HEADERS)
    res = _job(chat_id, user_mid, assistant_mid, replace, scope, use_llm)
    _verify(res)
    with session_scope() as s:
        um = message_out(s.get(ChatMessage, user_mid))
    return {"user_message": um, "assistant_message": res["message"], "title": res["title"]}


@router.post("/{chat_id}/messages")
def post_message(chat_id: str, body: MessageBody, request: Request, stream: bool = True):
    """Scope: the message's scope_version_id, else the chat's, else its attachments + project files, else all."""
    with session_scope() as s:
        cs = _get(s, chat_id)
        explicit = _check_version(s, body.scope_version_id) or cs.scope_version_id
        scope = {**compute_scope(s, cs, explicit), "engine": body.engine or cs.engine or "toc",
                 **({"pipeline": body.pipeline} if body.pipeline else {})}
        if mem := _memory_context(s, cs, request, scope):
            scope["memory"] = mem
        content = body.content.strip()
        fresh = [a for a in _attachments(s, cs.id) if a.message_id is None]
        if not content and not fresh:
            raise HTTPException(422, "write a message or attach a file")
        um = ChatMessage(session_id=cs.id, role="user", content=content, sources=[],
                         meta=_scope_meta(scope), created_at=_now())
        s.add(um)
        s.flush()
        for a in fresh:  # files uploaded since the last message belong to this one
            a.message_id = um.id
        if not content:  # "just the files": acknowledge them instead of searching
            scope = {**scope, "ack_files": [
                {"filename": a.filename, "pages": (ws.file_info(str(a.document_version_id)) or {}).get("pages")}
                for a in fresh]}
        cs.updated_at = _now()
        ws.touch_project(s, cs.project_id)
        s.flush()
        user_mid = um.id
    return _respond(chat_id, user_mid, uuid.uuid4(), False, scope, body.use_llm, stream)


@router.post("/{chat_id}/messages/{message_id}/regenerate")
def regenerate(chat_id: str, message_id: str, request: Request, body: RegenerateBody | None = None,
               stream: bool = True):
    """Re-answers the user question before this assistant message and replaces the message in place. The scope is
    recomputed (files that finished processing meanwhile are now used)."""
    body = body or RegenerateBody()
    with session_scope() as s:
        cs = _get(s, chat_id)
        am = s.get(ChatMessage, uuid.UUID(uid(message_id, "message id")))
        if am is None or am.session_id != cs.id:
            raise HTTPException(404, "message not found")
        if am.role != "assistant":
            raise HTTPException(422, "only an assistant message can be regenerated")
        um = s.scalars(select(ChatMessage).where(ChatMessage.session_id == cs.id, ChatMessage.role == "user",
                                                 ChatMessage.created_at <= am.created_at)
                       .order_by(ChatMessage.created_at.desc()).limit(1)).first()
        if um is None:
            raise HTTPException(409, "no user question before this message")
        explicit = _check_version(s, body.scope_version_id) or _existing_version(
            s, (um.meta or {}).get("scope_version_id")) or cs.scope_version_id
        scope = {**compute_scope(s, cs, explicit), "engine": body.engine or cs.engine or "toc",
                 **({"pipeline": body.pipeline} if body.pipeline else {})}
        if mem := _memory_context(s, cs, request, scope):
            scope["memory"] = mem
        user_mid, assistant_mid = um.id, am.id
    return _respond(chat_id, user_mid, assistant_mid, True, scope, body.use_llm, stream)


# ---------------------------------------------------------------------------------------------- evidence index
def _evidence_versions(s, cs: ChatSession) -> list[str]:
    """The chat's processed documents: its explicit scope document, else attachments + project files."""
    scope = compute_scope(s, cs, cs.scope_version_id)
    if scope["mode"] == "explicit":
        v = s.get(DocumentVersion, uuid.UUID(scope["version_id"]))
        return [scope["version_id"]] if v is not None and ws.is_processed(v.status) else []
    return list(scope["version_ids"] or ([scope["version_id"]] if scope["version_id"] else []))


@router.post("/{chat_id}/evidence-index", status_code=201)
def evidence_index(chat_id: str, request: Request) -> dict:
    """"Build visual index": starts the `evidence` run (background stages visual_index, domain_classify,
    kb_build; no re-extraction) for each processed document of the chat. 409 when there is no processed document
    or every one already has an open run; documents with an open run are listed in `conflicts`."""
    from eidos.runs import service as runs

    with session_scope() as s:
        cs = _get(s, chat_id)
        vids = _evidence_versions(s, cs)
        pid = str(cs.project_id) if cs.project_id else None
        title = cs.title
    if not vids:
        raise HTTPException(409, "this chat has no processed document to index")
    started, conflicts = [], []
    for v in vids:
        try:
            started.append(runs.create_run(v, preset="evidence", project_id=pid))
        except runs.RunError as e:  # RunConflict (open run / no stages installed), RunNotFound, RunInvalid
            conflicts.append({"version_id": v, "detail": str(e)})
    if not started:
        raise HTTPException(409, conflicts[0]["detail"] if len(conflicts) == 1 else
                            f"no evidence run started: {'; '.join(c['detail'] for c in conflicts)[:500]}")
    with session_scope() as s:
        audit(s, "chat.evidence_index_start", "chat", uuid.UUID(chat_id),
              f"Started the Evidence index for {len(started)} document(s) of chat “{title}”",
              {"version_ids": [r.get("version_id") for r in started], "run_ids": [r.get("id") for r in started],
               "conflicts": conflicts}, request=request)
    return {"runs": started, "conflicts": conflicts}
