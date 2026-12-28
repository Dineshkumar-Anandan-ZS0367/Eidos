"""Runs stages in order for one document version. Each stage is independently re-runnable."""

from __future__ import annotations

import logging
import time
import uuid

from eidos.db.models import DocumentVersion
from eidos.db.session import session_scope
from eidos.pipeline.stages import (
    RunInterrupt,
    StageContext,
    StageResult,
    mark_version_stage,
    registered_stages,
)

log = logging.getLogger("eidos.runner")


def parse_pages(spec: str | None) -> list[int] | None:
    """'1-200,1001-1050,7' -> sorted page list; None/'' -> all."""
    if not spec:
        return None
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        elif part:
            out.add(int(part))
    return sorted(out)


def _mark_downstream_stale(version_id: uuid.UUID, d, all_defs, ran: set[str]) -> None:
    """A forced re-run changes this stage's outputs, so later stages that were already run on this version
    (and are not part of the current run) are flagged stale: their cross-stage edges may point at outputs
    that changed. `eidos status` shows it; re-running the stage clears the flag."""
    with session_scope() as s:
        v = s.get(DocumentVersion, version_id)
        st = dict(v.stage_status or {})
        for later in all_defs:
            if later.order > d.order and later.name not in ran and isinstance(st.get(later.name), dict):
                st[later.name] = {**st[later.name], "stale": True, "stale_because": d.name}
        v.stage_status = st


def run_pipeline(version_id: uuid.UUID, stages: list[str] | None = None, pages: list[int] | None = None,
                 force: bool = False, workers: int = 4, options: dict | None = None,
                 run_id: uuid.UUID | str | None = None) -> dict[str, StageResult]:
    """Run the stages in order. With `run_id` (a background run, eidos.runs) the runner also:
    - skips the run's completed_stages (resume),
    - checkpoints before each stage (pause / kill -> RunInterrupt; page_job checkpoints before each page),
    - keeps current_stage, completed_stages, progress, events and a heartbeat up to date,
    - ends the run: completed, failed (a stage failed), paused or killed."""
    defs = all_defs = registered_stages()
    if stages:
        unknown = set(stages) - {d.name for d in defs}
        if unknown:
            raise ValueError(f"unknown stages: {sorted(unknown)}; available: {[d.name for d in defs]}")
        defs = [d for d in defs if d.name in stages]
    else:  # the default run is the processing pipeline; background add-ons run only when named
        defs = [d for d in defs if not d.background]
    only_background = bool(defs) and all(d.background for d in defs)
    tracker = None
    if run_id is not None:
        from eidos.runs.tracker import RunTracker

        tracker = RunTracker(run_id, pages=pages, force=force)
        tracker.start([d.name for d in defs])
    results: dict[str, StageResult] = {}
    current: str | None = None
    failed_stage: str | None = None
    try:
        for d in defs:
            if tracker is not None and d.name in tracker.completed:
                tracker.stage_skipped(d.name)
                continue
            ctx = StageContext(version_id, d.name, pages, force, workers, options=options or {}, run_id=run_id)
            ctx.checkpoint()
            current = d.name
            if not d.background:  # background add-ons keep the document's status (it stays usable in chat)
                with session_scope() as s:
                    v = s.get(DocumentVersion, version_id)
                    v.status = d.name
            if tracker is not None:
                tracker.stage_started(d.name)
            t = time.time()
            log.info("stage %s (%s) start", d.name, d.label)
            try:
                res = d.fn(ctx)
            except Exception as e:  # stage-level failure: record and stop (later stages depend on it)
                log.exception("stage %s failed", d.name)
                res = StageResult(ok=False, message=repr(e))
            res.counts.setdefault("seconds", round(time.time() - t, 2))
            mark_version_stage(version_id, d.name, res)
            if force and res.ok:
                _mark_downstream_stale(version_id, d, all_defs, ran={x.name for x in defs})
            results[d.name] = res
            if tracker is not None:
                tracker.stage_finished(d.name, res)
            current = None
            log.info("stage %s done ok=%s counts=%s", d.name, res.ok, res.counts)
            if not res.ok:
                failed_stage = d.name
                if not d.background:
                    with session_scope() as s:
                        s.get(DocumentVersion, version_id).status = "failed"
                break
        else:
            with session_scope() as s:
                v = s.get(DocumentVersion, version_id)
                bg = {x.name for x in all_defs if x.background}
                any_failed = any(r.failed_pages for n, r in results.items() if n not in bg)
                if tracker is not None:  # stages finished by earlier attempts of the run count too
                    ss = v.stage_status or {}
                    any_failed = any_failed or any(isinstance(ss.get(n), dict) and ss[n].get("failed_pages")
                                                   for n in tracker.completed if n not in bg)
                if not only_background:  # an add-on run leaves the processed status alone
                    v.status = "needs_review" if any_failed else "ready"
        if tracker is not None:
            tracker.finished(failed_stage, results[failed_stage].message if failed_stage else "")
    except RunInterrupt as ri:
        if tracker is None:
            raise
        log.info("run %s interrupted (%s) at stage %s", run_id, ri.request, current)
        tracker.interrupted(ri.request, current)
    finally:
        if tracker is not None:
            tracker.stop()
    return results
