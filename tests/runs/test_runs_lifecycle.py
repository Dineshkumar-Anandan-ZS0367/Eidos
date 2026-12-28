"""Real worker subprocesses: create -> running -> completed; pause mid-stage -> resume; kill mid-run -> resume."""

from __future__ import annotations

import os
import signal
import stat
import uuid
from collections import Counter

from sqlalchemy import text

from eidos.db.session import session_scope


def _events(run: dict) -> list[str]:
    return [e["event"] for e in run["events"]]


def _running_jobs(vid: str) -> int:
    with session_scope() as s:
        return int(s.execute(text("SELECT count(*) FROM processing_jobs WHERE document_version_id = :v "
                                  "AND status = 'running'"), {"v": vid}).scalar())


def _source_mode(vid: str) -> int:
    from eidos.storage import get_storage

    with session_scope() as s:
        uri = s.execute(text("SELECT source_uri FROM document_versions WHERE id = :v"), {"v": vid}).scalar()
    return stat.S_IMODE(os.stat(get_storage().local_path(uri)).st_mode)


def test_create_runs_to_completion(version, h):
    from eidos.runs import proc, service

    vid = version(4)
    run = service.create_run(vid, stages=h.RUN_STAGES)
    assert run["state"] in ("queued", "running") and run["attempt"] == 1 and run["stages"] == h.RUN_STAGES
    assert run["frozen_at"] and run["can"]["pause"] and run["can"]["kill"] and not run["can"]["resume"]
    done = h.wait_state(run["id"], {"completed", "failed"})
    assert done["state"] == "completed", done.get("error") or done.get("log_tail")
    assert done["completed_stages"] == h.RUN_STAGES and done["current_stage"] is None
    assert done["progress"]["pct"] == 100
    assert all(s["state"] == "done" for s in done["progress"]["stages"].values())
    assert done["progress"]["stages"]["slow_pages"] == {"label": "Slow synthetic pages (tests)", "state": "done",
                                                        "done": 4, "failed": 0, "total": 4}
    ev = _events(done)
    for e in ("queued", "frozen", "worker_launched", "started", "stage_started", "stage_finished", "completed"):
        assert e in ev, ev
    assert ev.count("stage_started") == 4 and done["finished_at"] and done["can"] == {
        "pause": False, "resume": False, "kill": False}
    assert done["log_tail"] and any("run-worker" in x for x in done["log_tail"])
    # frozen: version stamped by this run, source read-only, heartbeat recorded, worker process gone
    with session_scope() as s:
        fr, frun, status = s.execute(text("SELECT frozen_at, frozen_run_id, status FROM document_versions "
                                          "WHERE id = :v"), {"v": vid}).one()
    assert fr is not None and str(frun) == run["id"] and status == "ready"
    assert _source_mode(vid) == 0o444
    assert done["heartbeat_at"] is not None
    h.wait_for(lambda: not proc.group_alive(h.pgid(run)), 10, what="worker exit")
    assert Counter(c["page"] for c in h.calls(vid)) == {1: 1, 2: 1, 3: 1, 4: 1}
    assert {c["run_id"] for c in h.calls(vid)} == {run["id"]}
    # a second run on the same (completed) version is allowed; the first freeze is kept
    again = service.create_run(vid, stages=["slow_pages"])
    h.wait_state(again["id"], "completed")
    with session_scope() as s:
        assert str(s.execute(text("SELECT frozen_run_id FROM document_versions WHERE id = :v"),
                             {"v": vid}).scalar()) == run["id"]
    assert len(h.calls(vid)) == 4  # all pages were already done: nothing redone


def test_pause_mid_stage_then_resume(version, h):
    from eidos.runs import proc, service

    vid = version(6)
    os.environ["EIDOS_TEST_SLOW_S"] = "0.5"
    run = service.create_run(vid, stages=h.RUN_STAGES)
    h.wait_for(lambda: h.page_status_counts(vid, "slow_pages")["done"] >= 2, 60, what="2 slow pages done")
    paused_req = service.pause(run["id"])
    assert paused_req["state"] in ("pausing", "paused") and paused_req["control_request"] in ("pause", None)
    assert not paused_req["can"]["pause"]
    p = h.wait_state(run["id"], "paused", 30)
    assert p["control_request"] is None and p["paused_at"] and p["can"] == {
        "pause": False, "resume": True, "kill": True}
    assert p["completed_stages"] == h.FAST_STAGES  # the interrupted stage is not completed
    assert p["progress"]["stages"]["slow_pages"]["state"] == "paused"
    h.wait_for(lambda: not proc.group_alive(h.pgid(run)), 10, what="paused worker exit")
    done_before = h.page_status_counts(vid, "slow_pages")["done"]
    assert 2 <= done_before < 6, done_before
    assert _running_jobs(vid) == 0
    with session_scope() as s:
        assert s.execute(text("SELECT status FROM document_versions WHERE id = :v"), {"v": vid}).scalar() == "paused"
    assert {"pause_requested", "paused"} <= set(_events(service.get_run(run["id"])))
    with session_scope() as s:
        mark = s.execute(text("SELECT now()")).scalar()

    os.environ["EIDOS_TEST_SLOW_S"] = "0.05"
    r2 = service.resume(run["id"])
    assert r2["attempt"] == 2 and r2["state"] in ("queued", "running")
    done = h.wait_state(run["id"], {"completed", "failed"})
    assert done["state"] == "completed", done.get("error")
    assert done["completed_stages"] == h.RUN_STAGES
    # no page was done twice; the completed stages were skipped (no new jobs for them)
    assert Counter(c["page"] for c in h.calls(vid)) == {n: 1 for n in range(1, 7)}
    with session_scope() as s:
        redone = s.execute(text("SELECT count(*) FROM processing_jobs WHERE document_version_id = :v "
                                "AND stage IN ('register_pages', 'render', 'triage') AND created_at >= :t"),
                           {"v": vid, "t": mark}).scalar()
    assert redone == 0
    ev = service.get_run(run["id"])["events"]
    skipped = [e["stage"] for e in ev if e["event"] == "stage_skipped"]
    assert skipped == h.FAST_STAGES
    assert any(e["event"] == "resumed" and e["detail"]["attempt"] == 2 for e in ev)


def test_kill_mid_run_escalates_then_resume(version, h):
    from eidos.runs import proc, service

    vid = version(4)
    os.environ["EIDOS_TEST_SLOW_S"] = "30"  # a page that never finishes in time ...
    os.environ["EIDOS_TEST_IGNORE_TERM"] = "1"  # ... and a worker that ignores SIGTERM -> SIGKILL
    run = service.create_run(vid, stages=h.RUN_STAGES)
    h.wait_for(lambda: _running_jobs(vid) >= 1, 60, what="a slow page in progress")
    pgid = h.pgid(run)
    assert proc.group_alive(pgid)
    k = service.kill(run["id"], grace=1.0)
    assert k["state"] == "killed" and k["finished_at"] and k["can"] == {"pause": False, "resume": True,
                                                                         "kill": False}
    assert not proc.group_alive(pgid)
    assert _running_jobs(vid) == 0
    with session_scope() as s:
        errs = s.execute(text("SELECT error_details FROM processing_jobs WHERE document_version_id = :v "
                              "AND stage = 'slow_pages' AND status = 'failed'"), {"v": vid}).scalars().all()
        vstatus = s.execute(text("SELECT status FROM document_versions WHERE id = :v"), {"v": vid}).scalar()
    assert {"error": "killed"} in errs and vstatus == "killed"
    ev = service.get_run(run["id"])["events"]
    killed = next(e for e in ev if e["event"] == "killed")
    assert killed["detail"]["sigterm"] and killed["detail"]["sigkill"] and killed["detail"]["gone"]
    assert "kill_requested" in [e["event"] for e in ev]

    os.environ["EIDOS_TEST_SLOW_S"] = "0.05"
    os.environ.pop("EIDOS_TEST_IGNORE_TERM")
    r2 = service.resume(run["id"])
    assert r2["attempt"] == 2
    done = h.wait_state(run["id"], {"completed", "failed"})
    assert done["state"] == "completed", done.get("error")
    assert Counter(c["page"] for c in h.calls(vid)) == {n: 1 for n in range(1, 5)}
    assert _running_jobs(vid) == 0


def test_kill_graceful_sigterm(version, h):
    """A worker that honours SIGTERM stops at its next checkpoint and records killed itself."""
    from eidos.runs import proc, service

    vid = version(5)
    os.environ["EIDOS_TEST_SLOW_S"] = "0.4"
    run = service.create_run(vid, stages=h.RUN_STAGES)
    h.wait_for(lambda: h.page_status_counts(vid, "slow_pages")["done"] >= 1, 60, what="a slow page done")
    pgid = h.pgid(run)
    k = service.kill(run["id"], grace=10.0)
    assert k["state"] == "killed" and not proc.group_alive(pgid)
    killed = next(e for e in service.get_run(run["id"])["events"] if e["event"] == "killed")
    assert not killed["detail"].get("sigkill")  # no escalation was needed
    assert _running_jobs(vid) == 0
    assert 1 <= h.page_status_counts(vid, "slow_pages")["done"] < 5


def test_worker_of_a_stale_attempt_does_nothing(version, h):
    """A worker started for attempt 1 after the run moved to attempt 2 exits without touching it."""
    from eidos.runs import service, worker

    vid = version(2)
    run = service.create_run(vid, stages=h.FAST_STAGES, launch=False)
    service.pause(run["id"])  # queued -> paused directly
    with session_scope() as s:
        s.execute(text("UPDATE pipeline_runs SET attempt = 2, state = 'queued' WHERE id = :r"),
                  {"r": uuid.UUID(run["id"])})
    prev = signal.getsignal(signal.SIGTERM)
    try:
        assert worker.main(run["id"], 1) == 0
    finally:
        os.environ.pop("EIDOS_RUN_ID", None)
        signal.signal(signal.SIGTERM, prev)
    r = service.get_run(run["id"])
    assert r["state"] == "queued" and "worker_skipped" in _events(r)
