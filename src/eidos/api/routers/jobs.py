"""Background jobs (eidos.ui_data.jobs metadata under data/logs): list, detail with log tail, cancel."""

from __future__ import annotations

from fastapi import APIRouter, Query

from eidos.api.common import all_jobs, cancel_job, job_out, load_job, uid, version_jobs

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("")
def list_jobs(version_id: str | None = Query(None), limit: int = Query(50, ge=1, le=500)) -> list[dict]:
    rows = version_jobs(uid(version_id, "version id"), limit) if version_id else all_jobs(limit)
    return [job_out(m) for m in rows]


@router.get("/{job_id}")
def get_job(job_id: str) -> dict:
    return job_out(load_job(job_id))


@router.post("/{job_id}/cancel")
def cancel(job_id: str) -> dict:
    return {"ok": cancel_job(job_id)}
