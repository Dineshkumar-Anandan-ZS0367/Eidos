"""Documents: library list, upload (+ background run), processing detail, process (= create run) / delete.

Processing is a background run (eidos.runs): `POST /{vid}/process` is kept as an alias of
`POST /{vid}/runs` and returns {job_id, run_id}. List and detail carry the latest `run` and `frozen_at`."""

from __future__ import annotations

import shutil
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

from eidos.api import upload as up
from eidos.api.common import (
    all_jobs,
    job_brief,
    running_job,
    stage_defs,
    uid,
    version_jobs,
)
from eidos.runs import service as runs
from eidos.ui_data import read
from eidos.ui_data.read import _one, _scalar

router = APIRouter(prefix="/api/documents", tags=["documents"])


# ---------------------------------------------------------------------------------------------- helpers
def _stage_names() -> list[str]:
    return [d["name"] for d in stage_defs() if d["installed"]]


def progress(v: dict, alive: bool) -> dict:
    ss = v.get("stage_status") or {}
    names = _stage_names()
    done = [n for n in names if isinstance(ss.get(n), dict) and ss[n].get("ok")]
    failed = [n for n in names if isinstance(ss.get(n), dict) and not ss[n].get("ok")]
    current = v.get("status") if v.get("status") in names and (alive or v.get("status") not in done) else None
    total = len(names) or 1
    return {"done_stages": len(done), "total_stages": len(names), "current_stage": current,
            "failed_stages": failed, "pct": round(100 * len(done) / total)}


def stage_rows(v: dict, alive: bool) -> list[dict]:
    """State per stage: running = the version status is this stage and a job is alive; done / failed / stale
    from DocumentVersion.stage_status; pages_done / pages_failed from processing_jobs (latest job per page)."""
    ss = v.get("stage_status") or {}
    jc: dict[str, dict[str, int]] = {}
    for r in read.job_counts(v["version_id"]):
        jc.setdefault(r["stage"], {})[r["status"]] = int(r["n"])
    rows = []
    for d in stage_defs():
        if not d["installed"]:
            continue
        name = d["name"]
        s = ss.get(name) if isinstance(ss.get(name), dict) else None
        counts = dict((s or {}).get("counts") or {})
        seconds = counts.pop("seconds", None)
        message = (s or {}).get("message") or ""
        if v.get("status") == name and alive:
            state = "running"
        elif s is not None:
            state = "failed" if not s.get("ok") else ("stale" if s.get("stale") else "done")
            if s.get("stale") and s.get("stale_because"):
                message = message or f"outputs of {s['stale_because']} changed; re-run this step"
        elif v.get("status") == name:
            state, message = "failed", "interrupted (no job is running)"
        else:
            state = "pending"
        j = jc.get(name, {})
        rows.append({"name": name, "order": d["order"], "label": d["label"], "state": state, "counts": counts,
                     "seconds": seconds, "pages_done": j.get("done", 0), "pages_failed": j.get("failed", 0),
                     "message": message})
    return rows


def coverage(vid: str) -> dict | None:
    r = _one("""SELECT count(*) FILTER (WHERE state = 'complete') AS complete,
                       count(*) FILTER (WHERE state = 'partial') AS partial,
                       count(*) FILTER (WHERE state = 'failed') AS failed,
                       coalesce(sum((metrics->>'words_total')::numeric), 0) AS words_total,
                       coalesce(sum((metrics->>'words_residual')::numeric), 0) AS residual_words,
                       count(*) AS n
                FROM page_coverage WHERE document_version_id = :version_id AND stage = 'coverage'""",
             version_id=vid)
    if not r or not r["n"]:
        return None
    return {k: int(r[k] or 0) for k in ("complete", "partial", "failed", "words_total", "residual_words")}


def graph_counts(vid: str) -> dict | None:
    try:
        stored = int(_scalar("SELECT count(*) FROM graph_edges WHERE document_version_id = :version_id",
                             version_id=vid) or 0)
        structural = int(_scalar("SELECT count(*) FROM graph_edges_all WHERE document_version_id = :version_id "
                                 "AND origin = 'structural'", version_id=vid) or 0)
    except Exception:  # noqa: BLE001 - graph view missing on an old database
        return None
    return {"stored_edges": stored, "structural_edges": structural}


def _pages(v: dict) -> int:
    return int(v.get("n_pages") or v.get("total_pages") or 0)


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _frozen(vid: str | None = None) -> dict[str, str]:
    """{version_id: frozen_at} for frozen versions (one, or all)."""
    if vid:
        rows = read._rows("SELECT id, frozen_at FROM document_versions WHERE id = :version_id "
                          "AND frozen_at IS NOT NULL", version_id=vid)
    else:
        rows = read._rows("SELECT id, frozen_at FROM document_versions WHERE frozen_at IS NOT NULL")
    return {str(r["id"]): _iso(r["frozen_at"]) for r in rows}


def _run_alive(run: dict | None) -> bool:
    return bool(run and run["state"] in runs.LIVE_STATES)


def _get_version(vid: str) -> dict:
    v = read.version(uid(vid, "version id"))
    if not v:
        raise HTTPException(404, "document not found")
    return v


# ---------------------------------------------------------------------------------------------- list / detail
@router.get("")
def list_documents() -> list[dict]:
    latest: dict[str, dict] = {}
    for j in all_jobs(300):  # newest first; a running job wins over older finished ones
        vid = j.get("version_id")
        if vid and (vid not in latest or (j["state"] == "running" and latest[vid]["state"] != "running")):
            latest[vid] = j
    out = []
    latest_runs = runs.latest_runs()
    frozen = _frozen()
    for v in read.list_versions():
        j = latest.get(v["version_id"])
        run = latest_runs.get(v["version_id"])
        alive = bool(j and j["state"] == "running") or _run_alive(run)
        out.append({"version_id": v["version_id"], "document_id": v["document_id"], "filename": v["filename"],
                    "title": v["title"], "pages": _pages(v), "status": v["status"], "created_at": v["created_at"],
                    "progress": progress(v, alive), "job": job_brief(j), "run": run,
                    "frozen_at": frozen.get(v["version_id"])})
    return out


@router.get("/{vid}")
def document_detail(vid: str) -> dict:
    v = _get_version(vid)
    vid = v["version_id"]
    jobs_ = version_jobs(vid, 20)
    job = next((j for j in jobs_ if j["state"] == "running"), None)
    run = runs.latest_run(vid)
    alive = job is not None or _run_alive(run)
    v["n_pages"] = _scalar("SELECT count(*) FROM pages WHERE document_version_id = :version_id", version_id=vid)
    review = int(_scalar("SELECT count(*) FROM review_items WHERE document_version_id = :version_id "
                         "AND state = 'open'", version_id=vid) or 0)
    return {"version_id": vid, "document_id": v["document_id"], "filename": v["filename"], "title": v["title"],
            "pages": _pages(v), "status": v["status"], "created_at": v["created_at"],
            "progress": progress(v, alive), "stages": stage_rows(v, alive),
            "coverage": coverage(vid), "review_open": review, "graph": graph_counts(vid),
            "job": job_brief(job or (jobs_[0] if jobs_ else None)), "run": run,
            "frozen_at": _frozen(vid).get(vid)}


# ---------------------------------------------------------------------------------------------- upload
UPLOAD_PROCESS = {"none": "none", "toc": "toc", "full": "full"}


@router.post("")
def upload_documents(files: Annotated[list[UploadFile], File()],
                     combine_images: Annotated[bool, Form()] = False,
                     title: Annotated[str | None, Form()] = None,
                     process: Annotated[str, Form()] = "full",
                     page_offset: Annotated[int, Form()] = 0) -> dict:
    if process not in UPLOAD_PROCESS:
        raise HTTPException(422, "process must be none, toc or full")
    up.check_extensions(files)
    tmp = up.tmp_dir()
    try:
        items = up.receive(files, tmp)
        plan = up.plan_documents(items, combine_images)
        stored = [(name, srcs, up.store(name, srcs)) for name, srcs in plan]
        docs, jobs_ = [], []
        for name, srcs, path in stored:
            vid, dup = up.register(path, (title or None) if len(stored) == 1 else None, int(page_offset or 0))
            v = read.version(vid) or {}
            n = _scalar("SELECT count(*) FROM pages WHERE document_version_id = :version_id", version_id=vid)
            docs.append({"version_id": vid, "filename": v.get("filename") or path.name,
                         "pages": int(n or v.get("total_pages") or 0), "duplicate": dup,
                         "sources": [s.filename for s in srcs]})
            if process == "none" or (dup and v.get("status") != "registered"):
                continue  # a duplicate that was already processed is not run again
            try:  # a background run: freezes the version, then processes it
                run = runs.create_run(vid, preset=process)
            except runs.RunConflict:  # already being processed
                continue
            except runs.RunError as e:
                raise HTTPException(e.status, str(e)) from None
            jobs_.append({"id": run.get("job_id"), "version_id": vid, "run_id": run["id"]})
        return {"documents": docs, "jobs": jobs_}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------------- process / delete
class ProcessBody(BaseModel):
    preset: Literal["full", "toc", "extract", "retry"] | None = None
    stages: list[str] | None = None
    pages: str | None = None
    force: bool = False
    workers: int | None = None


@router.post("/{vid}/process")
def process_document(vid: str, body: ProcessBody | None = None) -> dict:
    """Alias of POST /api/documents/{vid}/runs (kept for older clients): creates a background run."""
    v = _get_version(vid)
    body = body or ProcessBody()
    try:
        run = runs.create_run(v["version_id"], preset=body.preset, stages=body.stages, pages=body.pages,
                              force=body.force, workers=body.workers)
    except runs.RunError as e:
        raise HTTPException(e.status, str(e)) from None
    return {"job_id": run.get("job_id"), "run_id": run["id"]}


@router.delete("/{vid}", status_code=204)
def delete_document(vid: str, request: Request) -> Response:
    """Removes the version (and its document + pack memory when it was the only version); rows cascade. Files stay
    on disk.
    Refused (409) while a run (or a plain job) is active on the version."""
    v = _get_version(vid)
    live = runs.live_run(v["version_id"])
    if live:
        raise HTTPException(409, f"a run is {live['state']} on this document; pause or kill it first")
    if running_job(v["version_id"]):
        raise HTTPException(409, "a job is running for this document; cancel it first")
    from sqlalchemy import text

    from eidos.audit import record
    from eidos.db.session import session_scope

    with session_scope() as s:
        record(s, "document.delete", "document_version", v["version_id"],
               f"Deleted document “{v.get('filename')}” ({v.get('pages')} pages)",
               {"filename": v.get("filename"), "pages": v.get("pages"), "status": v.get("status"),
                "document_id": v.get("document_id"), "frozen_at": v.get("frozen_at")}, request=request)
        others = s.execute(text("SELECT count(*) FROM document_versions WHERE document_id = :d AND id <> :v"),
                           {"d": v["document_id"], "v": v["version_id"]}).scalar()
        # version-scoped knowledge-base concepts have no FK to the version (their sources cascade)
        s.execute(text("DELETE FROM kb_concepts WHERE scope = 'document_version' AND scope_id = :v"),
                  {"v": v["version_id"]})
        if others:
            s.execute(text("DELETE FROM document_versions WHERE id = :v"), {"v": v["version_id"]})
        else:
            s.execute(text("DELETE FROM documents WHERE id = :d"), {"d": v["document_id"]})
            # the last version: the document's pack memory goes too (kept while other versions remain)
            from eidos.memory.service import purge_document

            purge_document(s, v["document_id"])
    _purge_visual_points(v["version_id"])
    return Response(status_code=204)


def _purge_visual_points(version_id) -> None:
    """Best effort: drop the version's ColQwen points (page images / view crops) from the visual collection."""
    try:
        from qdrant_client import models

        from eidos.db.session import session_scope
        from eidos.index.qdrant_store import get_client
        from eidos.rag.visual_store import visual_settings

        with session_scope() as s:
            name = visual_settings(s).get("collection") or "eidos_visual"
        c = get_client()
        if c.collection_exists(name):
            c.delete(name, points_selector=models.FilterSelector(filter=models.Filter(must=[models.FieldCondition(
                key="document_version_id", match=models.MatchValue(value=str(version_id)))])))
    except Exception:  # deleting the document must not fail on the vector store
        import logging

        logging.getLogger(__name__).warning("could not purge visual points of %s", version_id, exc_info=True)

