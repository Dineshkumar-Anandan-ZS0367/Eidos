"""Fixtures for the Evidence pipeline v2 (eidos.rag.understand / fanout / consolidate / pipeline_v2): own test
database (eidos_test_rag_pipeline, created when missing), tmp storage, only the seed files these modules read
(profiles, providers, index, query, rag/agent.yaml, rag/pipeline_v2.yaml, copilot census + aliases). No model
endpoint is ever called: scripted fake chat clients and a fake RetrievalService (rag_agent/rag_fakes.py +
pipeline_fakes.py)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_pipeline")
_TMP = tempfile.mkdtemp(prefix="eidos_rag_pipeline_store_")
ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
for d in (Path(__file__).parent, Path(__file__).parent.parent / "rag_agent"):
    if str(d) not in sys.path:
        sys.path.append(str(d))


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
    seed = Path(tempfile.mkdtemp(prefix="eidos_rag_pipeline_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query", "copilot"):
        shutil.copytree(SEED_ROOT / d, seed / d)
    (seed / "rag").mkdir()
    for f in ("agent.yaml", "pipeline_v2.yaml"):
        shutil.copy(SEED_ROOT / "rag" / f, seed / "rag" / f)
    load_seed(seed, overwrite=True)
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.rag import understand
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    understand.clear_cache()
    yield
