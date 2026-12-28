"""The run worker: `eidos run-worker RUN_ID --attempt N`, started detached by eidos.runs.service.launch_worker.

It sets EIDOS_RUN_ID (the registry then reads the run's config snapshot), claims the run (queued -> running),
runs the remaining stages through eidos.pipeline.runner (which checkpoints, heartbeats and records progress)
and always leaves the run in a final state: completed, failed, paused or killed.

SIGTERM (a kill) sets a flag that the next checkpoint turns into RunInterrupt('kill'); the API escalates to
SIGKILL on the process group after a grace period if the worker does not reach one in time.
"""

from __future__ import annotations

import importlib
import logging
import os
import signal
import traceback

log = logging.getLogger("eidos.runs.worker")


def _import_extra_stages() -> None:
    """Modules named in EIDOS_RUN_EXTRA_STAGES (comma-separated) are imported so their @stage registers
    (used by tests for synthetic stages)."""
    for mod in (os.environ.get("EIDOS_RUN_EXTRA_STAGES") or "").split(","):
        if mod.strip():
            importlib.import_module(mod.strip())


def main(run_id: str, attempt: int = 1) -> int:
    os.environ["EIDOS_RUN_ID"] = str(run_id)
    from eidos.pipeline.runner import parse_pages, run_pipeline
    from eidos.pipeline.stages import RunInterrupt, request_terminate
    from eidos.runs import service, snapshot

    snapshot.clear_cache()
    _import_extra_stages()

    def _on_term(signum, frame):
        log.warning("SIGTERM: stopping at the next checkpoint")
        request_terminate()

    signal.signal(signal.SIGTERM, _on_term)

    info = service.claim(run_id, attempt)
    if info is None:
        log.info("run %s attempt %s: nothing to do (run moved on)", run_id, attempt)
        return 0
    log.info("run %s attempt %s: stages=%s pages=%s force=%s", run_id, attempt, info["stages"], info["pages"],
             info["force"])
    try:
        run_pipeline(info["version_id"], info["stages"] or None, parse_pages(info["pages"]), force=info["force"],
                     workers=int(info["workers"] or 4), run_id=run_id)
    except RunInterrupt as ri:  # interrupted outside the runner's own handling (e.g. during setup)
        service.finish_run(run_id, attempt, "paused" if ri.request == "pause" else "killed",
                           detail={"request": ri.request})
        return 0
    except BaseException as e:
        log.exception("run %s failed", run_id)
        service.finish_run(run_id, attempt, "failed",
                           error={"error": "worker error", "detail": repr(e)[:500],
                                  "trace": traceback.format_exc()[-3000:]})
        return 1
    # the runner always finalises; this is a safety net for an unexpected early return
    service.finish_run(run_id, attempt, "failed", error={"error": "worker ended without a final state"})
    return 0
