"""Fixtures for package C (Evidence agent + chat integration): own test database (eidos_test_rag_c), tmp storage,
only the seed files this package reads (profiles, providers, query, index, rag/agent.yaml). No model endpoint is
ever called: the agent gets a scripted fake chat client and a fake RetrievalService (rag_fakes.py)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_c")
_TMP = tempfile.mkdtemp(prefix="eidos_rag_c_store_")
ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
if str(Path(__file__).parent) not in sys.path:
    sys.path.append(str(Path(__file__).parent))

import pytest


def clear_caches():
    from eidos import storage
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage._default = None


def use_env():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    for k in ("EIDOS_LLM_BASE_URL", "EIDOS_LLM_MODEL", "EIDOS_LLM_API_KEY", "EIDOS_VLM_BASE_URL"):
        os.environ.pop(k, None)
    clear_caches()


@pytest.fixture(scope="session")
def db():
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_rag_c_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query"):
        shutil.copytree(SEED_ROOT / d, seed / d)
    (seed / "rag").mkdir()
    shutil.copy(SEED_ROOT / "rag" / "agent.yaml", seed / "rag" / "agent.yaml")
    load_seed(seed, overwrite=True)
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    yield
