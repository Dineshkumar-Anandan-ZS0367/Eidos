"""Background fill runs over a workbook's requirements (package R) - CopilotRun, mirroring eidos.runs.

State machine, actions and error classes are the pipeline runs' own (eidos.runs.service):
queued -> running -> pausing -> paused -> queued (resume) ..., killing -> killed, completed, failed.
At most one open run (queued / running / pausing / paused / killing) per workbook.

Launch modes (`options.launch`, default env EIDOS_COPILOT_RUN_LAUNCH or "process"):
- process: `eidos copilot-run-worker RUN_ID --attempt N` detached through eidos.ui_data.jobs.launch (bgrun wrapper,
  own process group; kill = SIGTERM -> SIGKILL on the group, like pipeline runs);
- thread: a worker thread inside this process (API dev / tests); kill lands at the next checkpoint;
- inline: runs in the caller (CLI --wait).

The worker claims the run (attempt-guarded: a stale worker never touches a resumed run), heartbeats, processes the
remaining requirements with a bounded thread pool (concurrency = options.concurrency or profile
copilot.concurrency, bounded by the reasoning provider's max_concurrency) and checks control_request before every
requirement (checkpoint). Pause / kill stop submitting; requirements in flight finish and persist. Resume starts a
new attempt that skips requirements already answered (unless the run was forced: then only the ones this run
answered are skipped). Reviewed answers (approved / rejected) are never recomputed unless options.redo_reviewed.

Computed cells that read other cells (eidos.copilot.compute) are deferred in the first pass while those cells are
unanswered; further passes retry them (at most copilot_compute_policy.max_dependency_passes) while each pass
answers at least one; what is left is answered once more in a final pass where requirements on a dependency cycle
become needs_review ("dependency cycle: ...") and the others record the unanswered input as a gap.

Internal bookkeeping (attempt, job id, launch mode) lives in options keys starting with "_" (CopilotRun has no
columns for them).
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import threading
import time
import traceback
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from eidos.db.models import CopilotRun, CopilotRunEvent, EngineeringAnswer, EngineeringRequirement, Workbook
from eidos.db.session import session_scope
from eidos.runs import proc
from eidos.runs.service import (
    ACTIONS,
    FINAL_STATES,
    LIVE_STATES,
    OPEN_STATES,
    TRANSITIONS,
    RunConflict,
    RunError,
    RunInvalid,
    RunNotFound,
    can,
    heartbeat_s,
    kill_grace_s,
    stale_s,
)

log = logging.getLogger("eidos.copilot.runner")

__all__ = [
    "RunConflict",
    "RunError",
    "RunInvalid",
    "RunNotFound",
    "get_run",
    "kill",
    "list_runs",
    "pause",
    "refresh_stale",
    "resume",
    "run_events",
    "start_run",
    "worker_main",
]

PUBLIC_OPTIONS = ("version_ids", "sheets", "requirement_ids", "force", "concurrency", "investigate",
                  "use_answer_cache", "redo_reviewed", "launch", "settings", "compute", "retry_not_found",
                  "workflow", "critic", "refine_queries")
REVIEWED = ("approved", "rejected")
_THREADS: dict[str, threading.Thread] = {}
_TERMINATE = threading.Event()
_CONTROL_CACHE: dict[str, tuple[float, str | None]] = {}
_CONTROL_LOCK = threading.Lock()


class RunInterrupted(Exception):
    def __init__(self, request: str):
        super().__init__(request)
        self.request = request


# ---------------------------------------------------------------------------------------------- basics
def _now() -> datetime:
    return datetime.now(UTC)


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _jsonable(v):
    return json.loads(json.dumps(v, default=str))


def _uuid(value, what: str = "id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise RunInvalid(f"invalid {what}: {value!r}") from None


def add_event(s: Session, run_id, kind: str, message: str = "", data: dict | None = None) -> None:
    s.add(CopilotRunEvent(run_id=run_id, kind=kind[:24], message=message[:2000], data=_jsonable(data or {}),
                          ts=_now()))


def _attempt(run: CopilotRun) -> int:
    return int((run.options or {}).get("_attempt") or 1)


def _set_opt(run: CopilotRun, **kv) -> None:
    run.options = {**(run.options or {}), **kv}  # reassign: JSONB is not mutation-tracked


def transition(s: Session, run: CopilotRun, to: str, *, kind: str | None = None, data: dict | None = None) -> None:
    if to not in TRANSITIONS.get(run.state, frozenset()):
        raise RunConflict(f"run is {run.state}; it cannot become {to}")
    now = _now()
    prev = run.state
    run.state = to
    if to == "running":
        run.started_at = run.started_at or now
        run.heartbeat_at = now
    elif to == "paused":
        run.control_request = None
    elif to in FINAL_STATES:
        run.finished_at = now
        run.control_request = None
    elif to == "queued":
        run.finished_at = None
        run.error = None
        run.control_request = None
    add_event(s, run.id, kind or to, f"{prev} -> {to}", {"from": prev, **(data or {})})


def _check(run: CopilotRun, action: str) -> None:
    if run.state not in ACTIONS[action]:
        raise RunConflict(f"cannot {action} a run that is {run.state}")


def _lock(s: Session, run_id) -> CopilotRun:
    run = s.scalar(select(CopilotRun).where(CopilotRun.id == _uuid(run_id, "run id")).with_for_update())
    if run is None:
        raise RunNotFound("run not found")
    return run


def _set_workbook_status(s: Session, workbook_id, status: str) -> None:
    wb = s.get(Workbook, workbook_id)
    if wb is not None:
        wb.status = status


def copilot_profile() -> dict:
    try:
        from eidos.registry import get_profile

        return dict((get_profile("generic") or {}).get("copilot") or {})
    except Exception:  # noqa: BLE001
        return {}


def effective_concurrency(options: dict) -> int:
    prof = {**copilot_profile(), **(options.get("settings") or {})}
    conc = int(options.get("concurrency") or prof.get("concurrency") or 8)
    try:
        from eidos.registry import get_provider

        p = get_provider(prof.get("reasoning_provider") or "default_llm")
        if p is not None and p.max_concurrency:
            conc = min(conc, int(p.max_concurrency))
    except Exception as e:  # noqa: BLE001
        log.debug("provider concurrency unavailable: %s", e)
    return max(1, min(conc, 64))


# ---------------------------------------------------------------------------------------------- read model
def run_out(run: CopilotRun) -> dict:
    opts = run.options or {}
    prog = dict(run.progress or {})
    total = int(prog.get("total") or 0)
    if "pct" not in prog:
        prog["pct"] = round(100 * int(prog.get("done") or 0) / total) if total else 0
    if run.state == "completed":
        prog["pct"] = 100
    return {"id": str(run.id), "workbook_id": str(run.workbook_id), "state": run.state,
            "control_request": run.control_request, "phase": run.phase,
            "options": {k: v for k, v in opts.items() if not k.startswith("_")}, "progress": prog,
            "error": run.error, "pid": run.pid, "attempt": _attempt(run), "launch": opts.get("_launch"),
            "job_id": opts.get("_job_id"), "heartbeat_at": _iso(run.heartbeat_at),
            "created_at": _iso(run.created_at), "started_at": _iso(run.started_at),
            "finished_at": _iso(run.finished_at), "can": can(run.state)}


def _job_meta(job_id: str | None) -> dict | None:
    if not job_id or not re.fullmatch(r"[\w.-]{1,200}", job_id):
        return None
    try:
        from eidos.ui_data import jobs

        return json.loads((jobs.log_dir() / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        return None


def get_run(run_id, *, events: bool = True, log_tail: bool = False, refresh: bool = True) -> dict:
    rid = _uuid(run_id, "run id")
    if refresh:
        refresh_stale(run_ids=[rid])
    with session_scope() as s:
        run = s.get(CopilotRun, rid)
        if run is None:
            raise RunNotFound("run not found")
        out = run_out(run)
        if events:
            out["events"] = run_events(rid, limit=200, s=s)
        job_id = (run.options or {}).get("_job_id")
    if log_tail:
        meta = _job_meta(job_id)
        lines: list[str] = []
        if meta and meta.get("log"):
            from eidos.ui_data import jobs

            lines = jobs.tail(meta["log"], 200).splitlines()
        out["log_tail"] = lines
    return out


def run_events(run_id, *, after: int | None = None, limit: int = 500, s: Session | None = None) -> list[dict]:
    def q(sess: Session) -> list[dict]:
        stmt = select(CopilotRunEvent).where(CopilotRunEvent.run_id == _uuid(run_id, "run id"))
        if after is not None:
            stmt = stmt.where(CopilotRunEvent.id > int(after))
            rows = list(sess.scalars(stmt.order_by(CopilotRunEvent.id).limit(int(limit))))
        else:
            rows = list(reversed(list(sess.scalars(stmt.order_by(CopilotRunEvent.id.desc()).limit(int(limit))))))
        return [{"id": e.id, "kind": e.kind, "message": e.message, "data": e.data, "ts": _iso(e.ts)} for e in rows]
    if s is not None:
        return q(s)
    with session_scope() as sess:
        if sess.get(CopilotRun, _uuid(run_id, "run id")) is None:
            raise RunNotFound("run not found")
        return q(sess)


def list_runs(*, workbook_id=None, active: bool | None = None, limit: int = 100, refresh: bool = True) -> list[dict]:
    if refresh:
        refresh_stale(workbook_id=workbook_id)
    q = select(CopilotRun)
    if workbook_id:
        q = q.where(CopilotRun.workbook_id == _uuid(workbook_id, "workbook id"))
    if active is True:
        q = q.where(CopilotRun.state.in_(OPEN_STATES))
    elif active is False:
        q = q.where(CopilotRun.state.not_in(OPEN_STATES))
    with session_scope() as s:
        return [run_out(r) for r in s.scalars(q.order_by(CopilotRun.created_at.desc()).limit(int(limit)))]


# ---------------------------------------------------------------------------------------------- create / launch
def _clean_options(options: dict | None) -> dict:
    o = {k: v for k, v in (options or {}).items() if k in PUBLIC_OPTIONS and v is not None}
    for k in ("version_ids", "sheets", "requirement_ids"):
        if k in o:
            if isinstance(o[k], str):
                o[k] = [x.strip() for x in o[k].split(",") if x.strip()]
            o[k] = [str(x) for x in o[k]]
    for k in ("version_ids", "requirement_ids"):
        for x in o.get(k) or []:
            _uuid(x, k[:-1].replace("_", " "))
    if o.get("concurrency") is not None and int(o["concurrency"]) < 1:
        raise RunInvalid("concurrency must be >= 1")
    if o.get("launch") and o["launch"] not in ("process", "thread", "inline"):
        raise RunInvalid("launch must be process, thread or inline")
    if "settings" in o:  # per-run models: whitelisted keys, existing providers, own worker process only
        from eidos.copilot.caches import RUN_SETTING_KEYS

        st = o["settings"] if isinstance(o["settings"], dict) else {}
        bad = sorted(set(st) - set(RUN_SETTING_KEYS))
        if bad:
            raise RunInvalid(f"settings keys not allowed: {', '.join(bad)} (allowed: {', '.join(RUN_SETTING_KEYS)})")
        from eidos.registry import get_provider

        for k in ("reasoning_provider", "vision_provider", "gap_reasoning_provider", "census_provider"):
            if st.get(k) and get_provider(str(st[k])) is None:
                raise RunInvalid(f"unknown provider {st[k]!r} for {k}")
        if st and o.get("launch") in ("thread", "inline"):
            raise RunInvalid("per-run settings need launch=process (they apply to the worker process only)")
        o["settings"] = {k: v for k, v in st.items() if v is not None}
    return o


def start_run(workbook_id, options: dict | None = None, *, launch: str | None = None) -> dict:
    """Record a queued CopilotRun and start its worker. 409 when the workbook already has an open run or has no
    requirements (normalize it first)."""
    wid = _uuid(workbook_id, "workbook id")
    opts = _clean_options(options)
    mode = launch or opts.pop("launch", None) or os.environ.get("EIDOS_COPILOT_RUN_LAUNCH") or "process"
    opts.pop("launch", None)
    refresh_stale(workbook_id=wid)
    with session_scope() as s:
        wb = s.scalar(select(Workbook).where(Workbook.id == wid).with_for_update())
        if wb is None:
            raise RunNotFound("workbook not found")
        busy = s.scalar(select(CopilotRun).where(CopilotRun.workbook_id == wid, CopilotRun.state.in_(OPEN_STATES))
                        .order_by(CopilotRun.created_at.desc()).limit(1))
        if busy is not None:
            raise RunConflict(f"run {busy.id} is {busy.state} on this workbook; resume or kill it first")
        n = s.scalar(select(func.count()).select_from(EngineeringRequirement)
                     .where(EngineeringRequirement.workbook_id == wid))
        if not n:
            raise RunConflict("the workbook has no requirements yet; approve its schema and normalize it first")
        if not opts.get("version_ids"):
            opts["version_ids"] = [str(v) for v in (wb.evidence_version_ids or [])]
        elif not wb.evidence_version_ids:
            wb.evidence_version_ids = list(opts["version_ids"])
        if not opts["version_ids"]:
            raise RunConflict("choose the evidence documents first (version_ids; none are set on the workbook)")
        run = CopilotRun(workbook_id=wid, state="queued", options={**opts, "_attempt": 1, "_launch": mode},
                         progress={"total": 0, "done": 0, "failed": 0, "skipped": 0, "by_status": {}})
        s.add(run)
        s.flush()
        add_event(s, run.id, "queued", "run queued", {"options": opts, "launch": mode})
        _set_workbook_status(s, wid, "running")
        run_id = run.id
    _launch(run_id, 1, mode)
    return get_run(run_id, events=False, refresh=False)


def _launch(run_id, attempt: int, mode: str) -> None:
    if mode == "inline":
        worker_main(str(run_id), attempt)
        return
    if mode == "thread":
        t = threading.Thread(target=worker_main, args=(str(run_id), attempt), name=f"copilot-run-{run_id}",
                             daemon=True)
        with session_scope() as s:
            run = _lock(s, run_id)
            if _attempt(run) == attempt:
                run.pid = os.getpid()
            add_event(s, run.id, "worker_launched", "thread worker", {"attempt": attempt, "mode": mode})
        _THREADS[str(run_id)] = t
        t.start()
        return
    from eidos.ui_data import jobs

    args = ["copilot-run-worker", str(run_id), "--attempt", str(int(attempt))]
    try:
        meta = jobs.launch(args, label=f"copilot_{str(run_id)[:8]}_a{int(attempt)}")
    except Exception as e:
        log.exception("could not launch the worker of copilot run %s", run_id)
        with session_scope() as s:
            run = _lock(s, run_id)
            if _attempt(run) == attempt and run.state == "queued":
                run.error = f"launch failed: {e!r}"[:500]
                transition(s, run, "failed", data={"error": "launch failed"})
        return
    with session_scope() as s:
        run = _lock(s, run_id)
        if _attempt(run) == attempt:
            run.pid = meta.get("pid")
            _set_opt(run, _job_id=Path(meta.get("meta") or "").stem or None)
        add_event(s, run.id, "worker_launched", "worker process", {"attempt": attempt, "pid": meta.get("pid"),
                                                                    "log": meta.get("log")})


# ---------------------------------------------------------------------------------------------- controls
def pause(run_id) -> dict:
    refresh_stale(run_ids=[run_id])
    with session_scope() as s:
        run = _lock(s, run_id)
        _check(run, "pause")
        if run.state == "queued":
            transition(s, run, "paused", data={"while": "queued"})
        else:
            run.control_request = "pause"
            transition(s, run, "pausing", kind="pause_requested")
    return get_run(run_id, events=False, refresh=False)


def resume(run_id) -> dict:
    refresh_stale(run_ids=[run_id])
    with session_scope() as s:
        run = _lock(s, run_id)
        _check(run, "resume")
        other = s.scalar(select(CopilotRun.id).where(CopilotRun.workbook_id == run.workbook_id,
                                                     CopilotRun.state.in_(OPEN_STATES), CopilotRun.id != run.id)
                         .limit(1))
        if other is not None:
            raise RunConflict(f"another run ({other}) is open on this workbook")
        old_pid, mode = run.pid, (run.options or {}).get("_launch") or "process"
    if mode == "process" and old_pid and proc.group_alive(old_pid):
        proc.terminate_group(old_pid, 2.0)
    with session_scope() as s:
        run = _lock(s, run_id)
        _check(run, "resume")
        prev = run.state
        attempt = _attempt(run) + 1
        _set_opt(run, _attempt=attempt, _job_id=None)
        run.pid, run.heartbeat_at = None, None
        transition(s, run, "queued", kind="resumed", data={"attempt": attempt, "resumed_from": prev})
        _set_workbook_status(s, run.workbook_id, "running")
    _launch(run_id, attempt, mode)
    return get_run(run_id, events=False, refresh=False)


def kill(run_id, grace: float | None = None) -> dict:
    refresh_stale(run_ids=[run_id])
    grace = kill_grace_s() if grace is None else grace
    with session_scope() as s:
        run = _lock(s, run_id)
        _check(run, "kill")
        if run.state != "killing":
            run.control_request = "kill"
            transition(s, run, "killing", kind="kill_requested")
        pgid, attempt, mode = run.pid, _attempt(run), (run.options or {}).get("_launch") or "process"
    res: dict = {"mode": mode}
    if mode == "process":
        res.update(proc.terminate_group(pgid, grace))
    else:  # thread / inline: the worker stops at its next checkpoint
        t = _THREADS.get(str(run_id))
        if t is not None:
            t.join(timeout=max(0.0, grace))
            res["joined"] = not t.is_alive()
    with session_scope() as s:
        run = _lock(s, run_id)
        if _attempt(run) == attempt and run.state == "killing":
            transition(s, run, "killed", data=res)
            _set_workbook_status(s, run.workbook_id, "answered")
    return get_run(run_id, events=False, refresh=False)


# ---------------------------------------------------------------------------------------------- stale workers
def _alive(run: CopilotRun) -> bool:
    mode = (run.options or {}).get("_launch") or "process"
    if mode == "process":
        return proc.group_alive(run.pid)
    if run.pid == os.getpid():
        t = _THREADS.get(str(run.id))
        return bool(t is not None and t.is_alive()) or mode == "inline"
    if not run.pid:
        return False
    try:
        os.kill(int(run.pid), 0)
        return True
    except (ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True


def refresh_stale(run_ids: list | None = None, workbook_id=None) -> int:
    """Live runs whose worker is gone -> failed (worker lost), or killed when a kill was in progress."""
    with session_scope() as s:
        q = select(CopilotRun).where(CopilotRun.state.in_(LIVE_STATES))
        if run_ids:
            q = q.where(CopilotRun.id.in_([_uuid(r, "run id") for r in run_ids]))
        if workbook_id:
            q = q.where(CopilotRun.workbook_id == _uuid(workbook_id, "workbook id"))
        rows = [(r.id, _attempt(r), r.heartbeat_at or r.started_at or r.created_at,
                 (r.options or {}).get("_job_id"), _alive(r)) for r in s.scalars(q)]
    changed = 0
    now = _now()
    for rid, attempt, ref, job_id, alive in rows:
        age = (now - ref).total_seconds() if ref else 0.0
        meta = _job_meta(job_id)
        exit_code = meta.get("exit_code") if meta else None
        reason = None
        if exit_code is not None:
            reason = {"error": "worker exited", "exit_code": exit_code}
        elif age > stale_s() and not alive:
            reason = {"error": "worker lost", "heartbeat_age_s": round(age, 1)}
        if reason is None:
            continue
        with session_scope() as s:
            run = _lock(s, rid)
            if _attempt(run) != attempt or run.state not in LIVE_STATES:
                continue
            if run.state == "killing":
                transition(s, run, "killed", data=reason)
            else:
                run.error = json.dumps(reason)
                transition(s, run, "failed", kind="worker_lost", data=reason)
            changed += 1
    return changed


# ---------------------------------------------------------------------------------------------- worker side
def control_request(run_id) -> str | None:
    key = str(run_id)
    try:
        ttl = float(os.environ.get("EIDOS_RUN_CHECKPOINT_TTL_S", "1.0"))
    except ValueError:
        ttl = 1.0
    now = time.monotonic()
    with _CONTROL_LOCK:
        hit = _CONTROL_CACHE.get(key)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
    with session_scope() as s:
        row = s.execute(text("SELECT control_request FROM copilot_runs WHERE id = :id"),
                        {"id": uuid.UUID(key)}).first()
    value = "kill" if row is None else row[0]
    with _CONTROL_LOCK:
        _CONTROL_CACHE[key] = (time.monotonic(), value)
    return value


def checkpoint(run_id) -> None:
    if _TERMINATE.is_set():
        raise RunInterrupted("kill")
    req = control_request(run_id)
    if req in ("pause", "kill"):
        raise RunInterrupted(req)


def _forget_control(run_id) -> None:
    with _CONTROL_LOCK:
        _CONTROL_CACHE.pop(str(run_id), None)


def claim(run_id, attempt: int) -> dict | None:
    _forget_control(run_id)  # a thread worker of an earlier attempt may have cached "pause" / "kill"
    with session_scope() as s:
        run = _lock(s, run_id)
        if _attempt(run) != int(attempt) or run.state != "queued":
            add_event(s, run.id, "worker_skipped", "run moved on", {"attempt": attempt, "state": run.state})
            return None
        transition(s, run, "running", kind="started", data={"attempt": attempt, "pid": os.getpid()})
        mode = (run.options or {}).get("_launch") or "process"
        if mode == "process":
            run.pid = run.pid or os.getpgrp()
        else:
            run.pid = os.getpid()
        opts = {k: v for k, v in (run.options or {}).items() if not k.startswith("_")}
        return {"run_id": str(run.id), "workbook_id": str(run.workbook_id), "options": opts,
                "force": bool(opts.get("force")), "attempt": int(attempt)}


def finish_run(run_id, attempt: int, outcome: str, *, error: str | None = None, data: dict | None = None,
               progress: dict | None = None) -> str | None:
    with session_scope() as s:
        run = _lock(s, run_id)
        if _attempt(run) != int(attempt) or run.state not in LIVE_STATES:
            return None
        if progress is not None:
            run.progress = _jsonable(progress)
        target = outcome
        if run.state == "killing" and outcome != "completed":
            target = "killed"
        if target == "paused" and run.state == "running":
            transition(s, run, "pausing", kind="pause_requested")
        if target == "killed" and run.state != "killing":
            transition(s, run, "killing", kind="kill_requested")
        if target == "failed":
            run.error = error or "failed"
        transition(s, run, target, data=data)
        run.phase = None if target == "completed" else run.phase
        _set_workbook_status(s, run.workbook_id, "answered" if target != "failed" else "failed")
        return target


def _todo(s: Session, run_id: str, workbook_id: str, options: dict, force: bool) -> tuple[list, dict]:
    """(requirement models still to process, initial progress)."""
    from eidos.copilot import answers, graph

    q = select(EngineeringRequirement).where(EngineeringRequirement.workbook_id == uuid.UUID(workbook_id))
    if options.get("sheets"):
        q = q.where(EngineeringRequirement.sheet_name.in_(options["sheets"]))
    if options.get("requirement_ids"):
        q = q.where(EngineeringRequirement.id.in_([uuid.UUID(x) for x in options["requirement_ids"]]))
    reqs = list(s.scalars(q.order_by(EngineeringRequirement.sheet_name, EngineeringRequirement.source_row,
                                     EngineeringRequirement.id)))
    cur = {a.requirement_id: a for a in s.scalars(
        select(EngineeringAnswer).where(EngineeringAnswer.superseded.is_(False),
                                        EngineeringAnswer.requirement_id.in_([r.id for r in reqs])))} if reqs else {}
    todo, by_status = [], Counter()
    skipped = done = 0
    for r in reqs:
        m = answers.requirement_model(r)
        if graph.skip_reason(m):
            skipped += 1
            continue
        a = cur.get(r.id)
        if a is not None:
            reviewed = a.status in REVIEWED and not options.get("redo_reviewed")
            answered_here = (a.validation or {}).get("run_id") == run_id and not (a.validation or {}).get("error")
            answered = r.status == "answered" and not (a.validation or {}).get("error") and not (
                a.status == "not_found" and options.get("retry_not_found", True))  # absence is retried (the
            # answer cache makes an unchanged retry cheap); a value already found is kept unless forced
            if reviewed or answered_here or (answered and not force):
                done += 1
                by_status[a.status] += 1
                continue
        todo.append(m)
    total = done + len(todo)
    return todo, {"total": total, "done": done, "failed": 0, "skipped": skipped, "cached": 0,
                  "by_status": dict(by_status), "pct": round(100 * done / total) if total else 100}


def worker_main(run_id: str, attempt: int = 1) -> int:
    """Execute a claimed run to a final state (completed / paused / killed / failed). Never raises."""
    from eidos.copilot import graph

    try:
        graph.load_hooks()
    except Exception as e:  # noqa: BLE001
        log.warning("copilot hooks: %s", e)
    if threading.current_thread() is threading.main_thread():
        def _on_term(signum, frame):
            log.warning("SIGTERM: stopping at the next checkpoint")
            _TERMINATE.set()

        try:
            signal.signal(signal.SIGTERM, _on_term)
        except ValueError:
            pass
    try:
        info = claim(run_id, attempt)
    except Exception:
        log.exception("claim failed for copilot run %s", run_id)
        return 1
    if info is None:
        return 0
    opts = info["options"]
    from eidos.copilot import caches as _caches

    _caches.set_run_overrides(opts.get("settings"))  # this run's models (own process); the app profile is unchanged
    from eidos.copilot import census as _census

    _census.reset_decisions()  # a run decides its census specs / allocations afresh (refresh runs ask once each)
    progress: dict = {}
    lock = threading.Lock()
    stop = threading.Event()

    def _beat() -> None:
        while not stop.wait(heartbeat_s()):
            try:
                with session_scope() as s:
                    with lock:
                        snap = _jsonable(progress)
                    s.execute(text("UPDATE copilot_runs SET heartbeat_at = now(), progress = CAST(:p AS jsonb) "
                                   "WHERE id = :id AND state IN ('running','pausing','killing') "
                                   "AND COALESCE((options->>'_attempt')::int, 1) = :a"),
                              {"p": json.dumps(snap), "id": uuid.UUID(run_id), "a": int(attempt)})
            except Exception as e:  # noqa: BLE001
                log.debug("heartbeat failed: %s", e)

    hb = threading.Thread(target=_beat, name=f"copilot-hb-{run_id[:8]}", daemon=True)
    try:
        with session_scope() as s:
            wb = s.get(Workbook, uuid.UUID(info["workbook_id"]))
            version_ids = opts.get("version_ids") or [str(v) for v in (wb.evidence_version_ids or [])]
            todo, progress = _todo(s, run_id, info["workbook_id"], opts, info["force"])
            run = _lock(s, run_id)
            run.progress, run.phase = _jsonable(progress), "answer"
            add_event(s, run.id, "planned", f"{len(todo)} requirement(s) to answer",
                      {"todo": len(todo), **{k: progress[k] for k in ("total", "done", "skipped")}})
        hb.start()
        conc = effective_concurrency(opts)
        gopts = {k: opts.get(k) for k in ("force", "investigate", "use_answer_cache", "compute")
                 if opts.get(k) is not None}
        interrupt: str | None = None
        deferred: list[tuple] = []  # (requirement model, pending_dependency) of computed cells waiting for others

        def _one(m, extra=None):
            from eidos import usage as _usage

            with _usage.context(source="copilot", run_id=run_id):  # per-run token / call attribution
                return graph.run_requirement_state(m, version_ids, options={**gopts, **(extra or {})}, run_id=run_id)

        boq_todo = [m for m in todo if _is_boq_agent(m)] if opts.get("workflow") != "cell" else []
        if boq_todo:
            todo = [m for m in todo if not _is_boq_agent(m)]
        bopts = {k: opts.get(k) for k in ("investigate", "critic", "refine_queries") if opts.get(k) is not None}

        def _row(item, extra=None):
            from eidos import usage as _usage
            from eidos.copilot.boq_agent.graph import run_row

            row, fields = item
            with _usage.context(source="copilot", run_id=run_id):
                return run_row(row, version_ids, options={**bopts, "fields": fields}, run_id=run_id)

        def _batch(models, extra, fn=None, account=None) -> list[tuple]:
            """Run requirements through the pool; -> the ones deferred again. Sets `interrupt` on pause / kill."""
            nonlocal interrupt
            fn = fn or _one
            account = account or _account
            again: list[tuple] = []
            fut2m: dict = {}
            it = iter(models)
            exhausted = False
            while True:
                while not exhausted and interrupt is None and len(fut2m) < conc:
                    try:
                        checkpoint(run_id)
                    except RunInterrupted as ri:
                        interrupt = ri.request
                        break
                    m = next(it, None)
                    if m is None:
                        exhausted = True
                        break
                    fut2m[pool.submit(fn, m, extra)] = m
                if not fut2m:
                    break
                finished, _rest = wait(set(fut2m), timeout=1.0, return_when=FIRST_COMPLETED)
                for f in finished:
                    m = fut2m.pop(f)
                    try:
                        st = f.result()
                    except Exception as e:  # noqa: BLE001 - run_requirement never raises; belt and braces
                        st = {"answer": None, "error": {"node": "worker", "error": repr(e)[:300]}}
                    if st.get("deferred"):
                        again.append((m, st.get("pending_dependency") or {}))
                        continue
                    account(progress, lock, st, run_id)
                if interrupt is None:
                    try:
                        checkpoint(run_id)
                    except RunInterrupted as ri:
                        interrupt = ri.request
            return again

        with ThreadPoolExecutor(max_workers=conc, thread_name_prefix="copilot-req") as pool:
            if boq_todo:
                rows = _boq_rows(info["workbook_id"], boq_todo)
                with session_scope() as s:
                    add_event(s, uuid.UUID(run_id), "boq_agent", f"{len(rows)} BOQ row(s) for the row-level agent",
                              {"rows": len(rows), "cells": len(boq_todo)})
                _batch(rows, None, fn=_row, account=_account_row)
            deferred = _batch(todo, {"defer_dependencies": True}) if interrupt is None else []
            if deferred and interrupt is None:
                deferred = _dependency_passes(run_id, deferred, _batch, lambda: interrupt)
        stop.set()
        if interrupt is not None:
            outcome = "paused" if interrupt == "pause" else "killed"
            finish_run(run_id, attempt, outcome, data={"request": interrupt}, progress=progress)
            return 0
        progress["pct"] = 100
        finish_run(run_id, attempt, "completed", data={k: progress.get(k) for k in
                                                        ("total", "done", "failed", "skipped", "by_status")},
                   progress=progress)
        return 0
    except BaseException as e:
        stop.set()
        log.exception("copilot run %s failed", run_id)
        finish_run(run_id, attempt, "failed", error=f"worker error: {e!r}"[:500],
                   data={"trace": traceback.format_exc()[-2000:]}, progress=progress or None)
        return 1


def _dependency_passes(run_id: str, deferred: list[tuple], batch, interrupted) -> list[tuple]:
    """Retry deferred computed cells while a pass answers at least one; then one final pass without deferral where
    dependency cycles are reported (eidos.copilot.compute.find_cycles). -> what is still deferred (interrupted)."""
    from eidos.copilot import compute

    try:
        max_passes = int(compute.compute_policy().get("max_dependency_passes") or 5)
    except Exception:  # noqa: BLE001
        max_passes = 5
    for n in range(2, max_passes + 2):
        if not deferred or interrupted():
            return deferred
        with session_scope() as s:
            add_event(s, uuid.UUID(run_id), "dependency_pass", f"pass {n}: {len(deferred)} computed cell(s) waiting",
                      {"pass": n, "waiting": len(deferred)})
        again = batch([m for m, _d in deferred], {"defer_dependencies": True})
        if interrupted():
            return again
        if len(again) >= len(deferred):  # no progress: cycles or inputs no pass will answer
            deferred = again
            break
        deferred = again
    if not deferred:
        return []
    edges = {str(m.id): list(d.get("requirement_ids") or []) for m, d in deferred}
    cycles = compute.find_cycles(edges)
    labels = {str(m.id): f"{m.sheet_name}!{(m.target or {}).get('cell') or m.id}" for m, _d in deferred}
    cyc = {k: [labels.get(x, x) for x in v] for k, v in cycles.items()}
    with session_scope() as s:
        add_event(s, uuid.UUID(run_id), "dependency_final",
                  f"{len(deferred)} computed cell(s) left; {len(cyc)} on a dependency cycle",
                  {"waiting": len(deferred), "cycles": cyc})
    first = [m for m, _d in deferred if str(m.id) in cyc]  # cycle members first: their dependents then see them
    rest = [m for m, _d in deferred if str(m.id) not in cyc]
    left = batch(first, {"defer_dependencies": False, "dependency_cycles": cyc}) if first else []
    if not interrupted() and rest:
        left += batch(rest, {"defer_dependencies": False, "dependency_cycles": cyc})
    return left


def _is_boq_agent(m) -> bool:
    """A requirement of a sheet approved for the row-level BOQ agent (requirements carry attributes._row)."""
    return isinstance((getattr(m, "attributes", None) or {}).get("_row"), dict)


def _boq_rows(workbook_id: str, models: list) -> list[tuple]:
    """(BoqRow with every field of the row, the fields still to answer) per row of the todo requirements."""
    from eidos.copilot.boq_agent.rows import field_of, load_rows

    want: dict[tuple, list[str]] = {}
    for m in models:
        want.setdefault((m.sheet_name, m.source_row), []).append(field_of(m))
    sheets = sorted({k[0] for k in want})
    rows = load_rows(workbook_id, sheets=sheets, rows=sorted({k[1] for k in want}))
    return [(r, want[(r.sheet_name, r.row)]) for r in rows if (r.sheet_name, r.row) in want]


def _account_row(progress: dict, lock: threading.Lock, st: dict, run_id: str) -> None:
    """Progress of one BOQ row: one cell per field it answered (statuses as persisted)."""
    from types import SimpleNamespace

    from eidos.copilot.boq_agent.writer import STATUS

    persisted = st.get("persisted") or {}
    for fr in (st.get("computed_fields") or {}).values():
        if fr.get("status") == "NOT_APPLICABLE":
            _account(progress, lock, {"skipped": True}, run_id)
            continue
        ans = SimpleNamespace(status=STATUS.get(fr.get("status"), "needs_review"))
        err = st.get("error") if st.get("final_status") == "failed" else None
        if persisted.get("error"):
            err = {"node": "persist", "error": persisted["error"]}
        _account(progress, lock, {"answer": ans, "error": err, "req": None}, run_id)


def _account(progress: dict, lock: threading.Lock, st: dict, run_id: str) -> None:
    ans = st.get("answer")
    with lock:
        if st.get("skipped"):
            progress["skipped"] = int(progress.get("skipped") or 0) + 1
            progress["total"] = max(0, int(progress.get("total") or 0) - 1)
        else:
            progress["done"] = int(progress.get("done") or 0) + 1
            if st.get("error") or ans is None:
                progress["failed"] = int(progress.get("failed") or 0) + 1
            if st.get("cached"):
                progress["cached"] = int(progress.get("cached") or 0) + 1
            status = ans.status if ans is not None else "failed"
            bs = dict(progress.get("by_status") or {})
            bs[status] = int(bs.get(status) or 0) + 1
            progress["by_status"] = bs
        total = int(progress.get("total") or 0)
        progress["pct"] = round(100 * int(progress.get("done") or 0) / total) if total else 100
    if st.get("error"):
        try:
            with session_scope() as s:
                add_event(s, uuid.UUID(run_id), "requirement_failed",
                          f"{getattr(st.get('req'), 'sheet_name', '')}!{(getattr(st.get('req'), 'target', None) or {}).get('cell', '')}: "
                          f"{(st.get('error') or {}).get('error')}"[:500],
                          {"requirement_id": getattr(st.get("req"), "id", None), "node": st["error"].get("node")})
        except Exception as e:  # noqa: BLE001
            log.debug("event write failed: %s", e)


def wait_run(run_id, timeout: float | None = None, step: float = 1.0) -> dict:
    """Poll until the run reaches paused or a final state (CLI --wait)."""
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        r = get_run(run_id, events=False)
        if r["state"] in (*FINAL_STATES, "paused"):
            return r
        if end is not None and time.monotonic() > end:
            return r
        time.sleep(step)
