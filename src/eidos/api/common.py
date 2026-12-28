"""Shared helpers of the API routers: id validation, stage list + presets, background job records, URLs."""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import HTTPException

from eidos.ui_data import jobs, labels

log = logging.getLogger("eidos.api")

TOC_PRESET = ["register_pages", "render", "triage", "toc", "toc_assign"]
_JOB_ID = re.compile(r"^[\w.-]{1,200}$")
LAUNCH_LOCK = threading.Lock()  # busy check + launch are atomic inside this API process


def uid(value: str, what: str = "id") -> str:
    """Validated UUID string (422 otherwise, instead of a SQL error)."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, f"invalid {what}: {value!r}") from None


# ------------------------------------------------------------------------------------------ stages / presets
@lru_cache
def stage_defs() -> tuple[dict, ...]:
    """Registered stages (name, order, label), like the Streamlit UI: the registry wins, the agreed fallback
    list fills stages whose module is not importable."""
    defs: dict[str, dict] = {n: {"name": n, "order": o, "label": lab, "installed": False}
                             for n, (o, lab) in labels.STAGE_FALLBACK.items()}
    try:
        from eidos.pipeline.stages import registered_stages

        for d in registered_stages():
            defs[d.name] = {"name": d.name, "order": d.order, "label": d.label, "installed": True}
    except Exception as e:  # noqa: BLE001 - a stage module mid-build must not take the API down
        log.warning("stage registry unavailable: %s", e)
    return tuple(sorted(defs.values(), key=lambda d: d["order"]))


def installed_stages() -> list[str]:
    return [d["name"] for d in stage_defs() if d["installed"]]


def presets() -> dict[str, list[str]]:
    names = installed_stages()
    order = {d["name"]: d["order"] for d in stage_defs()}
    toc_end = max((order[n] for n in TOC_PRESET if n in order), default=0)
    return {"full": names, "toc": [n for n in TOC_PRESET if n in names],
            "extract": [n for n in names if order[n] > toc_end]}


def resolve_run(preset: str | None, stages: list[str] | None, force: bool = False) -> tuple[list[str] | None, bool]:
    """(stages for `eidos process` - None = all, force). retry = all stages with force."""
    p = presets()
    if stages:
        unknown = sorted(set(stages) - set(installed_stages()))
        if unknown:
            raise HTTPException(422, f"unknown or not installed stages: {unknown}")
        return [n for n in installed_stages() if n in set(stages)], bool(force or preset == "retry")
    preset = preset or "full"
    if preset in ("full", "retry"):
        return None, bool(force or preset == "retry")
    if preset not in p:
        raise HTTPException(422, f"unknown preset {preset!r}; use full, toc, extract or retry")
    if not p[preset]:
        raise HTTPException(409, f"no installed stages for preset {preset!r}")
    return p[preset], bool(force)


# ------------------------------------------------------------------------------------------------ jobs
def job_id_of(meta: dict) -> str:
    return Path(meta.get("meta") or "").stem


def meta_path(job_id: str) -> Path:
    if not _JOB_ID.match(job_id or ""):
        raise HTTPException(422, "invalid job id")
    return jobs.log_dir() / f"{job_id}.json"


def load_job(job_id: str) -> dict:
    p = meta_path(job_id)
    try:
        m = json.loads(p.read_text())
    except (OSError, ValueError):
        raise HTTPException(404, "job not found") from None
    m.setdefault("meta", str(p))
    m["state"] = jobs.job_state(m)
    return m


def api_state(meta: dict) -> str:
    """jobs.job_state (running | finished | failed | stopped) -> running | done | failed | cancelled."""
    st = meta.get("state") or jobs.job_state(meta)
    if st == "running":
        return "running"
    if st == "finished":
        return "done"
    if meta.get("cancelled"):
        return "cancelled"
    if st == "stopped" and (meta.get("exit_code") or 0) < 0:
        return "cancelled"
    return "failed"


def job_out(meta: dict, tail_lines: int = 200) -> dict:
    log_tail = jobs.tail(meta["log"], tail_lines).splitlines() if meta.get("log") else []
    return {"id": job_id_of(meta), "version_id": meta.get("version_id"), "label": meta.get("label"),
            "state": api_state(meta), "started_at": meta.get("started_at"), "finished_at": meta.get("finished_at")
            or meta.get("cancelled_at"), "exit_code": meta.get("exit_code"), "command": meta.get("command"),
            "log_tail": log_tail}


def all_jobs(limit: int = 200) -> list[dict]:
    return jobs.list_jobs(None, limit=limit)


def version_jobs(version_id: str, limit: int = 50) -> list[dict]:
    return [j for j in jobs.list_jobs(version_id, limit=limit) if j.get("version_id") == version_id]


def running_job(version_id: str) -> dict | None:
    return next((j for j in version_jobs(version_id) if j["state"] == "running"), None)


def job_brief(meta: dict | None) -> dict | None:
    return {"id": job_id_of(meta), "state": api_state(meta)} if meta else None


def launch_process(version_id: str, stages: list[str] | None, force: bool = False, pages: str | None = None,
                   workers: int | None = None) -> dict:
    """One running job per version: 409 when busy. Returns the job metadata."""
    try:
        args = jobs.process_args(version_id, stages, pages, force, workers)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    with LAUNCH_LOCK:
        busy = running_job(version_id)
        if busy:
            raise HTTPException(409, f"a job is already running for this document ({job_id_of(busy)})")
        return jobs.launch(args, label=f"process_{version_id[:8]}", version_id=version_id)


def cancel_job(job_id: str) -> bool:
    """jobs.stop (SIGTERM to the run's process group), then record the cancellation in the job's .json."""
    meta = load_job(job_id)
    if meta["state"] != "running":
        return False
    ok = jobs.stop(meta)
    if ok:
        p = meta_path(job_id)
        try:
            cur = json.loads(p.read_text())
        except (OSError, ValueError):
            cur = {}
        cur.update(cancelled=True, cancelled_at=datetime.now().isoformat(timespec="seconds"))
        tmp = Path(str(p) + ".tmp")
        tmp.write_text(json.dumps(cur, indent=1))
        tmp.replace(p)
    return ok


# ------------------------------------------------------------------------------------------------ urls
def image_url(page_id: str | None, max_side: int | None = None) -> str | None:
    if not page_id:
        return None
    return f"/api/pages/{page_id}/image" + (f"?max_side={int(max_side)}" if max_side else "")


def crop_url(page_id: str | None, bbox: dict | None, max_side: int | None = None) -> str | None:
    if not page_id or not isinstance(bbox, dict) or not all(k in bbox for k in ("x0", "y0", "x1", "y1")):
        return None
    q = {k: round(float(bbox[k]), 5) for k in ("x0", "y0", "x1", "y1")}
    if max_side:
        q["max_side"] = int(max_side)
    return f"/api/pages/{page_id}/crop?{urlencode(q)}"


def with_urls(node: dict) -> dict:
    """Adds image_url / crop_url to a graph node (or anything with page_id + bbox)."""
    return {**node, "image_url": image_url(node.get("page_id")), "crop_url": crop_url(node.get("page_id"),
                                                                                       node.get("bbox"))}
