"""Usage dashboard (read-only): AI usage, chat analytics, retrieval, agent consumption, pipeline processing.
Contract: docs/USAGE_CONTRACTS.md. Dates are YYYY-MM-DD (UTC, `to` inclusive); default = the last 30 days."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from eidos.api.common import uid
from eidos.usage import report

router = APIRouter(prefix="/api/usage", tags=["usage"])

From = Annotated[str | None, Query(alias="from", description="first day, YYYY-MM-DD (UTC)")]
To = Annotated[str | None, Query(alias="to", description="last day (inclusive), YYYY-MM-DD (UTC)")]


def _range(date_from: str | None, date_to: str | None, version_id: str | None) -> report.Range:
    try:
        return report.make_range(date_from, date_to, uid(version_id, "version id") if version_id else None)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/summary")
def usage_summary(date_from: From = None, date_to: To = None, version_id: str | None = None) -> dict:
    """Every dashboard section in one call; a section that fails carries {"error"} instead of its data."""
    return report.summary(_range(date_from, date_to, version_id))


@router.get("/timeseries")
def usage_timeseries(metric: str = "questions", date_from: From = None, date_to: To = None,
                     version_id: str | None = None, bucket: Literal["day", "hour"] = "day") -> dict:
    rng = _range(date_from, date_to, version_id)
    try:
        return report.timeseries(metric, rng, bucket)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/metrics")
def usage_metrics() -> dict:
    """The time-series metrics the dashboard can ask for."""
    return {"metrics": [{"key": k, "label": v} for k, v in report.METRICS.items()]}
