"""Runs tests: own database (EIDOS_TEST_DATABASE_URL, e.g. eidos_test_r), tmp storage + job logs, seeded config,
synthetic multi-page PDFs, real detached worker subprocesses running fast local stages (register_pages, render,
triage) plus the slow synthetic stage of runs_fake_stage (registered only here)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_r")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = Path(tempfile.mkdtemp(prefix="eidos_runs_test_"))
STORE, LOGS, CALLS = _TMP / "store", _TMP / "logs", _TMP / "calls.jsonl"
FAST_STAGES = ["register_pages", "render", "triage"]
RUN_STAGES = [*FAST_STAGES, "slow_pages"]

ENV = {
    "EIDOS_DATABASE_URL": TEST_DB_URL,
    "EIDOS_STORAGE_ROOT": str(STORE),
    "EIDOS_UI_LOG_DIR": str(LOGS),
    "EIDOS_API_KEY": "",
    "EIDOS_RUN_EXTRA_STAGES": "runs_fake_stage",
    "EIDOS_RUN_HEARTBEAT_S": "0.5",
    "EIDOS_RUN_CHECKPOINT_TTL_S": "0.3",
    "EIDOS_RUN_KILL_GRACE_S": "3",
    "EIDOS_TEST_RUNS_CALLS": str(CALLS),
    "EIDOS_TEST_SLOW_S": "0.05",
    "PYTHONPATH": os.pathsep.join([str(HERE), *[p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
                                                 if p]]),
}
_SAVED = {k: os.environ.get(k) for k in [*ENV, "EIDOS_RUN_ID", "EIDOS_TEST_IGNORE_TERM"]}


def clear_caches() -> None:
    from eidos import storage
    from eidos.api import common
    from eidos.api.settings import get_api_settings
    from eidos.db import session
    from eidos.runs import snapshot
    from eidos.settings import get_settings

    get_settings.cache_clear()
    get_api_settings.cache_clear()
    common.stage_defs.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    snapshot.clear_cache()


def apply_env() -> None:
    os.environ.update(ENV)
    os.environ.pop("EIDOS_RUN_ID", None)
    os.environ.pop("EIDOS_TEST_IGNORE_TERM", None)
    clear_caches()


def _restore_env() -> None:
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _seed() -> None:
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_runs_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, d / f)
    for sub in ("ingest", "prompts"):
        shutil.copytree(SEED_ROOT / sub, d / sub)
    load_seed(d, overwrite=True)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def _runs_db_session():
    apply_env()
    from eidos.db.session import init_db

    init_db()
    _seed()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="module")
def runs_db(_runs_db_session):
    """Per test module: env + the slow test stage registered; both removed again afterwards so nothing
    leaks into other test packages (they run later in the same session)."""
    apply_env()
    import runs_fake_stage

    from eidos.pipeline import stages as st

    st.stage(runs_fake_stage.STAGE, runs_fake_stage.ORDER, "Slow synthetic pages (tests)")(
        runs_fake_stage.slow_pages)
    clear_caches()
    yield
    _kill_leftovers()
    st._REGISTRY.pop(runs_fake_stage.STAGE, None)
    _restore_env()
    clear_caches()


@pytest.fixture(autouse=True)
def _env(runs_db):
    apply_env()
    CALLS.unlink(missing_ok=True)
    yield
    _kill_leftovers()
    apply_env()


def _kill_leftovers() -> None:
    """No worker may outlive a test."""
    try:
        from eidos.runs import service

        for r in service.list_runs(active=True, refresh=False):
            if r["state"] in service.LIVE_STATES or r["state"] == "paused":
                try:
                    service.kill(r["id"], grace=1.0)
                except service.RunError:
                    pass
    except Exception as e:  # noqa: BLE001
        print("cleanup failed:", e)


# ------------------------------------------------------------------------------------------ helpers
def make_pdf(path: Path, pages: int) -> Path:
    import pymupdf

    doc = pymupdf.open()
    doc.set_metadata({"subject": f"eidos-runs-test-{uuid.uuid4()}"})  # unique checksum
    for i in range(pages):
        p = doc.new_page(width=595, height=842)
        p.insert_text((60, 80), f"SYNTHETIC RUN TEST PAGE {i + 1}", fontsize=14)
        for k in range(8):
            p.insert_text((60, 140 + 18 * k), f"Line {k} of synthetic text for page {i + 1}.", fontsize=10)
        p.insert_text((455, 822), f"Page {i + 1} of {pages}", fontsize=9)
    doc.save(path)
    doc.close()
    return path


@pytest.fixture()
def version(runs_db):
    """Factory: a registered synthetic PDF with n pages -> version id (str). Deleted afterwards."""
    from eidos.ingest import register_document

    made: list[str] = []

    def _make(pages: int = 6) -> str:
        src = make_pdf(_TMP / f"doc_{uuid.uuid4().hex[:8]}.pdf", pages)
        vid = str(register_document(src, title="Run test"))
        made.append(vid)
        return vid

    yield _make
    _kill_leftovers()
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        for vid in made:
            s.execute(text("DELETE FROM documents WHERE id IN (SELECT document_id FROM document_versions "
                           "WHERE id = :v)"), {"v": vid})


def wait_for(fn, timeout: float = 60.0, step: float = 0.1, what: str = "condition"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {what}; last={last!r}")


def wait_state(run_id: str, states: set[str] | str, timeout: float = 60.0) -> dict:
    from eidos.runs import service

    states = {states} if isinstance(states, str) else set(states)
    def _check():
        x = service.get_run(run_id)
        return x if x["state"] in states else None

    return wait_for(_check, timeout=timeout, what=f"run {run_id} in {states}")


def page_status_counts(vid: str, stage: str) -> Counter:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        rows = s.execute(text("SELECT stage_status ->> :st FROM pages WHERE document_version_id = :v"),
                         {"st": stage, "v": vid}).scalars().all()
    return Counter(rows)


def calls(vid: str | None = None) -> list[dict]:
    if not CALLS.exists():
        return []
    out = [json.loads(x) for x in CALLS.read_text().splitlines() if x.strip()]
    return [c for c in out if vid is None or c["version_id"] == vid]


def worker_pids(run: dict) -> int | None:
    from eidos.db.models import PipelineRun
    from eidos.db.session import session_scope

    with session_scope() as s:
        return s.get(PipelineRun, uuid.UUID(run["id"])).pid


@pytest.fixture()
def h():
    """Helpers as a fixture (avoids importing conftest by name)."""
    from types import SimpleNamespace

    return SimpleNamespace(wait_for=wait_for, wait_state=wait_state, page_status_counts=page_status_counts,
                           calls=calls, pgid=worker_pids, RUN_STAGES=RUN_STAGES, FAST_STAGES=FAST_STAGES,
                           CALLS=CALLS, TMP=_TMP)


@pytest.fixture()
def client(runs_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c
