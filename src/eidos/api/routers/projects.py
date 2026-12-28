"""Projects (ChatGPT-style workspaces): files (document versions) + instructions + chats.

    GET    /api/projects                       [{id, name, description, color, icon, files_count, chats_count, ...}]
    POST   /api/projects                       {name, description?, instructions?, color?, icon?} -> project
    GET    /api/projects/{id}                  project + files + chats (newest first)
    PATCH  /api/projects/{id}                  -> project
    DELETE /api/projects/{id}                  -> 204 (the project and its chats; documents are kept)
    GET    /api/projects/{id}/files            [{version_id, filename, pages, status, frozen_at, run, added_at, source}]
    POST   /api/projects/{id}/files            multipart like POST /api/documents -> {files, runs}
    POST   /api/projects/{id}/files/link       {version_ids: [...]} (add from the library) -> {files}
    DELETE /api/projects/{id}/files/{vid}      unlink only -> 204

Also the workspace helpers shared with the chats router: upload registration, run start (Agent R's run service
when importable, else the jobs-based processing launch), run / file summaries.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from eidos.api import upload as up
from eidos.api.common import job_id_of, launch_process, resolve_run, uid, version_jobs
from eidos.audit import record as audit
from eidos.db.models import ChatSession, DocumentVersion, Project, ProjectDocument
from eidos.db.session import session_scope
from eidos.ui_data import read
from eidos.ui_data.read import _rows, _scalar

router = APIRouter(prefix="/api/projects", tags=["projects"])
PROCESSED = ("ready", "needs_review")
ACTIVE_RUN_STATES = ("queued", "running", "pausing", "paused", "killing")
UPLOAD_PROCESS = ("none", "toc", "full")


def _now() -> datetime:
    return datetime.now(UTC)


# ================================================================================ workspace helpers (shared)
def is_processed(status: str | None) -> bool:
    return status in PROCESSED


def _job_state(state: str | None) -> str:
    return {"running": "running", "done": "completed", "failed": "failed", "cancelled": "killed"}.get(state or "",
                                                                                                   "failed")


def run_brief(vid: str) -> dict | None:
    """{id, state, pct} of the latest run of a version: pipeline_runs (Agent R) when there is one, else the
    latest background job (id null, job_id set)."""
    try:
        r = read._one("SELECT id, state, progress FROM pipeline_runs WHERE document_version_id = :vid "
                      "ORDER BY created_at DESC LIMIT 1", vid=vid)
    except Exception:  # noqa: BLE001 - pipeline_runs missing on an old database
        r = None
    if r:
        pct = (r.get("progress") or {}).get("pct")
        return {"id": str(r["id"]), "state": r["state"], "pct": pct if pct is not None else 0}
    jobs_ = version_jobs(vid, 5)
    if not jobs_:
        return None
    from eidos.api.common import api_state
    from eidos.api.routers.documents import progress

    j = jobs_[0]
    st = api_state(j)
    v = read.version(vid) or {}
    return {"id": None, "job_id": job_id_of(j), "state": _job_state(st),
            "pct": 100 if st == "done" else progress(v, st == "running")["pct"]}


def file_info(vid: str) -> dict | None:
    """{version_id, filename, pages, status, frozen_at, run} of one document version."""
    v = read.version(vid)
    if not v:
        return None
    n = _scalar("SELECT count(*) FROM pages WHERE document_version_id = :vid", vid=vid)
    frozen = _scalar("SELECT frozen_at FROM document_versions WHERE id = :vid", vid=vid)
    return {"version_id": str(v["version_id"]), "filename": v["filename"], "title": v.get("title"),
            "pages": int(n or v.get("total_pages") or 0), "status": v["status"], "frozen_at": frozen,
            "run": run_brief(str(v["version_id"]))}


def _run_out(run, vid: str) -> dict:
    if isinstance(run, dict):
        return {"id": str(run.get("id")) if run.get("id") else None, "version_id": vid,
                "state": run.get("state") or "queued", "job_id": run.get("job_id")}
    rid = getattr(run, "id", None)
    return {"id": str(rid) if rid else None, "version_id": vid, "state": getattr(run, "state", None) or "queued",
            "job_id": getattr(run, "job_id", None)}


def start_run(vid: str, preset: str = "full", project_id: str | None = None) -> dict | None:
    """Start processing a version in the background. Adapter: Agent R's eidos.runs.service.create_run when it is
    importable (a frozen, pausable run), else the jobs-based `eidos process` launch (the documents router logic).
    Returns {id, version_id, state, job_id}, or None when the version is already being processed (409)."""
    try:
        from eidos.runs.service import create_run
    except ImportError:
        create_run = None
    try:
        if create_run is not None:
            return _run_out(create_run(vid, preset=preset, project_id=project_id), vid)
        stages, force = resolve_run(preset, None)
        meta = launch_process(vid, stages, force)
        return {"id": None, "version_id": vid, "state": "running", "job_id": job_id_of(meta)}
    except HTTPException as e:
        if e.status_code == 409:
            return None
        raise
    except Exception as e:
        if getattr(e, "status_code", None) == 409 or "conflict" in type(e).__name__.lower():
            return None
        raise


def register_uploads(files: list[UploadFile], combine_images: bool, title: str | None, process: str,
                     project_id: str | None = None) -> tuple[list[dict], list[dict]]:
    """Same flow as POST /api/documents: store + register each planned document, then start a run (unless
    process is none, or it is a duplicate that was already processed). Returns (documents, runs)."""
    if process not in UPLOAD_PROCESS:
        raise HTTPException(422, "process must be none, toc or full")
    up.check_extensions(files)
    tmp = up.tmp_dir()
    try:
        items = up.receive(files, tmp)
        plan = up.plan_documents(items, combine_images)
        stored = [(name, srcs, up.store(name, srcs)) for name, srcs in plan]
        docs, runs = [], []
        for _name, srcs, path in stored:
            vid, dup = up.register(path, (title or None) if len(stored) == 1 else None, 0)
            v = read.version(vid) or {}
            n = _scalar("SELECT count(*) FROM pages WHERE document_version_id = :vid", vid=vid)
            docs.append({"version_id": vid, "filename": v.get("filename") or path.name,
                         "pages": int(n or v.get("total_pages") or 0), "duplicate": dup,
                         "sources": [s.filename for s in srcs]})
            if process == "none" or (dup and v.get("status") != "registered"):
                continue
            run = start_run(vid, process, project_id)
            if run is not None:
                runs.append(run)
        return docs, runs
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def link_version(s, project_id: uuid.UUID, vid: uuid.UUID, source: str) -> ProjectDocument:
    pd = s.scalar(select(ProjectDocument).where(ProjectDocument.project_id == project_id,
                                                ProjectDocument.document_version_id == vid))
    if pd is None:
        pd = ProjectDocument(project_id=project_id, document_version_id=vid, source=source)
        s.add(pd)
        s.flush()
    return pd


def check_version(s, vid: str, what: str = "version id") -> uuid.UUID:
    v = uuid.UUID(uid(vid, what))
    if s.get(DocumentVersion, v) is None:
        raise HTTPException(404, "document not found")
    return v


def touch_project(s, project_id) -> None:
    if project_id is not None:
        p = s.get(Project, project_id)
        if p is not None:
            p.updated_at = _now()


# ================================================================================ serialisation
def _get(s, project_id: str) -> Project:
    p = s.get(Project, uuid.UUID(uid(project_id, "project id")))
    if p is None:
        raise HTTPException(404, "project not found")
    return p


def check_project(s, project_id: str | None) -> uuid.UUID | None:
    if not project_id:
        return None
    return _get(s, project_id).id


def _counts(pid) -> tuple[int, int]:
    r = read._one("""SELECT (SELECT count(*) FROM project_documents WHERE project_id = :pid) AS files,
                            (SELECT count(*) FROM chat_sessions WHERE project_id = :pid) AS chats""", pid=str(pid))
    return int(r["files"] or 0), int(r["chats"] or 0)


def project_out(p: Project) -> dict:
    files, chats = _counts(p.id)
    return {"id": str(p.id), "name": p.name, "description": p.description, "instructions": p.instructions,
            "color": p.color, "icon": p.icon, "archived": p.archived, "created_at": p.created_at,
            "updated_at": p.updated_at, "files_count": files, "chats_count": chats}


def project_files(pid) -> list[dict]:
    out = []
    for r in _rows("SELECT document_version_id AS vid, source, added_at FROM project_documents "
                   "WHERE project_id = :pid ORDER BY added_at DESC", pid=str(pid)):
        f = file_info(str(r["vid"]))
        if f:
            out.append({**f, "added_at": r["added_at"], "source": r["source"]})
    return out


# ================================================================================ CRUD
class CreateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: str | None = Field(None, max_length=5000)
    instructions: str | None = Field(None, max_length=20000)
    color: str | None = Field(None, max_length=16)
    icon: str | None = Field(None, max_length=32)


class PatchBody(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = Field(None, max_length=5000)
    instructions: str | None = Field(None, max_length=20000)
    color: str | None = Field(None, max_length=16)
    icon: str | None = Field(None, max_length=32)
    archived: bool | None = None


@router.get("")
def list_projects(archived: bool = False, q: str | None = Query(None, max_length=200)) -> list[dict]:
    with session_scope() as s:
        stmt = select(Project).where(Project.archived.is_(archived)).order_by(Project.updated_at.desc())
        if q and q.strip():
            stmt = stmt.where(Project.name.ilike(f"%{q.strip()}%"))
        return [project_out(p) for p in s.scalars(stmt)]


@router.post("", status_code=201)
def create_project(body: CreateBody, request: Request) -> dict:
    with session_scope() as s:
        p = Project(name=body.name.strip(), description=body.description, instructions=body.instructions,
                    color=body.color, icon=body.icon, archived=False, created_at=_now(), updated_at=_now())
        s.add(p)
        s.flush()
        audit(s, "project.create", "project", p.id, f"Created project “{p.name}”", request=request)
        return project_out(p)


@router.get("/{project_id}")
def get_project(project_id: str) -> dict:
    from eidos.api.routers.chats import session_out

    with session_scope() as s:
        p = _get(s, project_id)
        chats = [session_out(s, cs) for cs in s.scalars(select(ChatSession).where(
            ChatSession.project_id == p.id, ChatSession.archived.is_(False)).order_by(ChatSession.updated_at.desc()))]
        return {**project_out(p), "files": project_files(p.id), "chats": chats}


@router.patch("/{project_id}")
def patch_project(project_id: str, body: PatchBody, request: Request) -> dict:
    with session_scope() as s:
        p = _get(s, project_id)
        changed = {}
        for k in body.model_fields_set:
            v = getattr(body, k)
            if k in ("name", "archived") and v is None:
                continue
            new = v.strip() if k == "name" else v
            if getattr(p, k) != new:
                changed[k] = {"from": getattr(p, k), "to": new}
            setattr(p, k, new)
        if changed:
            what = ", ".join("instructions" if k == "instructions" else k for k in changed)
            audit(s, "project.update", "project", p.id, f"Updated project “{p.name}” ({what})",
                  {k: (v if k != "instructions" else {"changed": True}) for k, v in changed.items()},
                  request=request)
        p.updated_at = _now()
        s.flush()
        return project_out(p)


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: str, request: Request) -> Response:
    """Deletes the project, its chats (and their messages / attachments) and its file links. The documents
    themselves are kept in the library."""
    with session_scope() as s:
        p = _get(s, project_id)
        chats = s.scalars(select(ChatSession).where(ChatSession.project_id == p.id)).all()
        links = s.scalars(select(ProjectDocument).where(ProjectDocument.project_id == p.id)).all()
        audit(s, "project.delete", "project", p.id,
              f"Deleted project “{p.name}” ({len(chats)} chat(s), {len(links)} file link(s); documents kept)",
              {"name": p.name, "chats": [c.title for c in chats][:200], "files": len(links)}, request=request)
        for cs in chats:
            s.delete(cs)
        for pd in links:
            s.delete(pd)
        s.flush()
        s.delete(p)
    return Response(status_code=204)


# ================================================================================ files
@router.get("/{project_id}/files")
def list_files(project_id: str) -> list[dict]:
    with session_scope() as s:
        pid = _get(s, project_id).id
    return project_files(pid)


@router.post("/{project_id}/files")
def upload_files(project_id: str, request: Request, files: Annotated[list[UploadFile], File()],
                 combine_images: Annotated[bool, Form()] = False,
                 title: Annotated[str | None, Form()] = None,
                 process: Annotated[str, Form()] = "full") -> dict:
    with session_scope() as s:
        pid = _get(s, project_id).id
    docs, runs = register_uploads(files, combine_images, title, process, str(pid))
    with session_scope() as s:
        for d in docs:
            link_version(s, pid, uuid.UUID(d["version_id"]), "upload")
        touch_project(s, pid)
        if docs:
            audit(s, "project.file_add", "project", pid, f"Uploaded {len(docs)} file(s) to the project",
                  {"files": [d.get("filename") for d in docs], "runs": [r.get("id") for r in runs]},
                  request=request)
    linked = {r["vid"]: r for r in _rows("SELECT document_version_id AS vid, source, added_at FROM "
                                         "project_documents WHERE project_id = :pid", pid=str(pid))}
    out = []
    for d in docs:
        f = file_info(d["version_id"]) or {}
        lk = linked.get(d["version_id"]) or {}
        out.append({**f, "duplicate": d["duplicate"], "sources": d["sources"], "added_at": lk.get("added_at"),
                    "source": lk.get("source", "upload")})
    return {"files": out, "runs": runs}


class LinkBody(BaseModel):
    version_ids: list[str] = Field(..., min_length=1, max_length=200)


@router.post("/{project_id}/files/link")
def link_files(project_id: str, body: LinkBody) -> dict:
    """Add existing library documents to the project (source "link"). No run is started."""
    with session_scope() as s:
        pid = _get(s, project_id).id
        vids = [check_version(s, v) for v in body.version_ids]
        for v in vids:
            link_version(s, pid, v, "link")
        touch_project(s, pid)
    wanted = {str(v) for v in vids}
    return {"files": [f for f in project_files(pid) if f["version_id"] in wanted]}


@router.delete("/{project_id}/files/{vid}", status_code=204)
def unlink_file(project_id: str, vid: str, request: Request) -> Response:
    """Removes the file from the project only; the document stays in the library."""
    with session_scope() as s:
        pid = _get(s, project_id).id
        pd = s.scalar(select(ProjectDocument).where(ProjectDocument.project_id == pid,
                                                    ProjectDocument.document_version_id == uuid.UUID(uid(vid))))
        if pd is None:
            raise HTTPException(404, "file is not in this project")
        f = file_info(str(pd.document_version_id)) or {}
        audit(s, "project.file_remove", "project", pid,
              f"Removed “{f.get('filename') or vid}” from the project (document kept)",
              {"version_id": pd.document_version_id, "filename": f.get("filename")}, request=request)
        s.delete(pd)
        touch_project(s, pid)
    return Response(status_code=204)
