"""State machine, guards (one open run per version, delete while running), config snapshot, stale workers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import text

from eidos.db.session import session_scope


def _sql(q: str, **p):
    with session_scope() as s:
        return s.execute(text(q), p)


# ---------------------------------------------------------------------------------------------- state machine
def test_transition_table_and_can_flags():
    from eidos.runs import service

    assert set(service.TRANSITIONS) == set(service.STATES)
    assert service.can("queued") == {"pause": True, "resume": False, "kill": True}
    assert service.can("running") == {"pause": True, "resume": False, "kill": True}
    assert service.can("pausing") == {"pause": False, "resume": False, "kill": True}
    assert service.can("paused") == {"pause": False, "resume": True, "kill": True}
    assert service.can("killing") == {"pause": False, "resume": False, "kill": True}
    for st in ("killed", "failed"):
        assert service.can(st) == {"pause": False, "resume": True, "kill": False}
    assert service.can("completed") == {"pause": False, "resume": False, "kill": False}
    # every action's target is a legal transition from each state that allows it
    for st in service.ACTIONS["resume"]:
        assert "queued" in service.TRANSITIONS[st]
    for st in service.ACTIONS["kill"] - {"killing"}:
        assert "killing" in service.TRANSITIONS[st]
    assert service.TRANSITIONS["completed"] == frozenset()


def test_invalid_transitions_conflict(version, h):
    from eidos.runs import service

    vid = version(2)
    run = service.create_run(vid, stages=h.FAST_STAGES, launch=False)
    with pytest.raises(service.RunConflict):
        service.resume(run["id"])  # queued
    assert service.pause(run["id"])["state"] == "paused"  # queued -> paused at once
    with pytest.raises(service.RunConflict):
        service.pause(run["id"])
    _sql("UPDATE pipeline_runs SET state = 'completed' WHERE id = :r", r=uuid.UUID(run["id"]))
    for fn in (service.pause, service.resume, service.kill):
        with pytest.raises(service.RunConflict):
            fn(run["id"])
    with session_scope() as s:  # the guard inside transition() itself
        from eidos.db.models import PipelineRun

        r = s.get(PipelineRun, uuid.UUID(run["id"]))
        with pytest.raises(service.RunConflict):
            service.transition(s, r, "running")
    with pytest.raises(service.RunNotFound):
        service.pause(str(uuid.uuid4()))
    with pytest.raises(service.RunInvalid):
        service.create_run(vid, stages=["nope"])
    with pytest.raises(service.RunInvalid):
        service.create_run(vid, pages="1-x")
    with pytest.raises(service.RunNotFound):
        service.create_run(str(uuid.uuid4()))


# ---------------------------------------------------------------------------------------------- guards
def test_second_run_on_open_version_conflicts(version, h, client):
    from eidos.runs import service

    vid = version(2)
    run = service.create_run(vid, stages=h.FAST_STAGES, launch=False)  # queued
    with pytest.raises(service.RunConflict):
        service.create_run(vid, stages=h.FAST_STAGES, launch=False)
    assert client.post(f"/api/documents/{vid}/runs", json={"stages": h.FAST_STAGES}).status_code == 409
    assert client.post(f"/api/documents/{vid}/process", json={}).status_code == 409
    service.pause(run["id"])  # paused is still open: resume or kill it first
    assert client.post(f"/api/documents/{vid}/runs", json={}).status_code == 409
    assert service.kill(run["id"], grace=0.5)["state"] == "killed"
    other = service.create_run(vid, stages=h.FAST_STAGES, launch=False)  # killed is not open
    assert other["id"] != run["id"]
    with pytest.raises(service.RunConflict):  # resume while another run is open on the version
        service.resume(run["id"])


def test_delete_frozen_version_during_run_409(version, h, client):
    from eidos.runs import service

    vid = version(4)
    os.environ["EIDOS_TEST_SLOW_S"] = "0.5"
    run = service.create_run(vid, stages=h.RUN_STAGES)
    h.wait_state(run["id"], "running", 30)
    r = client.delete(f"/api/documents/{vid}")
    assert r.status_code == 409 and "run" in r.json()["detail"]
    service.kill(run["id"], grace=2.0)
    assert client.delete(f"/api/documents/{vid}").status_code == 204
    assert client.get(f"/api/runs/{run['id']}").status_code == 404  # runs cascade with the version


# ---------------------------------------------------------------------------------------------- snapshot
@pytest.fixture()
def live_config():
    """Set a profile marker; restore provider model / profile / extra prompt versions afterwards."""
    from eidos.db.models import ModelProvider, ProcessingProfile
    from eidos.registry import get_profile

    with session_scope() as s:
        prov = s.query(ModelProvider).filter_by(provider_key="default_vlm").one()
        model = prov.model_name
        pid = uuid.UUID(get_profile("generic", s)["id"])
        prof = s.get(ProcessingProfile, pid)
        settings = dict(prof.settings or {})
        prof.settings = {**settings, "runs_test_marker": "before"}
    added: list[str] = []
    yield {"model": model, "profile_id": pid, "added_prompts": added}
    with session_scope() as s:
        s.query(ModelProvider).filter_by(provider_key="default_vlm").one().model_name = model
        s.get(ProcessingProfile, pid).settings = settings
        for tid in added:
            _ = s.execute(text("DELETE FROM prompt_templates WHERE id = :t"), {"t": uuid.UUID(tid)})


def test_config_snapshot_used_by_worker_after_admin_edits(version, h, live_config):
    from eidos import registry
    from eidos.db.models import ModelProvider, ProcessingProfile, PromptTemplate
    from eidos.runs import service, snapshot

    vid = version(3)
    run = service.create_run(vid, stages=h.RUN_STAGES, launch=False)
    with session_scope() as s:
        snap = s.execute(text("SELECT config_snapshot FROM pipeline_runs WHERE id = :r"),
                         {"r": uuid.UUID(run["id"])}).scalar()
    vlm = snap["providers"]["default_vlm"]
    assert vlm["model_name"] == live_config["model"] and vlm["has_key"] is False and "secret_ref" in vlm
    assert snap["profiles"]["generic"]["runs_test_marker"] == "before"
    assert snap["prompts"]["templates"], "prompt template ids + versions are captured"
    assigned = {a["prompt_key"] for a in snap["prompts"]["assignments"]}
    key, pinned = next((k, v) for k, v in snap["prompts"]["templates"].items() if k not in assigned)
    assert set(pinned) == {"template_id", "version"}
    service.pause(run["id"])  # queued -> paused, nothing ran yet

    # Admin edits after the run was created: provider model, profile, a newer prompt version
    with session_scope() as s:
        s.query(ModelProvider).filter_by(provider_key="default_vlm").one().model_name = "changed-model"
        prof = s.get(ProcessingProfile, live_config["profile_id"])
        prof.settings = {**prof.settings, "runs_test_marker": "after"}
        old = s.get(PromptTemplate, uuid.UUID(pinned["template_id"]))
        new = PromptTemplate(prompt_key=key, version=old.version + 100, name=old.name, purpose=old.purpose,
                             stage=old.stage, system_prompt="NEW " + old.system_prompt,
                             user_prompt_template=old.user_prompt_template, output_schema=old.output_schema,
                             input_variables=old.input_variables, status="active")
        s.add(new)
        s.flush()
        live_config["added_prompts"].append(str(new.id))

    # registry reads inside the run (EIDOS_RUN_ID) see the snapshot; outside, the live config
    os.environ["EIDOS_RUN_ID"] = run["id"]
    snapshot.clear_cache()
    try:
        assert registry.get_provider("default_vlm").model_name == live_config["model"]
        assert registry.get_profile("generic")["runs_test_marker"] == "before"
        p = registry.get_prompt(key, {})
        assert p is not None and p.template_id == pinned["template_id"]
    finally:
        os.environ.pop("EIDOS_RUN_ID", None)
        snapshot.clear_cache()
    assert registry.get_provider("default_vlm").model_name == "changed-model"
    assert registry.get_profile("generic")["runs_test_marker"] == "after"
    assert registry.get_prompt(key, {}).template_id == live_config["added_prompts"][0]

    # the worker (a separate process, resumed after the edits) uses the snapshot too
    done = service.resume(run["id"])
    done = h.wait_state(run["id"], {"completed", "failed"})
    assert done["state"] == "completed", done.get("error")
    got = h.calls(vid)
    assert len(got) == 3
    assert {(c["model"], c["marker"]) for c in got} == {(live_config["model"], "before")}

    # a new run takes the new config
    with session_scope() as s:
        snap2 = service.snapshot.capture(s)
    assert snap2["providers"]["default_vlm"]["model_name"] == "changed-model"


def test_snapshot_never_stores_secrets(runs_db):
    from eidos.runs import snapshot

    class P:
        def __init__(self):
            self.provider_key, self.kind, self.adapter = "x", "llm", "openai_compatible"
            self.base_url, self.model_name, self.secret_ref = "http://h", "m", "SOME_REF"
            self.params = {"temperature": 0.1, "api_key": "sk-secret", "max_tokens": 9,
                           "extra_body": {"password": "p"}}
            self.api_style, self.api_key = "openai_chat", "sk-direct"  # non-column attrs: kept / stripped

    os.environ["EIDOS_SECRET_SOME_REF"] = "sk-live"
    try:
        with session_scope() as s:
            d = snapshot.provider_dict(s, P())
    finally:
        os.environ.pop("EIDOS_SECRET_SOME_REF")
    assert d["has_key"] is True and d["secret_ref"] == "SOME_REF"
    assert d["params"] == {"temperature": 0.1, "max_tokens": 9, "extra_body": {}}
    assert d["extra"] == {"api_style": "openai_chat"}
    assert "sk-" not in json.dumps(d)


# ---------------------------------------------------------------------------------------------- stale workers
def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _insert_running_job(vid: str) -> None:
    _sql("INSERT INTO processing_jobs (id, document_id, document_version_id, stage, status, attempt_count, "
         "priority, input_reference, output_reference, started_at) "
         "SELECT :id, document_id, id, 'slow_pages', 'running', 1, 100, '{}', '{}', now() "
         "FROM document_versions WHERE id = :v", id=uuid.uuid4(), v=uuid.UUID(vid))


def test_stale_heartbeat_with_dead_worker_fails(version, h):
    from eidos.runs import service

    vid = version(2)
    run = service.create_run(vid, stages=h.FAST_STAGES, launch=False)
    rid = uuid.UUID(run["id"])
    dead = _dead_pid()
    # fresh heartbeat + dead pid: not (yet) lost
    _sql("UPDATE pipeline_runs SET state = 'running', pid = :p, heartbeat_at = now() WHERE id = :r", p=dead, r=rid)
    assert service.get_run(run["id"])["state"] == "running"
    # stale heartbeat + live process group: still running (slow stage, not lost)
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        _sql("UPDATE pipeline_runs SET pid = :p, heartbeat_at = now() - interval '200 seconds' WHERE id = :r",
             p=sleeper.pid, r=rid)
        assert service.get_run(run["id"])["state"] == "running"
    finally:
        sleeper.kill()
        sleeper.wait()
    # stale heartbeat (> 90 s) + dead pid: failed, "worker lost", running jobs cleaned up
    _insert_running_job(vid)
    _sql("UPDATE pipeline_runs SET pid = :p WHERE id = :r", p=dead, r=rid)
    r = service.get_run(run["id"])
    assert r["state"] == "failed" and r["error"]["error"] == "worker lost" and r["finished_at"]
    assert r["can"]["resume"] and "worker_lost" in [e["event"] for e in r["events"]]
    assert _sql("SELECT count(*) FROM processing_jobs WHERE document_version_id = :v AND status = 'running'",
                v=uuid.UUID(vid)).scalar() == 0
    # a lost run can be resumed (here: a real worker finishes it)
    assert service.resume(run["id"])["attempt"] == 2
    assert h.wait_state(run["id"], {"completed", "failed"})["state"] == "completed"


def test_worker_exit_without_final_state_and_lost_kill(version, h):
    from eidos.runs import service
    from eidos.ui_data import jobs

    vid = version(2)
    run = service.create_run(vid, stages=h.FAST_STAGES, launch=False)
    rid = uuid.UUID(run["id"])
    meta = jobs.log_dir() / "zz_runs_exit_test.json"
    meta.write_text(json.dumps({"pid": _dead_pid(), "exit_code": 1, "log": "", "version_id": vid}))
    try:
        _sql("UPDATE pipeline_runs SET state = 'running', pid = :p, job_id = 'zz_runs_exit_test', "
             "heartbeat_at = now() WHERE id = :r", p=_dead_pid(), r=rid)
        r = service.get_run(run["id"])  # the job recorded an exit code: lost at once, no 90 s wait
        assert r["state"] == "failed" and r["error"] == {"error": "worker exited", "exit_code": 1}
    finally:
        meta.unlink(missing_ok=True)
    # a kill whose worker vanished (API restarted mid-kill) ends killed
    _sql("UPDATE pipeline_runs SET state = 'killing', job_id = NULL, "
         "heartbeat_at = now() - interval '200 seconds' WHERE id = :r", r=rid)
    assert [x["state"] for x in service.list_runs(version_id=vid)] == ["killed"]
