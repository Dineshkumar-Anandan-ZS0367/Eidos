"""Run bookkeeping used by eidos.pipeline.runner when it executes a run (run_id given): heartbeat thread,
current_stage, completed_stages, progress and events. Every write is guarded by the run's attempt: a worker
whose attempt is no longer current stops at its next checkpoint (request_terminate)."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import UTC, datetime

from sqlalchemy import text, update

from eidos.db.models import PipelineRun
from eidos.db.session import session_scope
from eidos.pipeline.stages import StageResult, request_terminate
from eidos.runs import service

log = logging.getLogger("eidos.runs.tracker")

_COUNTS_SQL = """
WITH j AS (
    SELECT DISTINCT ON (page_id) page_id, status FROM processing_jobs
    WHERE document_version_id = :v AND stage = :stage AND page_id IS NOT NULL AND created_at >= :since
    ORDER BY page_id, created_at DESC)
SELECT count(*) FILTER (WHERE st = 'done') AS done, count(*) FILTER (WHERE st = 'failed') AS failed,
       count(*) AS total
FROM (SELECT coalesce(j.status, CASE WHEN :force THEN NULL ELSE p.stage_status ->> :stage END) AS st
      FROM pages p LEFT JOIN j ON j.page_id = p.id
      WHERE p.document_version_id = :v {page_filter}) x
"""


def stage_counts(version_id, stage: str, since: datetime, force: bool, pages: list[int] | None) -> dict:
    """Pages of the run's scope done / failed in this stage: the latest job since the run was created, else
    (not forced) the page's stage_status, which covers pages skipped because they were already done."""
    sql = _COUNTS_SQL.format(page_filter="AND p.page_number = ANY(:nums)" if pages else "")
    params = {"v": version_id, "stage": stage, "since": since, "force": bool(force)}
    if pages:
        params["nums"] = list(pages)
    with session_scope() as s:
        r = s.execute(text(sql), params).mappings().first()
    return {"done": int(r["done"] or 0), "failed": int(r["failed"] or 0), "total": int(r["total"] or 0)}


class RunTracker:
    def __init__(self, run_id, pages: list[int] | None = None, force: bool = False):
        self.run_id = uuid.UUID(str(run_id))
        self.pages = pages
        self.force = force
        with session_scope() as s:
            run = s.get(PipelineRun, self.run_id)
            if run is None:
                raise service.RunNotFound(f"run {run_id} not found")
            self.attempt = int(run.attempt or 1)
            self.version_id = run.document_version_id
            self.created_at = run.created_at
            self.completed: list[str] = list(run.completed_stages or [])
            self.progress: dict = dict(run.progress or {})
        self.current: str | None = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stage_names: list[str] = []

    # ------------------------------------------------------------------------------------ writes
    def _write(self, **values) -> bool:
        """UPDATE guarded by attempt; a stale worker is told to stop."""
        with session_scope() as s:
            res = s.execute(update(PipelineRun).where(PipelineRun.id == self.run_id,
                                                      PipelineRun.attempt == self.attempt).values(**values))
            ok = bool(res.rowcount)
        if not ok:
            log.warning("run %s: attempt %s is no longer current; stopping", self.run_id, self.attempt)
            request_terminate()
        return ok

    def _event(self, event: str, stage: str | None = None, detail: dict | None = None) -> None:
        with session_scope() as s:
            service.add_event(s, self.run_id, event, stage, {"attempt": self.attempt, **(detail or {})})

    def _pct(self) -> int:
        n = len(self.stage_names) or 1
        frac = 0.0
        if self.current and self.current not in self.completed:
            e = (self.progress.get("stages") or {}).get(self.current) or {}
            if e.get("total"):
                frac = min(1.0, (int(e.get("done") or 0) + int(e.get("failed") or 0)) / int(e["total"]))
        done = len([n for n in self.stage_names if n in self.completed])
        return min(100, round(100 * (done + frac) / n))

    def _set_stage(self, name: str, state: str | None = None, counts: bool = True) -> None:
        st = dict(self.progress.get("stages") or {})
        e = dict(st.get(name) or {"done": 0, "failed": 0, "total": 0, "state": "pending"})
        if counts:
            try:
                e.update(stage_counts(self.version_id, name, self.created_at, self.force, self.pages))
            except Exception as ex:  # noqa: BLE001 - progress is best effort
                log.debug("progress counts failed: %s", ex)
        if state:
            e["state"] = state
        st[name] = e
        self.progress = {**self.progress, "stages": st}
        self.progress["pct"] = self._pct()

    # ------------------------------------------------------------------------------------ lifecycle
    def start(self, stage_names: list[str]) -> None:
        self.stage_names = list(stage_names)
        base = service.initial_progress(self.stage_names, self.completed)
        old = self.progress.get("stages") or {}
        for n, e in base["stages"].items():
            if n in old and n not in self.completed:
                e.update({k: old[n].get(k, 0) for k in ("done", "failed", "total")})
                e["state"] = "pending"
            elif n in old:
                e.update({k: old[n].get(k, 0) for k in ("done", "failed", "total")})
        self.progress = base
        self.progress["pct"] = self._pct()
        self._write(progress=self.progress, heartbeat_at=datetime.now(UTC))
        self._thread = threading.Thread(target=self._loop, name=f"run-heartbeat-{self.run_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        interval = max(0.2, service.heartbeat_s())
        while not self._stop.wait(interval):
            try:
                self.beat()
            except Exception as e:  # noqa: BLE001 - a missed beat must not kill the worker
                log.warning("heartbeat failed: %s", e)

    def beat(self) -> None:
        with self._lock:
            if self.current:
                self._set_stage(self.current)
            self._write(heartbeat_at=datetime.now(UTC), progress=self.progress)

    # ------------------------------------------------------------------------------------ stages
    def stage_skipped(self, name: str) -> None:
        self._event("stage_skipped", name, {"reason": "completed in an earlier attempt"})

    def stage_started(self, name: str) -> None:
        with self._lock:
            self.current = name
            self._set_stage(name, "running")
            self._write(current_stage=name, progress=self.progress, heartbeat_at=datetime.now(UTC))
        self._event("stage_started", name)

    def stage_finished(self, name: str, res: StageResult) -> None:
        with self._lock:
            if res.ok and name not in self.completed:
                self.completed.append(name)
            self._set_stage(name, "done" if res.ok else "failed")
            self.current = None
            self._write(completed_stages=list(self.completed), progress=self.progress,
                        heartbeat_at=datetime.now(UTC))
        counts = {k: v for k, v in (res.counts or {}).items() if isinstance(v, (int, float, str, bool))}
        self._event("stage_finished", name, {"ok": res.ok, "counts": counts,
                                             "failed_pages": len(res.failed_pages or []),
                                             "message": (res.message or "")[:500]})

    # ------------------------------------------------------------------------------------ outcomes
    def interrupted(self, request: str, stage: str | None) -> str | None:
        """RunInterrupt caught by the runner: pause -> paused (the stage stays not completed; pages done inside
        it stay done), kill -> killed."""
        with self._lock:
            if stage:
                self._set_stage(stage, "paused" if request == "pause" else "killed")
            self.current = None
            self._write(progress=self.progress, current_stage=stage)
        return service.finish_run(self.run_id, self.attempt, "paused" if request == "pause" else "killed",
                                  stage=stage, detail={"request": request, "attempt": self.attempt})

    def finished(self, failed_stage: str | None, message: str = "") -> str | None:
        with self._lock:
            self._write(progress=self.progress)
        if failed_stage:
            return service.finish_run(self.run_id, self.attempt, "failed", stage=failed_stage,
                                      error={"error": "stage failed", "stage": failed_stage,
                                             "message": message[:1000]})
        return service.finish_run(self.run_id, self.attempt, "completed")
