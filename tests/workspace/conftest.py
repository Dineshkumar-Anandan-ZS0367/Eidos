"""Workspace tests (projects, chat attachments, Admin models, adapters, cross-model confirmation).

Own test database (EIDOS_TEST_DATABASE_URL, e.g. eidos_test_p), tmp storage + job log dir, seeded config, FastAPI
TestClient. Synthetic data only; no remote model is ever called (httpx MockTransport / monkeypatched clients), no
background process is started (jobs.launch is faked)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tests" / "export", ROOT / "tests" / "api", Path(__file__).parent):
    if str(_d) not in sys.path:
        sys.path.append(str(_d))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_p")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = Path(tempfile.mkdtemp(prefix="eidos_ws_test_"))
STORE, LOGS = _TMP / "store", _TMP / "logs"
MODEL_ENV = [f"EIDOS_{r}_{f}" for r in ("LLM", "VLM", "VERIFIER") for f in ("API_STYLE", "BASE_URL", "MODEL",
                                                                              "API_KEY")] + \
    ["EIDOS_DOCLING_URL", "EIDOS_DOCLING_API_KEY", "EIDOS_SECRET_KEY"]
MY_SEEDS = ["providers.yaml", "profiles.yaml", "prompts/confirm.yaml", "query/prompts.yaml"]


def clear_caches() -> None:
    from eidos import storage
    from eidos.api import common
    from eidos.api.settings import get_api_settings
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    get_api_settings.cache_clear()
    common.stage_defs.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None


def use_env() -> None:
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = str(STORE)
    os.environ["EIDOS_UI_LOG_DIR"] = str(LOGS)
    os.environ["EIDOS_API_KEY"] = ""
    os.environ.pop("EIDOS_API_CORS_ORIGINS", None)
    for k in MODEL_ENV:
        os.environ.pop(k, None)
    clear_caches()


def reseed() -> None:
    """Providers / profiles / my prompts back to the seed (undoes Admin edits made by a test)."""
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_ws_seed_"))
    for rel in MY_SEEDS:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_ROOT / rel, d / rel)
    load_seed(d, overwrite=True)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def ws_db():
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    load_seed(SEED_ROOT)  # everything that is missing (taxonomies, rulesets, prompts)
    reseed()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_env(ws_db, monkeypatch):
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)  # the developer's .env must not leak in
    use_env()
    yield
    use_env()


@pytest.fixture()
def client(ws_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture()
def restore_config(ws_db):
    """Snapshot of the generic profile versions + app_secrets; restored (and providers reseeded) afterwards."""
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        top = s.execute(text("SELECT coalesce(max(version), 0) FROM processing_profiles "
                             "WHERE profile_key = 'generic'")).scalar()
        active = [r[0] for r in s.execute(text("SELECT id FROM processing_profiles WHERE profile_key = 'generic' "
                                               "AND active"))]
        secrets = {r[0] for r in s.execute(text("SELECT name FROM app_secrets"))}
    yield
    use_env()
    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET processing_profile_id = NULL WHERE processing_profile_id IN "
                       "(SELECT id FROM processing_profiles WHERE profile_key = 'generic' AND version > :v)"),
                  {"v": top})
        s.execute(text("DELETE FROM processing_profiles WHERE profile_key = 'generic' AND version > :v"), {"v": top})
        if active:
            s.execute(text("UPDATE processing_profiles SET active = (id = ANY(:a)) WHERE profile_key = 'generic'"),
                      {"a": active})
        for r in s.execute(text("SELECT name FROM app_secrets")).all():
            if r[0] not in secrets:
                s.execute(text("DELETE FROM app_secrets WHERE name = :n"), {"n": r[0]})
    reseed()


@pytest.fixture()
def fake_launch(monkeypatch):
    """jobs.launch replaced: writes a job .json whose pid is this test process. Nothing runs."""
    from eidos.ui_data import jobs

    launched: list[dict] = []

    def _launch(args, *, label, version_id=None, cwd=None, python=None):
        d = jobs.log_dir()
        stem = f"t{uuid.uuid4().hex[:12]}_{label}"
        log_path, meta_path = d / f"{stem}.log", d / f"{stem}.json"
        log_path.write_text(f"$ {jobs.display_command(args)}\nline 1\n")
        meta = {"label": label, "version_id": version_id, "args": args, "command": jobs.display_command(args),
                "log": str(log_path), "meta": str(meta_path), "started_at": "2026-12-02T10:00:00",
                "pid": os.getpid(), "exit_code": None, "finished_at": None}
        meta_path.write_text(json.dumps(meta))
        launched.append(meta)
        return meta

    monkeypatch.setattr(jobs, "launch", _launch)
    yield launched
    for m in launched:  # leave nothing "running"
        p = Path(m["meta"])
        if p.exists():
            cur = json.loads(p.read_text())
            if cur.get("exit_code") is None:
                cur.update(exit_code=0, finished_at="2026-12-02T10:01:00")
                p.write_text(json.dumps(cur))
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:  # runs created through Agent R's service: close them
        s.execute(text("UPDATE pipeline_runs SET state = 'killed', finished_at = now() "
                       "WHERE state IN ('queued', 'running', 'pausing', 'paused', 'killing')"))


def set_status(vid: str, status: str) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET status = :st WHERE id = :v"), {"st": status, "v": vid})


@pytest.fixture()
def status():
    return set_status
