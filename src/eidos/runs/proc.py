"""Process-group helpers for run workers.

A worker is started through eidos.ui_data.jobs.launch with start_new_session=True: the recorded pid is the
bgrun wrapper, which leads a new process group (pgid == pid) holding the worker and anything it spawns
(e.g. the ingest process pool). Signals go to the whole group.
"""

from __future__ import annotations

import logging
import os
import signal
import time
from pathlib import Path

log = logging.getLogger("eidos.runs.proc")


def _own_group(pgid: int) -> bool:
    try:
        return pgid in (os.getpgrp(), os.getpid())
    except OSError:
        return False


def group_alive(pgid: int | None) -> bool:
    """True when some non-zombie process of the group still exists."""
    if not pgid or pgid <= 1:
        return False
    try:  # reap the wrapper if it is our own child (otherwise it lingers as a zombie)
        from eidos.ui_data import jobs

        jobs._alive(pgid)
    except Exception as e:  # noqa: BLE001
        log.debug("reap check failed: %s", e)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    proc = Path("/proc")
    if not proc.is_dir():
        return True
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            rest = (d / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        # fields after "(comm)": state, ppid, pgrp, ...
        if len(rest) > 2 and rest[2] == str(pgid) and rest[0] not in ("Z", "X"):
            return True
    return False


def signal_group(pgid: int | None, sig: int) -> bool:
    """Send `sig` to the worker's process group. Never signals our own group; refuses when `pgid` is now a
    live process that does not lead its own group (the pid was reused)."""
    if not pgid or pgid <= 1 or _own_group(pgid):
        return False
    try:
        leader_pgid = os.getpgid(pgid)
        if leader_pgid != pgid:
            return False
    except ProcessLookupError:
        pass  # the wrapper is gone; the group may still hold the worker (Linux never reuses a live pgid)
    except OSError:
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def wait_gone(pgid: int | None, timeout: float, step: float = 0.1) -> bool:
    end = time.monotonic() + max(0.0, timeout)
    while True:
        if not group_alive(pgid):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(step)


def terminate_group(pgid: int | None, grace: float) -> dict:
    """SIGTERM the group, wait `grace` seconds, then SIGKILL. Returns what happened."""
    out = {"pgid": pgid, "sigterm": False, "sigkill": False, "gone": True}
    if not pgid or not group_alive(pgid):
        return out
    out["sigterm"] = signal_group(pgid, signal.SIGTERM)
    if not out["sigterm"]:  # not ours to signal (or already gone)
        out["gone"] = not group_alive(pgid)
        return out
    if wait_gone(pgid, grace):
        return out
    out["sigkill"] = signal_group(pgid, signal.SIGKILL)
    out["gone"] = wait_gone(pgid, 5.0)
    return out
