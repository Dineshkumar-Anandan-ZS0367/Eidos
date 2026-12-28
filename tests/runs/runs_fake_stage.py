"""A slow synthetic stage, registered ONLY in the runs tests (the test process imports it; workers import it
through EIDOS_RUN_EXTRA_STAGES). It sleeps per page inside page_job (so pause / kill hit its checkpoints),
skips pages already done, and appends one JSON line per finished page to EIDOS_TEST_RUNS_CALLS together with
the provider model / profile marker it read from the registry (to check the run's config snapshot)."""

from __future__ import annotations

import json
import os
import signal
import time

from eidos.pipeline.stages import StageContext, StageResult, stage

STAGE = "slow_pages"
ORDER = 35


@stage(STAGE, order=ORDER, label="Slow synthetic pages (tests)")
def slow_pages(ctx: StageContext) -> StageResult:
    from eidos.registry import get_profile, get_provider

    if os.environ.get("EIDOS_TEST_IGNORE_TERM") == "1":  # force the SIGKILL escalation path
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    delay = float(os.environ.get("EIDOS_TEST_SLOW_S") or 0.2)
    calls = os.environ.get("EIDOS_TEST_RUNS_CALLS")
    prov = get_provider("default_vlm")
    info = {"marker": (get_profile("generic") or {}).get("runs_test_marker"),
            "model": getattr(prov, "model_name", None), "run_id": os.environ.get("EIDOS_RUN_ID")}
    done = skipped = 0
    for page in ctx.pages():
        if not ctx.force and (page.stage_status or {}).get(STAGE) == "done":
            skipped += 1
            continue
        with ctx.page_job(page):
            time.sleep(delay)
            if calls:
                with open(calls, "a") as f:
                    f.write(json.dumps({"version_id": str(ctx.document_version_id), "page": page.page_number,
                                        **info}) + "\n")
        done += 1
    return StageResult(ok=True, counts={"pages": done, "skipped": skipped})
