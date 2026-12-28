"""Query / evidence endpoints of the BOQ Copilot (package Q). `router` has no prefix; package R includes it under
/api/copilot.

    POST /requirements/{id}/plan          {use_cache?}                     -> QueryPlan
    POST /requirements/{id}/retrieve      {version_ids?, use_cache?}       -> {plan, retrieval_key, cached, evidence, trace}
    POST /requirements/{id}/adjudicate    {version_ids?, use_cache?, investigate?}
                                                                           -> {plan, retrieval_key, adjudication, rejected, ...}
    GET  /requirements/{id}/census-spec                                    -> {lock, current}
    PUT  /requirements/{id}/census-spec   {spec|null, note?}               -> lock / unlock the census definition
    GET  /plans/{key}                                                      -> plan cache row
    GET  /retrievals/{key}                                                 -> retrieval cache row
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(tags=["copilot-query"])


class PlanBody(BaseModel):
    use_cache: bool = True


class RetrieveBody(BaseModel):
    version_ids: list[str] | None = Field(None, max_length=500)
    use_cache: bool = True


class AdjudicateBody(RetrieveBody):
    investigate: bool = True


def _req(requirement_id: str):
    from eidos.copilot.planner import load_requirement

    req = load_requirement(requirement_id)
    if req is None:
        raise HTTPException(404, "requirement not found")
    return req


def _versions(req, given: list[str] | None) -> list[str]:
    if given:
        return [str(v) for v in given]
    import uuid

    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        wb = s.get(Workbook, uuid.UUID(req.workbook_id))
        vids = [str(v) for v in (wb.evidence_version_ids or [])] if wb is not None else []
    if not vids:
        raise HTTPException(422, "no evidence document versions: pass version_ids or set the workbook's corpus")
    return vids


@router.post("/requirements/{requirement_id}/plan")
def plan_requirement(requirement_id: str, body: PlanBody | None = None) -> dict:
    from eidos.copilot.planner import plan

    req = _req(requirement_id)
    return plan(req, use_cache=(body or PlanBody()).use_cache).model_dump(mode="json")


class CensusLockBody(BaseModel):
    spec: dict | None = None  # None removes the lock
    note: str | None = Field(None, max_length=300)


@router.get("/requirements/{requirement_id}/census-spec")
def get_census_spec(requirement_id: str) -> dict:
    """The row's census definition: the engineer's lock (if any) and the definition the census would use now."""
    from eidos.copilot import census

    req = _req(requirement_id)
    cfg, _ = census.settings()
    lock = (req.attributes or {}).get(census.LOCK_KEY)
    try:
        current = census.census_spec(req, cfg)
    except Exception:  # noqa: BLE001 - no model reachable: the lock is still shown
        current = None
    return {"requirement_id": requirement_id, "lock": lock, "current": current}


@router.put("/requirements/{requirement_id}/census-spec")
def put_census_spec(requirement_id: str, body: CensusLockBody) -> dict:
    """Lock (spec) or unlock (spec null) the row's census definition. Takes effect on the next answer of the row."""
    from eidos.copilot import census

    _req(requirement_id)
    try:
        return census.lock_spec(requirement_id, body.spec, note=body.note)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except KeyError as e:
        raise HTTPException(404, "requirement not found") from e


@router.post("/requirements/{requirement_id}/retrieve")
def retrieve_requirement(requirement_id: str, body: RetrieveBody | None = None) -> dict:
    from eidos.copilot.planner import plan
    from eidos.copilot.retrieval import retrieve_detailed

    body = body or RetrieveBody()
    req = _req(requirement_id)
    vids = _versions(req, body.version_ids)
    p = plan(req, use_cache=body.use_cache)
    out = retrieve_detailed(req, p, version_ids=vids, use_cache=body.use_cache)
    return {"plan": p.model_dump(mode="json"), "retrieval_key": out.key, "cached": out.cached,
            "evidence": [i.model_dump(mode="json") for i in out.items], "trace": out.trace}


@router.post("/requirements/{requirement_id}/adjudicate")
def adjudicate_requirement(requirement_id: str, body: AdjudicateBody | None = None) -> dict:
    """Preview of plan -> retrieve -> adjudicate (-> investigate). Nothing is persisted (package R does that)."""
    from eidos.copilot.adjudication import adjudicate_detailed
    from eidos.copilot.investigate import investigate_detailed
    from eidos.copilot.planner import plan
    from eidos.copilot.retrieval import retrieve_detailed

    body = body or AdjudicateBody()
    req = _req(requirement_id)
    vids = _versions(req, body.version_ids)
    p = plan(req, use_cache=body.use_cache)
    r = retrieve_detailed(req, p, version_ids=vids, use_cache=body.use_cache)
    adj = adjudicate_detailed(req, p, r.items)
    result, inv = adj.result, None
    if body.investigate and result.insufficient:
        inv = investigate_detailed(req, p, result, evidence=r.items)
        result = inv.result
    return {"plan": p.model_dump(mode="json"), "retrieval_key": r.key, "retrieval_cached": r.cached,
            "adjudication": result.model_dump(mode="json"),
            "rejected_evidence": [i.model_dump(mode="json") for i in adj.rejected],
            "rejected_candidates": adj.rejected_candidates, "llm": adj.llm,
            "investigation": ({"calls": inv.calls, "skipped": inv.skipped, "errors": inv.errors,
                               "observations": [o.model_dump(mode="json") for o in inv.observations]}
                              if inv is not None else None)}


@router.get("/plans/{key}")
def get_plan(key: str) -> dict:
    from eidos.copilot.caches import plan_row

    row = plan_row(key)
    if row is None:
        raise HTTPException(404, "plan not found")
    return row


@router.get("/retrievals/{key}")
def get_retrieval(key: str) -> dict:
    from eidos.copilot.caches import retrieval_row

    row = retrieval_row(key)
    if row is None:
        raise HTTPException(404, "retrieval not found")
    return row


__all__ = ["router"]
