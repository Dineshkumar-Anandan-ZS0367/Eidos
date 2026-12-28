"""Fixtures for the row-level BOQ agent (eidos.copilot.boq_agent): own test database (eidos_test_cop_boq, created when missing), tmp storage, the
profile / provider seed plus the whole copilot seed (orchestrator.yaml, query.yaml, compute.yaml ...). No model
endpoint is ever called: the OpenAI-compatible client is blocked and tests pass scripted fake chat clients;
retrieval is replaced through graph.OVERRIDES and model clients through boq_agent.runtime.OVERRIDES."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_boq")
_TMP = tempfile.mkdtemp(prefix="eidos_cop_boq_store_")
ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": _TMP, "EIDOS_UI_LOG_DIR": str(Path(_TMP) / "logs"),
       "EIDOS_RUN_HEARTBEAT_S": "0.3", "EIDOS_RUN_CHECKPOINT_TTL_S": "0.1", "EIDOS_COPILOT_RUN_LAUNCH": "inline"}


def clear_caches():
    from eidos import storage
    from eidos.copilot import caches, calc
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage._default = None
    caches.clear_snapshot_memo()
    calc.clear_policy_cache()


def use_env():
    os.environ.update(ENV)
    for k in ("EIDOS_LLM_BASE_URL", "EIDOS_LLM_MODEL", "EIDOS_LLM_API_KEY", "EIDOS_VLM_BASE_URL", "EIDOS_RUN_ID",
              "EIDOS_COPILOT_HOOKS"):
        os.environ.pop(k, None)
    clear_caches()


def _ensure_database(url: str) -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    u = make_url(url)
    eng = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            if not c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": u.database}).scalar():
                c.execute(text(f'CREATE DATABASE "{u.database}"'))
    finally:
        eng.dispose()


@pytest.fixture(scope="session")
def db():
    _ensure_database(TEST_DB_URL)
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_cop_boq_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    shutil.copytree(SEED_ROOT / "copilot", seed / "copilot")
    load_seed(seed, overwrite=True)  # the test database only
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from sqlalchemy import text

    from eidos.copilot import graph
    from eidos.db.session import session_scope
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    with session_scope() as s:  # every test plans afresh
        s.execute(text("DELETE FROM copilot_query_plan_cache"))
    from eidos.copilot.boq_agent import runtime

    for k in list(graph.OVERRIDES):
        monkeypatch.delitem(graph.OVERRIDES, k)
    for k in list(runtime.OVERRIDES):
        monkeypatch.delitem(runtime.OVERRIDES, k)
    yield


@pytest.fixture
def fake_chat():
    from boq_synth import FakeChat

    return FakeChat


@pytest.fixture(scope="module")
def el(db):
    """Module-wide synthetic electrical workbook: (workbook, {row: BoqRow})."""
    use_env()
    from boq_synth import build_workbook

    return build_workbook(f"mod{id(object())}")
