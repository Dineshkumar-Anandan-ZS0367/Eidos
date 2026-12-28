"""BOQ Copilot API (`/api/copilot`). Package R owns this router: runs, answers + HITL #2, export, evidence report;
package P added the workbook viewer, cell diagnosis / review and the traceability export
(docs/COPILOT_VIEWER_CONTRACTS.md).
W's workbook endpoints (`eidos.copilot.api_workbook.router`) and Q's query endpoints
(`eidos.copilot.api_query.router`) are included when they are importable. Contract: docs/COPILOT_CONTRACTS.md."""

from __future__ import annotations

import importlib
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from eidos.api.common import uid

log = logging.getLogger("eidos.api.copilot")

router = APIRouter(prefix="/api/copilot", tags=["copilot"])


def call(fn, *args, **kwargs):
    """Copilot errors (they carry an HTTP `status`) -> HTTPException."""
    from eidos.copilot.answers import AnswerError
    from eidos.copilot.provenance import CellNotFilled, DecisionNotAllowed
    from eidos.copilot.report import ReportError
    from eidos.copilot.writeback import ExportError, ExportIntegrityError
    from eidos.runs.service import RunError

    try:
        return fn(*args, **kwargs)
    except (CellNotFilled, DecisionNotAllowed):
        raise
    except ExportIntegrityError as e:
        raise HTTPException(500, {"error": str(e), "mismatches": e.mismatches[:50]}) from None
    except (RunError, AnswerError, ExportError, ReportError) as e:
        raise HTTPException(getattr(e, "status", 400), str(e)) from None


def _actor(request: Request | None, body_actor: str | None = None) -> str:
    if body_actor:
        return body_actor[:128]
    if request is not None:
        h = request.headers.get("x-eidos-user") or request.headers.get("x-user")
        if h:
            return h[:128]
    return "engineer"


# ---------------------------------------------------------------------------------------------- runs
class RunBody(BaseModel):
    version_ids: list[str] | None = None
    sheets: list[str] | None = None
    requirement_ids: list[str] | None = None
    force: bool = False
    concurrency: int | None = None
    investigate: bool | None = None
    use_answer_cache: bool | None = None
    redo_reviewed: bool | None = None


def _audit_run(action: str, run: dict, request: Request, verb: str) -> dict:
    from eidos.audit import record
    from eidos.db.session import session_scope

    with session_scope() as s:
        record(s, action, "copilot_run", run.get("id"),
               f"{verb} copilot run on workbook {run.get('workbook_id')} (state: {run.get('state')})",
               {"workbook_id": run.get("workbook_id"), "state": run.get("state"),
                "progress": run.get("progress")}, request=request)
    return run


@router.post("/workbooks/{wid}/runs", status_code=201)
def start_run(wid: str, request: Request, body: RunBody | None = None) -> dict:
    from eidos.copilot import runner

    body = body or RunBody()
    opts = body.model_dump(exclude_none=True)
    return _audit_run("copilot.run_start", call(runner.start_run, uid(wid, "workbook id"), opts), request, "Started")


@router.get("/workbooks/{wid}/runs")
def list_runs(wid: str, active: bool | None = Query(None), limit: int = Query(50, ge=1, le=500)) -> dict:
    from eidos.copilot import runner

    items = call(runner.list_runs, workbook_id=uid(wid, "workbook id"), active=active, limit=limit)
    return {"items": items, "total": len(items)}


@router.get("/runs/{run_id}")
def get_run(run_id: str, log_tail: bool = Query(False)) -> dict:
    from eidos.copilot import runner

    return call(runner.get_run, uid(run_id, "run id"), log_tail=log_tail)


@router.get("/runs/{run_id}/events")
def run_events(run_id: str, after: int | None = Query(None), limit: int = Query(500, ge=1, le=5000)) -> dict:
    from eidos.copilot import runner

    items = call(runner.run_events, uid(run_id, "run id"), after=after, limit=limit)
    return {"items": items, "events": items, "total": len(items)}


@router.post("/runs/{run_id}/pause")
def pause_run(run_id: str, request: Request) -> dict:
    from eidos.copilot import runner

    return _audit_run("copilot.run_pause", call(runner.pause, uid(run_id, "run id")), request, "Paused")


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: str, request: Request) -> dict:
    from eidos.copilot import runner

    return _audit_run("copilot.run_resume", call(runner.resume, uid(run_id, "run id")), request, "Resumed")


@router.post("/runs/{run_id}/kill")
def kill_run(run_id: str, request: Request) -> dict:
    from eidos.copilot import runner

    return _audit_run("copilot.run_kill", call(runner.kill, uid(run_id, "run id")), request, "Killed")


# ---------------------------------------------------------------------------------------------- answers / HITL #2
@router.get("/workbooks/{wid}/answers")
def list_answers(wid: str, status: str | None = Query(None), sheet: str | None = Query(None),
                 offset: int = Query(0, ge=0), limit: int = Query(5000, ge=1, le=50000)) -> dict:
    from eidos.copilot import answers

    wid = uid(wid, "workbook id")
    every = call(answers.list_answers, wid, status=status, sheet=sheet, limit=10 ** 9)
    counts: dict[str, int] = {}
    for a in call(answers.list_answers, wid, sheet=sheet, limit=10 ** 9) if status else every:
        counts[a["status"]] = counts.get(a["status"], 0) + 1
    return {"items": every[offset:offset + limit], "total": len(every), "counts": counts}


@router.get("/workbooks/{wid}/status")
def workbook_status(wid: str) -> dict:
    from eidos.copilot import answers

    return call(answers.status_counts, uid(wid, "workbook id"))


@router.get("/workbooks/{wid}/summary")
def workbook_summary(wid: str) -> dict:
    """Status mix + latest run for the workbook page (W serves the workbook detail itself)."""
    from eidos.copilot import answers, runner

    wid = uid(wid, "workbook id")
    counts = call(answers.status_counts, wid)
    runs = call(runner.list_runs, workbook_id=wid, limit=1)
    return {"workbook_id": wid, **counts, "latest_run": runs[0] if runs else None}


@router.get("/answers/{aid}")
def get_answer(aid: str) -> dict:
    from eidos.copilot import answers

    return call(answers.get_answer, uid(aid, "answer id"))


class ReviewBody(BaseModel):
    note: str | None = None
    actor: str | None = None


class CorrectBody(BaseModel):
    value: Any = None
    unit: str | None = None
    corrected_value: dict | None = None
    note: str | None = None
    actor: str | None = None


class BulkBody(BaseModel):
    status: str | None = None
    statuses: list[str] | None = None
    sheet: str | None = None
    min_confidence: float | None = None
    note: str | None = None
    actor: str | None = None


@router.post("/answers/{aid}/approve")
def approve_answer(aid: str, request: Request, body: ReviewBody | None = None) -> dict:
    from eidos.copilot import answers

    body = body or ReviewBody()
    return call(answers.approve, uid(aid, "answer id"), actor=_actor(request, body.actor), note=body.note,
                request=request)


@router.post("/answers/{aid}/correct")
def correct_answer(aid: str, body: CorrectBody, request: Request) -> dict:
    from eidos.copilot import answers

    cv = body.corrected_value or {"value": body.value, "unit": body.unit}
    return call(answers.correct, uid(aid, "answer id"), cv, actor=_actor(request, body.actor), note=body.note,
                request=request)


@router.post("/answers/{aid}/reject")
def reject_answer(aid: str, request: Request, body: ReviewBody | None = None) -> dict:
    from eidos.copilot import answers

    body = body or ReviewBody()
    return call(answers.reject, uid(aid, "answer id"), actor=_actor(request, body.actor), note=body.note,
                request=request)


@router.post("/workbooks/{wid}/answers/approve-bulk")
def approve_bulk(wid: str, request: Request, body: BulkBody | None = None) -> dict:
    from eidos.copilot import answers

    body = body or BulkBody()
    statuses = body.statuses or ([x.strip() for x in body.status.split(",") if x.strip()] if body.status else None)
    out = call(answers.bulk_approve, uid(wid, "workbook id"), statuses=statuses, sheet=body.sheet,
               min_confidence=body.min_confidence, actor=_actor(request, body.actor), note=body.note,
               request=request)
    return {**out, "count": out["approved"]}


# ---------------------------------------------------------------------------------------------- export / report
class ExportBody(BaseModel):
    approved_only: bool = True
    traceability: bool | None = None
    spec_check: bool | None = None


def _export_response(wid: str, request: Request, approved_only: bool, traceability: bool | None,
                     spec_check: bool | None = None) -> FileResponse:
    from eidos.copilot import writeback

    res = call(writeback.export_detail, uid(wid, "workbook id"), approved_only=approved_only,
               actor=_actor(request), request=request, traceability=traceability, spec_check=spec_check)
    return FileResponse(res["path"], filename=res["filename"],
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"X-Copilot-Written": str(len(res["written"])),
                                 "X-Copilot-Skipped": str(len(res["skipped"])),
                                 "X-Copilot-Traceability": res.get("traceability_sheet") or "",
                                 "X-Copilot-Spec-Check": res.get("spec_check_sheet") or "",
                                 "Access-Control-Expose-Headers": "X-Copilot-Written, X-Copilot-Skipped, "
                                                                  "X-Copilot-Traceability, X-Copilot-Spec-Check, "
                                                                  "Content-Disposition"})


@router.post("/workbooks/{wid}/export")
def export_workbook(wid: str, request: Request, body: ExportBody | None = None,
                    approved_only: bool | None = Query(None), traceability: bool | None = Query(None),
                    spec_check: bool | None = Query(None)) -> FileResponse:
    flag = approved_only if approved_only is not None else (body.approved_only if body else True)
    trace = traceability if traceability is not None else (body.traceability if body else None)
    spec = spec_check if spec_check is not None else (body.spec_check if body else None)
    return _export_response(wid, request, flag, trace, spec)


@router.get("/workbooks/{wid}/export")
def export_workbook_get(wid: str, request: Request, approved_only: bool = Query(True),
                        traceability: bool | None = Query(None), spec_check: bool | None = Query(None)
                        ) -> FileResponse:
    """File download (the reviewed state); traceability defaults to the copilot_viewer ruleset, the spec check
    sheet to copilot_spec_check.export.default (only when a check has run)."""
    return _export_response(wid, request, approved_only, traceability, spec_check)


# ---------------------------------------------------------------------------------------------- spec check
class SpecProposeBody(BaseModel):
    version_ids: list[str] | None = None
    reasoning_provider: str | None = None


class SpecApproveBody(BaseModel):
    mapping: dict | None = None
    note: str | None = None
    actor: str | None = None
    profile_id: str | None = None  # the proposal the engineer reviewed (approval fails when a newer one exists)


def _spec_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as e:  # no mapping / not approved / no spec table: the engineer can act on it
        raise HTTPException(409, str(e)) from None


@router.get("/workbooks/{wid}/spec-check")
def spec_check_status(wid: str) -> dict:
    """Mapping state (none / proposed / approved), the latest result's summary and the display config."""
    from eidos.copilot import spec_check

    return _spec_call(spec_check.status, uid(wid, "workbook id"))


@router.get("/workbooks/{wid}/spec-check/findings")
def spec_check_findings(wid: str, sheet: str | None = Query(None), status: str | None = Query(None)) -> list[dict]:
    from eidos.copilot import spec_check

    return _spec_call(spec_check.findings, uid(wid, "workbook id"), sheet=sheet, status_filter=status)


@router.post("/workbooks/{wid}/spec-check/propose")
def spec_check_propose(wid: str, body: SpecProposeBody | None = None) -> dict:
    """The agent proposes the spec mapping (one model call, about a minute); the engineer approves it next."""
    from eidos.copilot import spec_check

    b = body or SpecProposeBody()
    if b.reasoning_provider:
        from eidos.registry import get_provider

        if get_provider(b.reasoning_provider) is None:
            raise HTTPException(400, f"unknown provider {b.reasoning_provider!r}")
    client = None
    if b.reasoning_provider:
        from eidos.providers import get_chat_client

        client = get_chat_client(b.reasoning_provider)
    res = _spec_call(spec_check.propose_mapping, uid(wid, "workbook id"), client=client, version_ids=b.version_ids)
    return {k: res.get(k) for k in ("mapping", "errors", "repaired", "model", "version_ids", "workbook_items")}


@router.post("/workbooks/{wid}/spec-check/approve")
def spec_check_approve(wid: str, request: Request, body: SpecApproveBody | None = None) -> dict:
    """HITL: approve the proposed (or an edited) mapping."""
    from eidos.copilot import spec_check

    b = body or SpecApproveBody()
    pid = _spec_call(spec_check.approve_mapping, uid(wid, "workbook id"), b.mapping,
                     actor=_actor(request, b.actor), note=b.note, expected_profile_id=b.profile_id)
    return {"profile_id": pid}


@router.post("/workbooks/{wid}/spec-check/run")
def spec_check_run(wid: str) -> dict:
    """Deterministic check of every row against the approved mapping (seconds; no model)."""
    from eidos.copilot import spec_check

    return _spec_call(spec_check.run_check, uid(wid, "workbook id"))["summary"]


# ---------------------------------------------------------------------------------------------- viewer / diagnosis
@router.get("/viewer/config")
def viewer_config() -> dict:
    from eidos.copilot import provenance

    return provenance.public_config()


@router.get("/workbooks/{wid}/sheets")
def workbook_sheets(wid: str) -> list[dict]:
    from eidos.copilot import viewer

    return call(viewer.sheets, uid(wid, "workbook id"))


@router.get("/workbooks/{wid}/sheets/{sheet}/cells")
def sheet_cells(wid: str, sheet: str, r0: int = Query(1, ge=1), r1: int | None = Query(None, ge=1),
                c0: int = Query(1, ge=1), c1: int | None = Query(None, ge=1)) -> dict:
    from eidos.copilot import viewer

    return call(viewer.cells, uid(wid, "workbook id"), sheet, r0, r1, c0, c1)


def _cell_call(fn, *args, **kwargs):
    from eidos.copilot.provenance import CellNotFilled, DecisionNotAllowed

    try:
        return call(fn, *args, **kwargs)
    except CellNotFilled as e:  # raised before `call` maps it: carries the original cell for the UI
        return JSONResponse(status_code=404, content={"detail": str(e), **e.payload})
    except DecisionNotAllowed as e:
        return JSONResponse(status_code=409, content={"detail": str(e), "allowed_decisions": e.allowed})


@router.get("/workbooks/{wid}/cells/{sheet}/{address}/diagnosis")
def cell_diagnosis(wid: str, sheet: str, address: str):
    from eidos.copilot import provenance

    return _cell_call(provenance.diagnosis, uid(wid, "workbook id"), sheet, address)


class CellReviewBody(BaseModel):
    decision: str
    value: Any = None
    unit: str | None = None
    comment: str | None = None
    actor: str | None = None


@router.post("/workbooks/{wid}/cells/{sheet}/{address}/review")
def cell_review(wid: str, sheet: str, address: str, body: CellReviewBody, request: Request):
    from eidos.copilot import provenance

    return _cell_call(provenance.review, uid(wid, "workbook id"), sheet, address, body.decision, value=body.value,
                      unit=body.unit, comment=body.comment, actor=_actor(request, body.actor), request=request)


@router.get("/workbooks/{wid}/report")
def evidence_report(wid: str, format: str = Query("html", pattern="^(json|md|html)$")):
    from eidos.copilot import report

    path = call(report.evidence_report, uid(wid, "workbook id"))
    target = path.with_suffix({"json": ".json", "md": ".md", "html": ".html"}[format])
    media = {"json": "application/json", "md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8"}
    return FileResponse(str(target), filename=f"evidence_report.{format}", media_type=media[format])


@router.get("/workbooks/{wid}/report/data")
def evidence_report_data(wid: str) -> dict:
    from eidos.copilot import report

    return call(report.report_data, uid(wid, "workbook id"))


# ---------------------------------------------------------------------------------------------- W / Q endpoints
for _mod in ("eidos.copilot.api_workbook", "eidos.copilot.api_query"):
    try:
        router.include_router(importlib.import_module(_mod).router)
    except ModuleNotFoundError as _e:
        if not (_e.name and (_mod == _e.name or _mod.startswith(_e.name + "."))):
            raise
        log.info("copilot sub-router %s not built yet", _mod)
