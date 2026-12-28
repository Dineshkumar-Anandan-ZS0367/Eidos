"""Background runs of a (frozen) document version: create, pause, resume, kill, stale detection, read model.

State machine (pipeline_runs.state; every change goes through `transition`, which validates it):

    queued   -> running (worker claimed) | paused (pause while queued) | killing | failed (launch / worker lost)
    running  -> pausing (pause requested) | killing | completed | failed
    pausing  -> paused (worker reached a checkpoint) | killing | completed | failed
    paused   -> queued (resume) | killing
    killing  -> killed | completed (finished before the kill landed) | failed
    killed   -> queued (resume)
    failed   -> queued (resume)
    completed   (final; re-processing is a new run)

Actions allowed per state (the `can` flags of the API come from the same table): pause from queued/running;
resume from paused/killed/failed; kill from queued/running/pausing/paused/killing (re-escalates).

The worker (`eidos run-worker RUN_ID --attempt N`, eidos.runs.worker) is started detached through
eidos.ui_data.jobs.launch. Every worker write is guarded by the run's `attempt`, so a late or stale worker can
never touch a resumed run.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session, aliased

from eidos.db.models import RUN_STATES, Document, DocumentVersion, PipelineRun, Project, RunEvent
from eidos.db.session import session_scope
from eidos.runs import proc, snapshot

log = logging.getLogger("eidos.runs")

STATES = RUN_STATES
LIVE_STATES = ("queued", "running", "pausing", "killing")  # a worker process may exist
OPEN_STATES = (*LIVE_STATES, "paused")  # at most one open run per version
FINAL_STATES = ("completed", "failed", "killed")
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "paused", "killing", "failed"}),
    "running": frozenset({"pausing", "killing", "completed", "failed"}),
    "pausing": frozenset({"paused", "killing", "completed", "failed"}),
    "paused": frozenset({"queued", "killing"}),
    "killing": frozenset({"killed", "completed", "failed"}),
    "killed": frozenset({"queued"}),
    "failed": frozenset({"queued"}),
    "completed": frozenset(),
}
ACTIONS: dict[str, frozenset[str]] = {
    "pause": frozenset({"queued", "running"}),
    "resume": frozenset({"paused", "killed", "failed"}),
    "kill": frozenset({"queued", "running", "pausing", "paused", "killing"}),
}
_PAGES_SPEC = re.compile(r"\d+(-\d+)?(,\d+(-\d+)?)*")


# ---------------------------------------------------------------------------------------------- errors
class RunError(Exception):
    status = 400


class RunNotFound(RunError):
    status = 404


class RunConflict(RunError):
    status = 409


class RunInvalid(RunError):
    status = 422


# ---------------------------------------------------------------------------------------------- settings
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def heartbeat_s() -> float:
    return _env_float("EIDOS_RUN_HEARTBEAT_S", 5.0)


def stale_s() -> float:
    return _env_float("EIDOS_RUN_STALE_S", 90.0)


def kill_grace_s() -> float:
    return _env_float("EIDOS_RUN_KILL_GRACE_S", 10.0)


# ---------------------------------------------------------------------------------------------- state machine
def can(state: str | None) -> dict[str, bool]:
    return {a: (state in states) for a, states in ACTIONS.items()}


def _now() -> datetime:
    return datetime.now(UTC)


def _jsonable(v):
    return json.loads(json.dumps(v, default=str))


def add_event(s: Session, run_id, event: str, stage: str | None = None, detail: dict | None = None) -> None:
    # explicit wall-clock time (not the transaction's now()): events of one transaction keep their order
    s.add(RunEvent(run_id=run_id, event=event[:32], stage=stage, detail=_jsonable(detail or {}), at=_now()))


def transition(s: Session, run: PipelineRun, to: str, *, event: str | None = None, stage: str | None = None,
               detail: dict | None = None) -> None:
    """The only way a run changes state. Raises RunConflict for a transition the machine does not allow."""
    if to not in TRANSITIONS.get(run.state, frozenset()):
        raise RunConflict(f"run is {run.state}; it cannot become {to}")
    now = _now()
    prev = run.state
    run.state = to
    if to == "running":
        run.started_at = run.started_at or now
        run.heartbeat_at = now
    elif to == "paused":
        run.paused_at = now
        run.control_request = None
    elif to in FINAL_STATES:
        run.finished_at = now
        run.control_request = None
    elif to == "queued":
        run.finished_at = None
        run.error = None
        run.control_request = None
    add_event(s, run.id, event or to, stage, {"from": prev, **(detail or {})})


def check_action(run: PipelineRun, action: str) -> None:
    if run.state not in ACTIONS[action]:
        raise RunConflict(f"cannot {action} a run that is {run.state}")


def _uuid(value, what: str = "id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise RunInvalid(f"invalid {what}: {value!r}") from None


def _lock(s: Session, run_id) -> PipelineRun:
    run = s.scalar(select(PipelineRun).where(PipelineRun.id == _uuid(run_id, "run id")).with_for_update())
    if run is None:
        raise RunNotFound("run not found")
    return run


def _set_version_status(s: Session, run: PipelineRun, status: str) -> None:
    """Version status follows the run while it is mid-pipeline (a stage name, paused, killed)."""
    v = s.get(DocumentVersion, run.document_version_id)
    if v is not None and v.status in {*(run.stages or []), "paused", "killed"}:
        v.status = status


def _cleanup_jobs(s: Session, run: PipelineRun, reason: str) -> int:
    """processing_jobs of this run left `running` (the worker died inside a page) -> failed."""
    res = s.execute(text(
        "UPDATE processing_jobs SET status = 'failed', completed_at = now(), "
        "error_details = CAST(:err AS jsonb) "
        "WHERE document_version_id = :v AND status = 'running' AND created_at >= :since"),
        {"v": run.document_version_id, "since": run.created_at, "err": json.dumps({"error": reason})})
    return int(res.rowcount or 0)


# ---------------------------------------------------------------------------------------------- stages
def resolve_stages(preset: str | None, stages: list[str] | None, force: bool) -> tuple[str, list[str], bool]:
    """(preset name, ordered stage names, force). `retry` = every stage with force."""
    from eidos.pipeline.stages import registered_stages

    defs = registered_stages()
    names = [d.name for d in defs]
    order = {d.name: d.order for d in defs}
    bg = [d.name for d in defs if d.background]
    if stages:
        unknown = sorted(set(stages) - set(names))
        if unknown:
            raise RunInvalid(f"unknown or not installed stages: {unknown}")
        return (preset or "custom"), [n for n in names if n in set(stages)], bool(force or preset == "retry")
    preset = preset or "full"
    if preset == "evidence":  # Evidence RAG add-ons over the already processed version (no re-extraction)
        if not bg:
            raise RunConflict("no Evidence RAG stages are installed")
        return preset, bg, bool(force)
    names = [n for n in names if n not in set(bg)]  # every other preset is the processing pipeline only
    if preset in ("full", "retry"):
        return preset, names, bool(force or preset == "retry")
    try:
        from eidos.api.common import TOC_PRESET
    except Exception:  # noqa: BLE001
        TOC_PRESET = ["register_pages", "render", "triage", "toc", "toc_assign"]
    toc = [n for n in TOC_PRESET if n in names]
    if preset == "toc":
        chosen = toc
    elif preset == "extract":
        toc_end = max((order[n] for n in toc), default=0)
        chosen = [n for n in names if order[n] > toc_end]
    else:
        raise RunInvalid(f"unknown preset {preset!r}; use full, toc, extract, retry or evidence")
    if not chosen:
        raise RunConflict(f"no installed stages for preset {preset!r}")
    return preset, chosen, bool(force)


def initial_progress(stage_names: list[str], completed: list[str] | None = None) -> dict:
    done = set(completed or [])
    st = {n: {"done": 0, "failed": 0, "total": 0, "state": "done" if n in done else "pending"}
          for n in stage_names}
    pct = round(100 * len(done & set(stage_names)) / len(stage_names)) if stage_names else 0
    return {"stages": st, "pct": pct}


def _legacy_job_running(version_id: str) -> bool:
    """A plain `eidos process` job (pre-runs UI / CLI launch) still running on this version."""
    try:
        from eidos.ui_data import jobs

        return any(j["state"] == "running" and (j.get("args") or [None])[0] == "process"
                   and j.get("version_id") == version_id for j in jobs.list_jobs(version_id, limit=50))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------------------------- freeze
def freeze_source(source_uri: str | None) -> dict:
    """Make the stored source file read-only (chmod 0444)."""
    if not source_uri:
        return {"read_only": False, "reason": "no source"}
    try:
        from eidos.storage import get_storage

        path = get_storage().local_path(source_uri) if source_uri.startswith("file://") else Path(source_uri)
        if not path.exists():
            return {"read_only": False, "reason": "source file missing"}
        os.chmod(path, 0o444)
        return {"read_only": True, "path": str(path)}
    except (OSError, ValueError) as e:
        log.warning("could not make %s read-only: %s", source_uri, e)
        return {"read_only": False, "reason": repr(e)[:200]}


# ---------------------------------------------------------------------------------------------- create
def create_run(version_id, *, preset: str | None = None, stages: list[str] | None = None,
               pages: str | None = None, force: bool = False, workers: int | None = None,
               project_id=None, launch: bool = True) -> dict:
    """Freeze the version, snapshot the config, record a queued run and start its worker. 409 when the
    version already has an open run (queued / running / pausing / paused / killing)."""
    vid = _uuid(version_id, "version id")
    pid_ = _uuid(project_id, "project id") if project_id else None
    preset_name, stage_list, force = resolve_stages(preset, stages, force)
    spec = (pages or "").replace(" ", "") or None
    if spec and not _PAGES_SPEC.fullmatch(spec):
        raise RunInvalid("Page range must look like 1-200 or 1-50,75,90-100")
    if workers is not None and int(workers) < 1:
        raise RunInvalid("workers must be >= 1")
    refresh_stale(version_id=vid)
    if _legacy_job_running(str(vid)):
        raise RunConflict("a processing job is already running for this document")
    with session_scope() as s:
        v = s.scalar(select(DocumentVersion).where(DocumentVersion.id == vid).with_for_update())
        if v is None:
            raise RunNotFound("document not found")
        if pid_ is not None and s.get(Project, pid_) is None:
            raise RunInvalid("project not found")
        busy = s.scalar(select(PipelineRun).where(PipelineRun.document_version_id == vid,
                                                  PipelineRun.state.in_(OPEN_STATES))
                        .order_by(PipelineRun.created_at.desc()).limit(1))
        if busy is not None:
            raise RunConflict(f"run {busy.id} is {busy.state} on this document; resume or kill it first")
        run = PipelineRun(document_version_id=vid, project_id=pid_, preset=preset_name, stages=stage_list,
                          pages=spec, force=force, workers=int(workers) if workers else None, state="queued",
                          attempt=1, completed_stages=[], progress=initial_progress(stage_list),
                          config_snapshot=snapshot.capture(s))
        s.add(run)
        s.flush()
        first_freeze = v.frozen_at is None
        if first_freeze:
            v.frozen_at, v.frozen_run_id = _now(), run.id
        frozen = freeze_source(v.source_uri)
        add_event(s, run.id, "queued", None, {"preset": preset_name, "stages": stage_list, "pages": spec,
                                              "force": force, "workers": workers})
        add_event(s, run.id, "frozen", None, {"first_freeze": first_freeze, **frozen})
        run_id = run.id
    if launch:
        launch_worker(run_id, 1)
    return get_run(run_id, events=False, log_tail=False)


def launch_worker(run_id, attempt: int) -> dict | None:
    """Start `eidos run-worker RUN_ID --attempt N` detached; record pid (= process group) and job id."""
    from eidos.ui_data import jobs

    with session_scope() as s:
        run = s.get(PipelineRun, _uuid(run_id))
        vid = str(run.document_version_id)
    args = ["run-worker", str(run_id), "--attempt", str(int(attempt))]
    try:
        meta = jobs.launch(args, label=f"run_{vid[:8]}_a{int(attempt)}", version_id=vid)
    except Exception as e:
        log.exception("could not launch the worker of run %s", run_id)
        with session_scope() as s:
            run = _lock(s, run_id)
            if run.attempt == attempt and run.state == "queued":
                run.error = {"error": "launch failed", "detail": repr(e)[:500]}
                transition(s, run, "failed", detail={"error": "launch failed"})
        return None
    with session_scope() as s:
        s.execute(update(PipelineRun).where(PipelineRun.id == _uuid(run_id), PipelineRun.attempt == attempt)
                  .values(pid=meta.get("pid"), job_id=Path(meta.get("meta") or "").stem or None))
        add_event(s, _uuid(run_id), "worker_launched", None,
                  {"attempt": attempt, "pid": meta.get("pid"), "log": meta.get("log")})
    return meta


# ---------------------------------------------------------------------------------------------- controls
def pause(run_id) -> dict:
    """queued -> paused at once; running -> pausing (the worker stops at its next checkpoint -> paused)."""
    refresh_stale(run_ids=[run_id])
    with session_scope() as s:
        run = _lock(s, run_id)
        check_action(run, "pause")
        if run.state == "queued":
            transition(s, run, "paused", detail={"while": "queued"})
        else:
            run.control_request = "pause"
            transition(s, run, "pausing", event="pause_requested", stage=run.current_stage)
    return get_run(run_id, events=False, log_tail=False)


def resume(run_id) -> dict:
    """paused / killed / failed -> queued with a new worker (attempt + 1, never forced): completed stages are
    skipped, page-incremental stages skip the pages already done."""
    refresh_stale(run_ids=[run_id])
    with session_scope() as s:
        run = _lock(s, run_id)
        check_action(run, "resume")
        other = s.scalar(select(PipelineRun.id).where(PipelineRun.document_version_id == run.document_version_id,
                                                      PipelineRun.state.in_(OPEN_STATES),
                                                      PipelineRun.id != run.id).limit(1))
        if other is not None:
            raise RunConflict(f"another run ({other}) is open on this document")
        old_pid = run.pid
    # a previous worker still around (one that paused and is exiting, or a queued one that never claimed) is
    # stopped first; claims are attempt-guarded anyway, so it could not touch the resumed run
    if old_pid and proc.group_alive(old_pid):
        proc.terminate_group(old_pid, 2.0)
    with session_scope() as s:
        run = _lock(s, run_id)
        check_action(run, "resume")
        prev = run.state
        run.attempt = int(run.attempt or 1) + 1
        run.pid, run.job_id, run.heartbeat_at = None, None, None
        transition(s, run, "queued", event="resumed", stage=run.current_stage,
                   detail={"attempt": run.attempt, "resumed_from": prev,
                           "completed_stages": list(run.completed_stages or [])})
        attempt = run.attempt
    launch_worker(run_id, attempt)
    return get_run(run_id, events=False, log_tail=False)


def kill(run_id, grace: float | None = None) -> dict:
    """killing (+ control_request kill) -> SIGTERM to the worker's process group -> SIGKILL after `grace` s ->
    killed; processing_jobs the worker left running are marked failed {"error": "killed"}."""
    refresh_stale(run_ids=[run_id])
    with session_scope() as s:
        run = _lock(s, run_id)
        check_action(run, "kill")
        if run.state != "killing":
            run.control_request = "kill"
            transition(s, run, "killing", event="kill_requested", stage=run.current_stage)
        pgid, attempt = run.pid, run.attempt
    res = proc.terminate_group(pgid, kill_grace_s() if grace is None else grace)
    with session_scope() as s:
        run = _lock(s, run_id)
        if run.attempt == attempt and run.state == "killing":
            transition(s, run, "killed", stage=run.current_stage, detail=res)
            _set_version_status(s, run, "killed")
        if run.state == "killed":
            n = _cleanup_jobs(s, run, "killed")
            if n:
                add_event(s, run.id, "jobs_cleaned", None, {"failed_jobs": n})
    return get_run(run_id, events=False, log_tail=False)


# ---------------------------------------------------------------------------------------------- stale workers
def _job_meta(job_id: str | None) -> dict | None:
    if not job_id or not re.fullmatch(r"[\w.-]{1,200}", job_id):
        return None
    try:
        from eidos.ui_data import jobs

        return json.loads((jobs.log_dir() / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        return None


def refresh_stale(run_ids: list | None = None, version_id=None) -> int:
    """Live runs whose worker is gone -> failed ("worker lost"), or killed when a kill was in progress.

    Gone = its job recorded an exit code (the worker process ended without reaching a final state), or the
    heartbeat is older than EIDOS_RUN_STALE_S (default 90 s) AND the worker's process group is dead."""
    with session_scope() as s:
        q = select(PipelineRun.id, PipelineRun.attempt, PipelineRun.pid, PipelineRun.job_id,
                   PipelineRun.heartbeat_at, PipelineRun.started_at, PipelineRun.created_at) \
            .where(PipelineRun.state.in_(LIVE_STATES))
        if run_ids:
            q = q.where(PipelineRun.id.in_([_uuid(r, "run id") for r in run_ids]))
        if version_id:
            q = q.where(PipelineRun.document_version_id == _uuid(version_id, "version id"))
        rows = s.execute(q).all()
    changed = 0
    now = _now()
    for rid, attempt, pgid, job_id, hb, started, created in rows:
        ref = hb or started or created
        age = (now - ref).total_seconds() if ref else 0.0
        meta = _job_meta(job_id)
        exit_code = meta.get("exit_code") if meta else None
        reason = None
        if exit_code is not None:  # bgrun records it once the worker process itself has exited
            reason = {"error": "worker exited", "exit_code": exit_code}
        elif age > stale_s() and not proc.group_alive(pgid):
            reason = {"error": "worker lost", "heartbeat_age_s": round(age, 1)}
        if reason is None:
            continue
        with session_scope() as s:
            run = _lock(s, rid)
            if run.attempt != attempt or run.state not in LIVE_STATES or run.job_id != job_id:
                continue
            if run.state == "killing":
                transition(s, run, "killed", event="killed", stage=run.current_stage, detail=reason)
                _set_version_status(s, run, "killed")
                _cleanup_jobs(s, run, "killed")
            else:
                run.error = reason
                transition(s, run, "failed", event="worker_lost", stage=run.current_stage, detail=reason)
                _set_version_status(s, run, "failed")
                _cleanup_jobs(s, run, reason["error"])
            changed += 1
    return changed


# ---------------------------------------------------------------------------------------------- worker side
def claim(run_id, attempt: int) -> dict | None:
    """Worker start: queued -> running for this attempt. None when the run moved on (paused / killed while
    queued, or resumed by a newer attempt): the worker then exits without doing anything."""
    with session_scope() as s:
        run = _lock(s, run_id)
        if int(run.attempt or 1) != int(attempt):
            add_event(s, run.id, "worker_skipped", None, {"attempt": attempt, "current_attempt": run.attempt})
            return None
        if run.state != "queued":
            add_event(s, run.id, "worker_skipped", None, {"attempt": attempt, "state": run.state})
            return None
        pgid = os.getpgrp()
        transition(s, run, "running", event="started",
                   detail={"attempt": attempt, "pid": os.getpid(), "pgid": pgid})
        run.pid = run.pid or pgid
        return {"run_id": str(run.id), "version_id": run.document_version_id, "stages": list(run.stages or []),
                "pages": run.pages, "force": bool(run.force) and int(attempt) == 1,
                "workers": run.workers, "attempt": int(attempt)}


def finish_run(run_id, attempt: int, outcome: str, *, error: dict | None = None, stage: str | None = None,
               detail: dict | None = None) -> str | None:
    """Final state written by the worker (completed | failed | paused | killed). A kill in progress wins over
    pause / failure. Ignored when the attempt is stale or the run already reached a final state (e.g. the API
    finished a kill). Returns the state written, or None."""
    with session_scope() as s:
        run = _lock(s, run_id)
        if int(run.attempt or 1) != int(attempt) or run.state not in LIVE_STATES:
            return None
        target = outcome
        if run.state == "killing" and outcome != "completed":
            target = "killed"
        if target == "paused" and run.state == "running":  # pause request seen before the state flipped
            transition(s, run, "pausing", event="pause_requested", stage=stage)
        if target == "killed" and run.state != "killing":
            transition(s, run, "killing", event="kill_requested", stage=stage)
        if target == "failed":
            run.error = error or {"error": "failed"}
        transition(s, run, target, stage=stage, detail=detail or ({"error": error} if error else None))
        if target in ("paused", "killed"):
            _set_version_status(s, run, target)
        elif target == "failed":
            _set_version_status(s, run, "failed")
        if target in ("killed", "failed"):
            _cleanup_jobs(s, run, "killed" if target == "killed" else "failed")
        if target == "completed":
            run.current_stage = None
            run.progress = {**(run.progress or {}), "pct": 100}
        return target


# ---------------------------------------------------------------------------------------------- read model
def _labels() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        from eidos.ui_data.labels import STAGE_FALLBACK

        out.update({n: lab for n, (_o, lab) in STAGE_FALLBACK.items()})
    except Exception as e:  # noqa: BLE001
        log.debug("fallback labels unavailable: %s", e)
    try:
        from eidos.pipeline.stages import registered_stages

        out.update({d.name: d.label for d in registered_stages()})
    except Exception as e:  # noqa: BLE001 - a stage module mid-build must not break the read model
        log.warning("stage registry unavailable: %s", e)
    return out


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def run_out(run: PipelineRun, filename: str | None = None, frozen_at=None, labels: dict | None = None) -> dict:
    labels = labels if labels is not None else _labels()
    prog = run.progress or {}
    pst = prog.get("stages") or {}
    stages = {}
    for n in run.stages or []:
        e = pst.get(n) or {}
        stages[n] = {"label": labels.get(n, n),
                     "state": e.get("state") or ("done" if n in (run.completed_stages or []) else "pending"),
                     "done": int(e.get("done") or 0), "failed": int(e.get("failed") or 0),
                     "total": int(e.get("total") or 0)}
    pct = 100 if run.state == "completed" else int(prog.get("pct") or 0)
    return {"id": str(run.id), "version_id": str(run.document_version_id), "filename": filename,
            "project_id": str(run.project_id) if run.project_id else None, "preset": run.preset,
            "stages": list(run.stages or []), "pages": run.pages, "force": bool(run.force), "workers": run.workers,
            "state": run.state, "control_request": run.control_request, "current_stage": run.current_stage,
            "completed_stages": list(run.completed_stages or []), "progress": {"pct": pct, "stages": stages},
            "attempt": int(run.attempt or 1), "job_id": run.job_id,
            "created_at": _iso(run.created_at), "started_at": _iso(run.started_at),
            "paused_at": _iso(run.paused_at), "finished_at": _iso(run.finished_at),
            "heartbeat_at": _iso(run.heartbeat_at), "error": run.error, "can": can(run.state),
            "frozen_at": _iso(frozen_at)}


def _query():
    return (select(PipelineRun, Document.filename, DocumentVersion.frozen_at)
            .join(DocumentVersion, DocumentVersion.id == PipelineRun.document_version_id)
            .join(Document, Document.id == DocumentVersion.document_id))


def get_run(run_id, *, events: bool = True, log_tail: bool = True, refresh: bool = True) -> dict:
    rid = _uuid(run_id, "run id")
    if refresh:
        refresh_stale(run_ids=[rid])
    with session_scope() as s:
        row = s.execute(_query().where(PipelineRun.id == rid)).first()
        if row is None:
            raise RunNotFound("run not found")
        out = run_out(row[0], row[1], row[2])
        if events:
            evs = list(s.scalars(select(RunEvent).where(RunEvent.run_id == rid)
                                 .order_by(RunEvent.at.desc(), RunEvent.id).limit(200)))
            out["events"] = [{"id": str(e.id), "event": e.event, "stage": e.stage, "detail": e.detail,
                              "at": _iso(e.at)} for e in reversed(evs)]
        job_id = row[0].job_id
    if log_tail:
        meta = _job_meta(job_id)
        lines: list[str] = []
        if meta and meta.get("log"):
            from eidos.ui_data import jobs

            lines = jobs.tail(meta["log"], 200).splitlines()
        out["log_tail"] = lines
    return out


def list_runs(*, state: str | list[str] | None = None, version_id=None, project_id=None,
              active: bool | None = None, limit: int = 200, refresh: bool = True) -> list[dict]:
    """Runs, newest first. `state` may be a comma-separated list; active=True = open runs (queued, running,
    pausing, paused, killing), active=False = the others."""
    if refresh:
        refresh_stale(version_id=version_id)
    q = _query()
    if state:
        states = [x.strip() for x in (state.split(",") if isinstance(state, str) else state) if x.strip()]
        bad = sorted(set(states) - set(STATES))
        if bad:
            raise RunInvalid(f"unknown run state(s): {bad}")
        q = q.where(PipelineRun.state.in_(states))
    if version_id:
        q = q.where(PipelineRun.document_version_id == _uuid(version_id, "version id"))
    if project_id:
        q = q.where(PipelineRun.project_id == _uuid(project_id, "project id"))
    if active is True:
        q = q.where(PipelineRun.state.in_(OPEN_STATES))
    elif active is False:
        q = q.where(PipelineRun.state.not_in(OPEN_STATES))
    labels = _labels()
    with session_scope() as s:
        rows = s.execute(q.order_by(PipelineRun.created_at.desc()).limit(int(limit))).all()
        return [run_out(r[0], r[1], r[2], labels) for r in rows]


def latest_runs(version_ids: list | None = None, refresh: bool = True) -> dict[str, dict]:
    """{version_id: latest run} (one query)."""
    if refresh:
        refresh_stale()
    newer = aliased(PipelineRun)
    latest_id = (select(newer.id).where(newer.document_version_id == PipelineRun.document_version_id)
                 .order_by(newer.created_at.desc()).limit(1).correlate(PipelineRun).scalar_subquery())
    q = _query().where(PipelineRun.id == latest_id)
    if version_ids is not None:
        if not version_ids:
            return {}
        q = q.where(PipelineRun.document_version_id.in_([_uuid(v, "version id") for v in version_ids]))
    labels = _labels()
    with session_scope() as s:
        return {str(r[0].document_version_id): run_out(r[0], r[1], r[2], labels) for r in s.execute(q).all()}


def latest_run(version_id) -> dict | None:
    return latest_runs([version_id]).get(str(_uuid(version_id, "version id")))


def live_run(version_id) -> dict | None:
    """The run whose worker may be running on this version (queued / running / pausing / killing)."""
    refresh_stale(version_id=version_id)
    with session_scope() as s:
        row = s.execute(_query().where(PipelineRun.document_version_id == _uuid(version_id, "version id"),
                                       PipelineRun.state.in_(LIVE_STATES))
                        .order_by(PipelineRun.created_at.desc()).limit(1)).first()
        return run_out(row[0], row[1], row[2]) if row else None
