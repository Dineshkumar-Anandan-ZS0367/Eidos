"""Workbook endpoints of the BOQ Copilot (package W). `router` has no prefix: package R mounts it under
/api/copilot, so the paths below become /api/copilot/workbooks/...

    POST /workbooks                         multipart `files` (one or more .xlsx) [+ form project_id]
    GET  /workbooks                         list
    GET  /workbooks/{id}                    detail: sheets, status, latest profile / proposal / approved, counts
    POST /workbooks/{id}/profile            deterministic profile (kind=profile)
    GET  /workbooks/{id}/profile            latest profile
    POST /workbooks/{id}/propose            schema proposal (template > model > deterministic) {use_llm?}
    GET  /workbooks/{id}/proposal           latest proposal
    PUT  /workbooks/{id}/proposal           engineer edit {proposal, actor?, note?} (HITL "change")
    POST /workbooks/{id}/approve            HITL #1 {proposal?, actor?, note?}
    POST /workbooks/{id}/aliases            HITL #1 alias {label, aliases?, action: confirm|edit, header?, sheet?,
                                            column?, actor?, note?} (copilot memory learns a template note)
    POST /workbooks/{id}/normalize          requirements upsert -> counts
    GET  /workbooks/{id}/requirements       paged ?sheet=&status=a,b&offset=&limit=
    GET  /workbooks/{id}/applicability      rows x target columns -> action, reason, source (+ counts) ?sheet=
    POST /workbooks/{id}/applicability/run  re-normalise (deterministic pass) + agent pass {agent?, sheet?, rows?,
                                            max_calls?, provider?}
    POST /workbooks/{id}/applicability/override  engineer decision {requirement_id, action, reason?, actor?}

Errors: 404 unknown workbook / missing prerequisite, 422 invalid input (a schema that does not fit the
workbook returns {"detail": {"message", "errors": [...]}}).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from eidos.copilot.contracts import WorkbookSchemaProposal

router = APIRouter(tags=["copilot-workbooks"])


def _uid(value: str, what: str = "workbook id") -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, f"invalid {what}: {value!r}") from None


def _call(fn, *args, **kwargs):
    from eidos.copilot.workbook.schema_agent import SchemaError

    try:
        return fn(*args, **kwargs)
    except LookupError as e:
        raise HTTPException(404, str(e).strip("'\"")) from None
    except SchemaError as e:
        raise HTTPException(422, {"message": "the schema does not fit the workbook", "errors": e.errors}) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def workbook_dict(wb) -> dict:
    return {"id": str(wb.id), "filename": wb.filename, "sha256": wb.sha256, "size_bytes": wb.size_bytes,
            "sheets": wb.sheets or [], "status": wb.status, "project_id": str(wb.project_id) if wb.project_id
            else None, "error": wb.error, "created_at": _iso(wb.created_at), "updated_at": _iso(wb.updated_at)}


def _profile_ref(row) -> dict | None:
    if row is None:
        return None
    return {"id": str(row.id), "version": row.version, "kind": row.kind, "status": row.status,
            "model": row.model_name, "confidence": row.confidence, "header_signature": row.header_signature,
            "created_at": _iso(row.created_at), "approved_at": _iso(row.approved_at)}


# ---------------------------------------------------------------------------------------------- upload / list
@router.post("/workbooks", status_code=201)
def upload_workbooks(request: Request, files: Annotated[list[UploadFile], File()],
                     project_id: Annotated[str | None, Form()] = None) -> dict:
    from eidos.copilot.workbook.parser import store_workbook

    pid = _uid(project_id, "project id") if project_id else None
    out, errors = [], []
    for f in files:
        try:
            wb = store_workbook(f.file.read(), f.filename or "workbook.xlsx", project_id=pid, request=request)
            out.append(workbook_dict(wb))
        except ValueError as e:
            errors.append({"filename": f.filename, "error": str(e)})
    if not out:
        raise HTTPException(422, {"message": "no workbook could be stored", "errors": errors})
    return {"workbooks": out, "errors": errors}


@router.get("/workbooks")
def list_workbooks(status: str | None = Query(None), limit: int = Query(100, ge=1, le=500)) -> dict:
    from sqlalchemy import select

    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        q = select(Workbook).order_by(Workbook.created_at.desc()).limit(limit)
        if status:
            q = q.where(Workbook.status == status)
        return {"workbooks": [workbook_dict(w) for w in s.scalars(q)]}


@router.get("/workbooks/{wid}")
def get_workbook(wid: str) -> dict:
    from eidos.copilot.requirements import requirement_counts
    from eidos.copilot.workbook.schema_agent import latest_row
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        wb = s.get(Workbook, _uid(wid))
        if wb is None:
            raise HTTPException(404, f"workbook not found: {wid}")
        prof = latest_row(s, wb.id, "profile")
        sheets = []
        by_name = {x["sheet_name"]: x for x in (prof.body.get("sheets") if prof else []) or []}
        for sh in wb.sheets or []:
            p = by_name.get(sh.get("name")) or {}
            sheets.append({**sh, "table_type": p.get("table_type"), "item_rows": p.get("item_rows"),
                           "existing_values": (p.get("existing_values") or {}).get("count"),
                           "header_rows": p.get("header_rows"), "unit_source": p.get("unit_source")})
        return {**workbook_dict(wb), "sheets": sheets, "profile": _profile_ref(prof),
                "proposal": _profile_ref(latest_row(s, wb.id, "proposal")),
                "approved": _profile_ref(latest_row(s, wb.id, "approved", "approved")),
                "requirements": requirement_counts(wb.id, s=s)}


# ---------------------------------------------------------------------------------------------- profile
@router.post("/workbooks/{wid}/profile")
def profile(wid: str, request: Request) -> dict:
    from eidos.copilot.workbook.profiler import profile_workbook

    row = _call(profile_workbook, _uid(wid), request=request, actor="user")
    return {**_profile_ref(row), "profile": row.body}


@router.get("/workbooks/{wid}/profile")
def get_profile(wid: str) -> dict:
    from eidos.copilot.workbook.schema_agent import latest_row
    from eidos.db.session import session_scope

    with session_scope() as s:
        row = latest_row(s, _uid(wid), "profile")
        if row is None:
            raise HTTPException(404, "no profile yet; POST /workbooks/{id}/profile")
        return {**_profile_ref(row), "profile": row.body}


# ---------------------------------------------------------------------------------------------- schema / HITL #1
class ProposeBody(BaseModel):
    use_llm: bool | None = None


class ProposalEdit(BaseModel):
    proposal: WorkbookSchemaProposal
    actor: str = "engineer"
    note: str | None = None


class ApproveBody(BaseModel):
    proposal: WorkbookSchemaProposal | None = None
    actor: str = "engineer"
    note: str | None = None


@router.post("/workbooks/{wid}/propose")
def propose(wid: str, request: Request, body: ProposeBody | None = None) -> dict:
    from eidos.copilot.workbook.schema_agent import latest_proposal, propose_schema

    wb_id = _uid(wid)
    _call(propose_schema, wb_id, use_llm=(body.use_llm if body else None), request=request, actor="user")
    return latest_proposal(wb_id)


@router.get("/workbooks/{wid}/proposal")
def get_proposal(wid: str) -> dict:
    from eidos.copilot.workbook.schema_agent import latest_proposal

    out = latest_proposal(_uid(wid))
    if out is None:
        raise HTTPException(404, "no proposal yet; POST /workbooks/{id}/propose")
    return out


@router.put("/workbooks/{wid}/proposal")
def edit_proposal(wid: str, body: ProposalEdit, request: Request) -> dict:
    from eidos.copilot.workbook.schema_agent import latest_proposal, save_proposal

    wb_id = _uid(wid)
    _call(save_proposal, wb_id, body.proposal, actor=body.actor, note=body.note, request=request)
    return latest_proposal(wb_id)


@router.post("/workbooks/{wid}/approve")
def approve(wid: str, request: Request, body: ApproveBody | None = None) -> dict:
    from eidos.copilot.workbook.schema_agent import approve_schema

    body = body or ApproveBody()
    row = _call(approve_schema, _uid(wid), body.proposal, body.actor, body.note, request=request)
    return {**_profile_ref(row), "schema": row.body}


class AliasBody(BaseModel):
    label: str
    aliases: list[str] = []
    action: Literal["confirm", "edit"] = "confirm"
    header: str | None = None
    sheet: str | None = None
    column: str | None = None
    actor: str = "engineer"
    note: str | None = None


@router.post("/workbooks/{wid}/aliases")
def alias_decision(wid: str, body: AliasBody, request: Request) -> dict:
    from eidos.copilot.workbook.schema_agent import record_alias

    return _call(record_alias, _uid(wid), body.label, aliases=body.aliases, action=body.action, sheet=body.sheet,
                 column=body.column, header=body.header, actor=body.actor, note=body.note, request=request)


# ---------------------------------------------------------------------------------------------- requirements
@router.post("/workbooks/{wid}/normalize")
def normalize(wid: str, request: Request) -> dict:
    from eidos.copilot.requirements import normalize as _normalize
    from eidos.copilot.requirements import requirement_counts

    wb_id = _uid(wid)
    models = _call(_normalize, wb_id, request=request, actor="user")
    counts = requirement_counts(wb_id)
    return {"count": len(models), **counts}


@router.get("/workbooks/{wid}/requirements")
def requirements(wid: str, sheet: str | None = Query(None), status: str | None = Query(None),
                 offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000)) -> dict:
    from eidos.copilot.requirements import list_requirements

    total, items = list_requirements(_uid(wid), sheet=sheet, status=status, offset=offset, limit=limit)
    return {"total": total, "offset": offset, "limit": limit, "items": [m.model_dump(mode="json") for m in items]}


# ---------------------------------------------------------------------------------------------- applicability
class ApplicabilityRunBody(BaseModel):
    agent: bool = True
    sheet: str | None = None
    rows: list[int] | None = None
    max_calls: int | None = None
    provider: str | None = None


class ApplicabilityOverride(BaseModel):
    requirement_id: str
    action: Literal["extract", "calculate", "validate_existing", "keep", "not_applicable", "review"]
    reason: str | None = None
    actor: str = "engineer"


def _workbook_or_404(wb_id: uuid.UUID):
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        if s.get(Workbook, wb_id) is None:
            raise HTTPException(404, f"workbook not found: {wb_id}")


@router.get("/workbooks/{wid}/applicability")
def get_applicability(wid: str, sheet: str | None = Query(None)) -> dict:
    from eidos.copilot import applicability

    wb_id = _uid(wid)
    _workbook_or_404(wb_id)
    return applicability.matrix(wb_id, sheet)


@router.post("/workbooks/{wid}/applicability/run")
def run_applicability(wid: str, request: Request, body: ApplicabilityRunBody | None = None) -> dict:
    from eidos.copilot import applicability

    body = body or ApplicabilityRunBody()
    if body.max_calls is not None and body.max_calls < 0:
        raise HTTPException(422, "max_calls must be >= 0")
    return _call(applicability.refresh, _uid(wid), agent=body.agent, sheet=body.sheet, rows=body.rows,
                 max_calls=body.max_calls, provider=body.provider, request=request, actor="user")


@router.post("/workbooks/{wid}/applicability/override")
def override_applicability(wid: str, body: ApplicabilityOverride, request: Request) -> dict:
    from eidos.copilot import applicability
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    wb_id = _uid(wid)
    rid = _uid(body.requirement_id, "requirement id")
    with session_scope() as s:
        row = s.get(EngineeringRequirement, rid)
        if row is None or row.workbook_id != wb_id:
            raise HTTPException(404, f"requirement not found in workbook {wid}: {body.requirement_id}")
    return _call(applicability.override, rid, body.action, body.reason, actor=body.actor, request=request)


class ApplicabilityBulkOverride(BaseModel):
    from_action: Literal["extract", "calculate", "validate_existing", "keep", "not_applicable", "review"]
    to_action: Literal["extract", "calculate", "validate_existing", "keep", "not_applicable", "review"] | None = None
    reason: str
    sheet: str | None = None
    actor: str = "engineer"


@router.post("/workbooks/{wid}/applicability/override-bulk")
def bulk_override_applicability(wid: str, body: ApplicabilityBulkOverride, request: Request) -> dict:
    """Every cell whose applicability is `from_action` -> `to_action` (or its own work action), one audited override
    per cell; a reason is required."""
    from eidos.copilot import applicability

    wb_id = _uid(wid)
    _workbook_or_404(wb_id)
    return _call(applicability.bulk_override, wb_id, body.from_action, body.reason, to_action=body.to_action,
                 sheet=body.sheet, actor=body.actor, request=request)


__all__ = ["router", "workbook_dict"]
