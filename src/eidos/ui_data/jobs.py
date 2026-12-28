"""Background pipeline runs launched from the UI.

Each run = `python -m eidos.cli <command> ...` (same as `uv run eidos ...`, using the running venv) started
as a detached subprocess through eidos.ui_data.bgrun, which records the exit code. Output goes to
data/logs/<timestamp>_<label>.log and a sidecar .json holds the metadata. The UI never waits on it.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def log_dir() -> Path:
    d = Path(os.environ.get("EIDOS_UI_LOG_DIR") or (PROJECT_ROOT / "data" / "logs"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def process_args(version_id: str, stages: list[str] | None = None, pages: str | None = None,
                 force: bool = False, workers: int | None = None) -> list[str]:
    args = ["process", str(version_id)]
    if stages:
        args += ["--stages", ",".join(stages)]
    if pages and pages.strip():
        spec = pages.replace(" ", "")
        if not re.fullmatch(r"\d+(-\d+)?(,\d+(-\d+)?)*", spec):
            raise ValueError("Page range must look like 1-200 or 1-50,75,90-100")
        args += ["--pages", spec]
    if force:
        args.append("--force")
    if workers:
        args += ["--workers", str(int(workers))]
    return args


def register_args(path: str, page_offset: int = 0, profile: str = "generic", title: str | None = None) -> list[str]:
    args = ["register", str(path), "--page-offset", str(int(page_offset)), "--profile", profile]
    if title:
        args += ["--title", title]
    return args


def display_command(args: list[str]) -> str:
    return "uv run eidos " + " ".join(a if re.fullmatch(r"[\w.,/:=+-]+", a) else repr(a) for a in args)


def launch(args: list[str], *, label: str, version_id: str | None = None, cwd: Path | None = None,
           python: str | None = None) -> dict:
    """Start `eidos <args>` in the background. Returns the job metadata (incl. log path)."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe = re.sub(r"[^\w.-]+", "_", label)[:60]
    d = log_dir()
    log_path, meta_path = d / f"{ts}_{safe}.log", d / f"{ts}_{safe}.json"
    py = python or sys.executable
    cmd = [py, "-m", "eidos.ui_data.bgrun", "--meta", str(meta_path), "--", py, "-m", "eidos.cli", *args]
    meta = {"label": label, "version_id": version_id, "args": args, "command": display_command(args),
            "log": str(log_path), "meta": str(meta_path), "started_at": datetime.now().isoformat(timespec="seconds"),
            "pid": None, "exit_code": None, "finished_at": None}
    with open(log_path, "ab") as logf:
        logf.write(f"$ {meta['command']}\n".encode())
        logf.flush()
        proc = subprocess.Popen(cmd, cwd=str(cwd or PROJECT_ROOT), stdout=logf, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"})
    meta["pid"] = proc.pid
    _write_meta(meta_path, meta)
    _CHILDREN[proc.pid] = proc
    return meta


_CHILDREN: dict[int, subprocess.Popen] = {}  # reap our own children so they do not linger as zombies


def _write_meta(path: Path, meta: dict) -> None:
    # bgrun may already have written the exit code (very short runs): merge instead of overwriting it
    try:
        cur = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        cur = {}
    merged = {**meta, **{k: v for k, v in cur.items() if v is not None}}
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(merged, indent=1))
    tmp.replace(path)


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    child = _CHILDREN.get(pid)
    if child is not None:
        return child.poll() is None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # zombie check (Linux)
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.split(")")[-1].split()[0] != "Z"
    except OSError:
        return True


def job_state(meta: dict) -> str:
    """running | finished | failed | stopped"""
    if meta.get("exit_code") is not None:
        return "finished" if meta["exit_code"] == 0 else ("stopped" if meta["exit_code"] < 0 else "failed")
    return "running" if _alive(meta.get("pid")) else "stopped"


def list_jobs(version_id: str | None = None, limit: int = 20) -> list[dict]:
    out = []
    for p in sorted(log_dir().glob("*.json"), reverse=True):
        try:
            m = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if version_id and m.get("version_id") not in (None, version_id):
            continue
        m["state"] = job_state(m)
        out.append(m)
        if len(out) >= limit:
            break
    return out


def any_running(version_id: str | None = None) -> bool:
    return any(j["state"] == "running" for j in list_jobs(version_id, limit=50))


def tail(log_path: str, lines: int = 80, max_bytes: int = 256_000) -> str:
    p = Path(log_path)
    if not p.exists():
        return ""
    with open(p, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - max_bytes))
        data = f.read().decode(errors="replace")
    return "\n".join(data.splitlines()[-lines:])


def stop(meta: dict) -> bool:
    pid = meta.get("pid")
    if not pid or not _alive(pid):
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError):
        return False
