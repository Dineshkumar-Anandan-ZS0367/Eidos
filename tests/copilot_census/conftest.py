"""Fixtures for the Copilot census (eidos.copilot.census): own test DB (eidos_test_census), tmp storage, the copilot
seed only. Remote model calls are blocked; tests use scripted fake clients and synthetic page words."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_census")
_TMP = tempfile.mkdtemp(prefix="eidos_census_store_")
ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"


def clear_caches():
    from eidos import storage
    from eidos.copilot import caches
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage._default = None
    caches.clear_snapshot_memo()


def use_env():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    clear_caches()


@pytest.fixture(scope="session")
def db():
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_census_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    shutil.copytree(SEED_ROOT / "copilot", seed / "copilot")
    load_seed(seed, overwrite=True)
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from eidos.copilot import census
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    census.tag_index.cache_clear()
    yield
    getattr(census.tag_index, "cache_clear", lambda: None)()  # a test may have replaced it


@pytest.fixture(autouse=True)
def fresh_census_decisions():
    """Specs / allocations decided by one test never leak into the next (process-wide single-flight memory)."""
    from eidos.copilot import census

    census.reset_decisions()
    yield
    census.reset_decisions()
