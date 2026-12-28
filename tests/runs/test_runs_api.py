"""API shapes: /api/documents/{vid}/runs, /api/runs (list, detail, pause / resume / kill), the /process alias, the
run fields on documents. jobs.launch is replaced by a sleeper in its own process group (a stand-in worker that
never claims the run), so the state changes are driven by the API alone."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

RUN_KEYS = {"id", "version_id", "filename", "project_id", "preset", "stages", "state", "control_request",
            "current_stage", "completed_stages", "progress", "attempt", "created_at", "started_at", "paused_at",
            "finished_at", "error", "can", "frozen_at"}


@pytest.fixture()
def sleeper_launch(monkeypatch):
    from eidos.ui_data import jobs

    procs: list[subprocess.Popen] = []

    def _launch(args, *, label, version_id=None, cwd=None, python=None):
        d = jobs.log_dir()
        stem = f"t{uuid.uuid4().hex[:12]}_{label}"
        log_path, meta_path = d / f"{stem}.log", d / f"{stem}.json"
        log_path.write_text(f"$ {jobs.display_command(args)}\nsleeper started\n")
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        procs.append(p)
        meta = {"label": label, "version_id": version_id, "args": args, "command": jobs.display_command(args),
                "log": str(log_path), "meta": str(meta_path), "started_at": "2026-12-02T10:00:00", "pid": p.pid,
                "exit_code": None, "finished_at": None}
        meta_path.write_text(json.dumps(meta))
        jobs._CHILDREN[p.pid] = p
        return meta

    monkeypatch.setattr(jobs, "launch", _launch)
    yield procs
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_runs_api_shapes_and_controls(client, version, h, sleeper_launch):
    vid = version(2)
    r = client.post(f"/api/documents/{vid}/runs", json={"stages": h.FAST_STAGES, "pages": "1-2", "workers": 2})
    assert r.status_code == 201, r.text
    run = r.json()
    assert set(run) >= RUN_KEYS
    assert run["version_id"] == vid and run["state"] == "queued" and run["preset"] == "custom"
    assert run["stages"] == h.FAST_STAGES and run["attempt"] == 1 and run["frozen_at"]
    assert run["filename"].endswith(".pdf") and run["project_id"] is None
    assert run["can"] == {"pause": True, "resume": False, "kill": True}
    assert set(run["progress"]) == {"pct", "stages"} and list(run["progress"]["stages"]) == h.FAST_STAGES
    assert set(run["progress"]["stages"]["render"]) == {"label", "state", "done", "failed", "total"}
    assert sleeper_launch[0].args[-1].endswith("time.sleep(60)")

    # list + filters
    lst = client.get("/api/runs").json()
    assert lst[0]["id"] == run["id"] and all(set(x) >= RUN_KEYS for x in lst)
    assert [x["id"] for x in client.get("/api/runs", params={"version_id": vid}).json()] == [run["id"]]
    assert run["id"] in [x["id"] for x in client.get("/api/runs", params={"active": "true"}).json()]
    assert run["id"] not in [x["id"] for x in client.get("/api/runs", params={"active": "false"}).json()]
    assert client.get("/api/runs", params={"state": "queued,running"}).json()[0]["id"] == run["id"]
    assert client.get("/api/runs", params={"state": "completed", "version_id": vid}).json() == []
    assert client.get("/api/runs", params={"project_id": str(uuid.uuid4())}).json() == []
    assert client.get("/api/runs", params={"state": "bogus"}).status_code == 422

    # detail: events + log tail of the current worker
    d = client.get(f"/api/runs/{run['id']}").json()
    assert set(d) >= RUN_KEYS | {"events", "log_tail"}
    assert [e["event"] for e in d["events"]][:3] == ["queued", "frozen", "worker_launched"]
    assert set(d["events"][0]) == {"id", "event", "stage", "detail", "at"}
    assert d["log_tail"][-1] == "sleeper started" and "run-worker" in d["log_tail"][0]

    # pause (queued -> paused at once), resume (attempt 2, new worker), kill (process group gone)
    p = client.post(f"/api/runs/{run['id']}/pause")
    assert p.status_code == 200 and p.json()["state"] == "paused"
    assert p.json()["can"] == {"pause": False, "resume": True, "kill": True}
    assert client.post(f"/api/runs/{run['id']}/pause").status_code == 409
    rs = client.post(f"/api/runs/{run['id']}/resume").json()
    assert rs["state"] == "queued" and rs["attempt"] == 2 and len(sleeper_launch) == 2
    k = client.post(f"/api/runs/{run['id']}/kill")
    assert k.status_code == 200 and k.json()["state"] == "killed"
    assert sleeper_launch[1].wait(timeout=10) is not None  # the worker's process group was terminated
    assert client.post(f"/api/runs/{run['id']}/kill").status_code == 409
    assert client.post(f"/api/runs/{run['id']}/pause").status_code == 409

    # the old /process endpoint is an alias that creates a run
    a = client.post(f"/api/documents/{vid}/process", json={"preset": "toc"})
    assert a.status_code == 200 and set(a.json()) == {"job_id", "run_id"}
    new_id = a.json()["run_id"]
    assert a.json()["job_id"] and Path(sleeper_launch[-1].args[0]).name.startswith("python")
    assert client.post(f"/api/documents/{vid}/process", json={}).status_code == 409
    assert client.get(f"/api/runs/{new_id}").json()["preset"] == "toc"

    # documents carry the latest run + frozen_at; delete is refused while the run is live
    row = next(x for x in client.get("/api/documents").json() if x["version_id"] == vid)
    assert row["run"]["id"] == new_id and row["frozen_at"] and set(row["run"]) >= RUN_KEYS
    det = client.get(f"/api/documents/{vid}").json()
    assert det["run"]["id"] == new_id and det["frozen_at"] == row["frozen_at"]
    assert client.delete(f"/api/documents/{vid}").status_code == 409
    client.post(f"/api/runs/{new_id}/kill")
    assert client.delete(f"/api/documents/{vid}").status_code == 204


def test_runs_api_errors(client, version):
    vid = version(1)
    assert client.get("/api/runs/not-a-uuid").status_code == 422
    assert client.get(f"/api/runs/{uuid.uuid4()}").status_code == 404
    assert client.post(f"/api/runs/{uuid.uuid4()}/pause").status_code == 404
    assert client.post(f"/api/documents/{uuid.uuid4()}/runs", json={}).status_code == 404
    assert client.post(f"/api/documents/{vid}/runs", json={"preset": "bogus"}).status_code == 422
    assert client.post(f"/api/documents/{vid}/runs", json={"stages": ["nope"]}).status_code == 422
    assert client.post(f"/api/documents/{vid}/runs", json={"pages": "a-b"}).status_code == 422
    assert client.post(f"/api/documents/{vid}/runs", json={"project_id": str(uuid.uuid4())}).status_code == 422
    assert client.get("/api/runs", params={"version_id": "x"}).status_code == 422
