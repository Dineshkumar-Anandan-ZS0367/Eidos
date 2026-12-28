"""CopilotRun: thread workers (pause / resume / kill, resume skips answered, force, reviewed answers protected, one
open run per workbook) and a real detached worker process (fake Q functions through EIDOS_COPILOT_HOOKS)."""

from __future__ import annotations

import os
from collections import Counter

import cop_r_fakes
import pytest

from eidos.copilot import answers, runner


def _reqs(h, wid: str, n: int) -> list[str]:
    return [h.make_req(wid, "General Civil", 20 + i, f"D{20 + i}", f"Item {i}", "Nos", "ADMIN BLDG")
            for i in range(n)]


def _wait_state(h, run_id: str, states, timeout: float = 30.0) -> dict:
    states = {states} if isinstance(states, str) else set(states)

    def _chk():
        r = runner.get_run(run_id)
        return r if r["state"] in states else None

    return h.wait_for(_chk, timeout=timeout, what=f"run in {states}")


def test_run_completes_with_progress_and_events(workbook, h):
    wid = workbook()
    reqs = _reqs(h, wid, 5)
    h.make_req(wid, "General Civil", 7, "E7", "Existing", "MT", "WARE HOUSE", status="skipped_existing",
               existing={"formula": "=1+2", "kind": "formula"})
    h.make_req(wid, "General Civil", 9, "D9", "Earth work BOOM", "Cum", "ADMIN BLDG")
    run = runner.start_run(wid, {"concurrency": 3})
    done = _wait_state(h, run["id"], "completed")
    p = done["progress"]
    assert p["total"] == 6 and p["done"] == 6 and p["failed"] == 1 and p["skipped"] == 1 and p["pct"] == 100
    assert p["by_status"] == {"supported": 5, "needs_review": 1}
    kinds = [e["kind"] for e in done["events"]]
    assert kinds[:2] == ["queued", "worker_launched"] and "started" in kinds and kinds[-1] == "completed"
    assert "requirement_failed" in kinds
    assert {r["requirement_id"] for r in answers.list_answers(wid, status="supported")} == set(reqs)
    assert answers.status_counts(wid)["by_status"]["skipped_existing"] == 1
    assert done["can"] == {"pause": False, "resume": False, "kill": False}


def test_pause_resume_skips_answered(workbook, h, monkeypatch):
    monkeypatch.setenv("EIDOS_COP_R_SLOW_S", "0.15")
    wid = workbook()
    reqs = _reqs(h, wid, 8)
    run = runner.start_run(wid, {"concurrency": 1})
    h.wait_for(lambda: len(cop_r_fakes.calls("retrieve")) >= 2, what="two requirements")
    paused = runner.pause(run["id"])
    assert paused["state"] in ("pausing", "paused")
    paused = _wait_state(h, run["id"], "paused")
    done_at_pause = paused["progress"]["done"]
    assert 0 < done_at_pause < 8
    with pytest.raises(runner.RunConflict):
        runner.start_run(wid, {})  # one open run per workbook (paused counts)
    resumed = runner.resume(run["id"])
    assert resumed["attempt"] == 2
    final = _wait_state(h, run["id"], "completed")
    assert final["progress"]["done"] == 8
    per_req = Counter(c["req"] for c in cop_r_fakes.calls("retrieve"))
    assert set(per_req) == set(reqs) and max(per_req.values()) == 1  # nothing answered twice
    kinds = [e["kind"] for e in final["events"]]
    assert "pause_requested" in kinds and "paused" in kinds and "resumed" in kinds


def test_kill_then_resume(workbook, h, monkeypatch):
    monkeypatch.setenv("EIDOS_COP_R_SLOW_S", "0.2")
    wid = workbook()
    _reqs(h, wid, 6)
    run = runner.start_run(wid, {"concurrency": 1})
    h.wait_for(lambda: len(cop_r_fakes.calls("retrieve")) >= 1, what="first requirement")
    killed = runner.kill(run["id"], grace=5)
    assert killed["state"] == "killed" and killed["can"]["resume"] is True
    n = len(cop_r_fakes.calls("retrieve"))
    assert n < 6
    monkeypatch.setenv("EIDOS_COP_R_SLOW_S", "0")
    runner.resume(run["id"])
    final = _wait_state(h, run["id"], "completed")
    assert final["progress"]["done"] == 6
    assert len(cop_r_fakes.calls("retrieve")) == 6 or len(cop_r_fakes.calls("retrieve")) == n + (6 - n)


def test_rerun_skips_done_force_redoes_but_keeps_reviewed(workbook, h):
    wid = workbook()
    reqs = _reqs(h, wid, 3)
    r1 = runner.start_run(wid, {})
    _wait_state(h, r1["id"], "completed")
    assert len(cop_r_fakes.calls("retrieve")) == 3
    r2 = runner.start_run(wid, {})
    f2 = _wait_state(h, r2["id"], "completed")
    assert len(cop_r_fakes.calls("retrieve")) == 3 and f2["progress"]["done"] == 3
    approved = next(a for a in answers.list_answers(wid) if a["requirement_id"] == reqs[0])
    answers.approve(approved["id"], actor="eng")
    r3 = runner.start_run(wid, {"force": True})
    _wait_state(h, r3["id"], "completed")
    per_req = Counter(c["req"] for c in cop_r_fakes.calls("retrieve"))
    assert per_req[reqs[0]] == 1 and per_req[reqs[1]] == 2 and per_req[reqs[2]] == 2
    assert {a["requirement_id"]: a["status"] for a in answers.list_answers(wid)}[reqs[0]] == "approved"


def test_start_run_guards(workbook, h):
    wid = workbook()
    with pytest.raises(runner.RunConflict):
        runner.start_run(wid, {})  # no requirements yet
    with pytest.raises(runner.RunNotFound):
        runner.start_run("00000000-0000-0000-0000-000000000000", {})
    with pytest.raises(runner.RunInvalid):
        runner.start_run(wid, {"version_ids": ["not-a-uuid"]})
    h.make_req(wid, "General Civil", 5, "D5", "PCC", "Cum", "ADMIN BLDG")
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("UPDATE copilot_workbooks SET evidence_version_ids = '[]' WHERE id = :w"), {"w": wid})
    with pytest.raises(runner.RunConflict, match="evidence documents"):
        runner.start_run(wid, {})


def test_worker_process_with_fake_hooks(workbook, h, monkeypatch):
    monkeypatch.setenv("EIDOS_COPILOT_HOOKS", "cop_r_fakes")
    wid = workbook()
    reqs = _reqs(h, wid, 3)
    run = runner.start_run(wid, {"concurrency": 2}, launch="process")
    assert run["launch"] == "process" and run["job_id"]
    final = _wait_state(h, run["id"], {"completed", "failed"}, timeout=90)
    assert final["state"] == "completed", runner.get_run(run["id"], log_tail=True)
    pids = {c["pid"] for c in cop_r_fakes.calls("retrieve")}
    assert pids and os.getpid() not in pids  # answered in the worker process
    assert {a["requirement_id"] for a in answers.list_answers(wid)} == set(reqs)


def test_worker_process_kill(workbook, h, monkeypatch):
    monkeypatch.setenv("EIDOS_COPILOT_HOOKS", "cop_r_fakes")
    monkeypatch.setenv("EIDOS_COP_R_SLOW_S", "1.0")
    wid = workbook()
    _reqs(h, wid, 6)
    run = runner.start_run(wid, {"concurrency": 1}, launch="process")
    _wait_state(h, run["id"], "running", timeout=60)
    killed = runner.kill(run["id"], grace=5)
    assert killed["state"] == "killed"
    assert killed["progress"].get("done", 0) < 6


def test_not_found_is_retried_without_force_but_found_values_are_kept(workbook, h):
    wid = workbook()
    found = h.make_req(wid, "General Civil", 5, "D5", "PCC 1:4:8", "Cum", "ADMIN BLDG")
    missing = h.make_req(wid, "General Civil", 6, "D6", "MISSING ITEM", "Cum", "ADMIN BLDG")
    r1 = runner.start_run(wid, {})
    _wait_state(h, r1["id"], "completed")
    r2 = runner.start_run(wid, {})
    _wait_state(h, r2["id"], "completed")
    per_req = Counter(c["req"] for c in cop_r_fakes.calls("retrieve"))
    assert per_req[found] == 1 and per_req[missing] == 2  # absence is looked for again, a found value is kept
    r3 = runner.start_run(wid, {"retry_not_found": False})
    _wait_state(h, r3["id"], "completed")
    assert Counter(c["req"] for c in cop_r_fakes.calls("retrieve"))[missing] == 2
