"""Background runs (eidos.runs): create on a document version, list, detail (events + log tail), pause / resume /
kill. Contract: docs/WORKSPACE_CONTRACTS.md, "Agent R"."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from eidos.api.common import uid
from eidos.runs import service

router = APIRouter(tags=["runs"])


class RunBody(BaseModel):
    preset: Literal["full", "toc", "extract", "retry", "evidence"] | None = None
    stages: list[str] | None = None
    pages: str | None = None
    force: bool = False
    workers: int | None = None
    project_id: str | None = None


def call(fn, *args, **kwargs):
    """eidos.runs errors -> HTTP (404 / 409 / 422)."""
    try:
        return fn(*args, **kwargs)
    except service.RunError as e:
        raise HTTPException(e.status, str(e)) from None


def create(vid: str, body: RunBody | None = None) -> dict:
    body = body or RunBody()
    return call(service.create_run, uid(vid, "version id"), preset=body.preset, stages=body.stages,
                pages=body.pages, force=body.force, workers=body.workers,
                project_id=uid(body.project_id, "project id") if body.project_id else None)


def _audit_run(action: str, run: dict, request, verb: str) -> dict:
    from eidos.audit import record
    from eidos.db.session import session_scope

    with session_scope() as s:
        record(s, action, "run", run.get("id"),
               f"{verb} run on “{run.get('filename') or run.get('version_id')}” (state: {run.get('state')})",
               {"version_id": run.get("version_id"), "state": run.get("state"), "preset": run.get("preset"),
                "stage": run.get("current_stage"), "attempt": run.get("attempt"),
                "pct": (run.get("progress") or {}).get("pct")}, request=request)
    return run


@router.post("/api/documents/{vid}/runs", status_code=201)
def create_run(vid: str, request: Request, body: RunBody | None = None) -> dict:
    return _audit_run("run.start", create(vid, body), request, "Started")


@router.get("/api/runs")
def list_runs(state: str | None = Query(None), version_id: str | None = Query(None),
              project_id: str | None = Query(None), active: bool | None = Query(None),
              limit: int = Query(200, ge=1, le=1000)) -> list[dict]:
    return call(service.list_runs, state=state, version_id=uid(version_id, "version id") if version_id else None,
                project_id=uid(project_id, "project id") if project_id else None, active=active, limit=limit)


@router.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    return call(service.get_run, uid(run_id, "run id"))


@router.post("/api/runs/{run_id}/pause")
def pause(run_id: str, request: Request) -> dict:
    return _audit_run("run.pause", call(service.pause, uid(run_id, "run id")), request, "Paused")


@router.post("/api/runs/{run_id}/resume")
def resume(run_id: str, request: Request) -> dict:
    return _audit_run("run.resume", call(service.resume, uid(run_id, "run id")), request, "Resumed")


@router.post("/api/runs/{run_id}/kill")
def kill(run_id: str, request: Request) -> dict:
    return _audit_run("run.kill", call(service.kill, uid(run_id, "run id")), request, "Killed")
