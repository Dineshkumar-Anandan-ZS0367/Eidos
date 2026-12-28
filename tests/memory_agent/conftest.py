"""Package A of agent memory (Evidence agent + chat): own test database (EIDOS_TEST_DATABASE_URL, default
eidos_test_mem_a), tmp storage, only the seed files this package reads (profiles, providers, index, query,
rag/agent.yaml). No model endpoint is ever called: the agent gets the scripted fake chat client and fake
RetrievalService of tests/rag_agent/rag_fakes.py. Synthetic data only."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
for _d in (ROOT / "tests" / "rag_agent", Path(__file__).parent):
    if str(_d) not in sys.path:
        sys.path.append(str(_d))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_mem_a")
from mem_a_support import restore_profile, set_memory

_TMP = Path(tempfile.mkdtemp(prefix="eidos_mem_a_"))
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
       "EIDOS_UI_LOG_DIR": str(_TMP / "logs"), "EIDOS_API_KEY": ""}
MODEL_ENV = [f"EIDOS_{r}_{f}" for r in ("LLM", "VLM", "VERIFIER") for f in ("API_STYLE", "BASE_URL", "MODEL",
                                                                              "API_KEY")]


def clear_caches() -> None:
    from eidos import storage
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage._default = None
    try:
        from eidos.api.settings import get_api_settings

        get_api_settings.cache_clear()
    except ImportError:
        pass


def use_env() -> None:
    os.environ.update(ENV)
    os.environ.pop("EIDOS_API_CORS_ORIGINS", None)
    for k in MODEL_ENV:
        os.environ.pop(k, None)
    clear_caches()


@pytest.fixture(scope="session")
def db():
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_mem_a_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query"):
        shutil.copytree(SEED_ROOT / d, seed / d)
    (seed / "rag").mkdir()
    shutil.copy(SEED_ROOT / "rag" / "agent.yaml", seed / "rag" / "agent.yaml")
    load_seed(seed, overwrite=True)
    shutil.rmtree(seed, ignore_errors=True)
    from sqlalchemy import delete

    from eidos.db.models import AgentMemoryEntry
    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(delete(AgentMemoryEntry))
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


@pytest.fixture()
def clean_memory(db):
    from sqlalchemy import delete

    from eidos.db.models import AgentMemoryEntry
    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(delete(AgentMemoryEntry))
    yield
    with session_scope() as s:
        s.execute(delete(AgentMemoryEntry))


@pytest.fixture()
def memory_on(clean_memory):
    """The profile switch memory.enabled = true (what Admin > Processing writes), restored afterwards."""
    before = set_memory(enabled=True)
    yield
    restore_profile(before)


@pytest.fixture()
def version(db) -> dict:
    """A synthetic document + version row (pack scope = the document id)."""
    from eidos.db.models import Document, DocumentVersion
    from eidos.db.session import session_scope

    with session_scope() as s:
        d = Document(filename=f"synthetic-{uuid.uuid4().hex[:6]}.pdf", checksum_sha256=uuid.uuid4().hex,
                     storage_uri="file://none", size_bytes=1)
        s.add(d)
        s.flush()
        v = DocumentVersion(document_id=d.id, checksum=d.checksum_sha256, source_uri="file://none", status="ready")
        s.add(v)
        s.flush()
        return {"document_id": str(d.id), "version_id": str(v.id)}


@pytest.fixture()
def client(db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c
