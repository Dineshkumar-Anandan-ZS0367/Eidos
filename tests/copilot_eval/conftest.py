"""Fixtures for Phase 6/7 (spec statuses, confidence factors, budgets, evaluation harness): own test database
(eidos_test_cop_eval, created when missing), tmp storage, the profile / provider seed plus the whole copilot seed
(status.yaml brings copilot_status / copilot_evaluation). No model endpoint is ever called."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_eval")
_TMP = tempfile.mkdtemp(prefix="eidos_cop_eval_store_")
ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": _TMP, "EIDOS_UI_LOG_DIR": str(Path(_TMP) / "logs"),
       "EIDOS_COPILOT_RUN_LAUNCH": "inline"}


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
    seed = Path(tempfile.mkdtemp(prefix="eidos_cop_eval_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    shutil.copytree(SEED_ROOT / "copilot", seed / "copilot")
    load_seed(seed, overwrite=True)  # the test database only
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from eidos.copilot import budget
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    budget.Budget.reset()
    yield
    budget.Budget.reset()


@pytest.fixture
def override_ruleset():
    """Insert a higher active version of a ruleset (deep-merged over the defaults); removed afterwards."""
    from sqlalchemy import delete

    from eidos.copilot.calc import clear_policy_cache
    from eidos.db.models import ConfigRuleSet
    from eidos.db.session import session_scope

    made = []

    def _set(key: str, then: dict, version: int = 900):
        with session_scope() as s:
            s.execute(delete(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key, ConfigRuleSet.version == version))
            s.add(ConfigRuleSet(ruleset_key=key, version=version, active=True, description="test override",
                                rules=[{"id": "override", "then": then}]))
        made.append((key, version))
        clear_policy_cache()

    yield _set
    with session_scope() as s:
        for key, version in made:
            s.execute(delete(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key, ConfigRuleSet.version == version))
    clear_policy_cache()
