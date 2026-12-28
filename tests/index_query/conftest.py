"""Fixtures for index/query tests: test DB, tmp storage, test_iq_* Qdrant collections, fake embedder, synthetic
knowledge set (pack -> 3 sections -> 8 TOC documents with typo titles, objects, a table, datasheet fields,
entities, references). The remote LLM is always mocked."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
_TMP = tempfile.mkdtemp(prefix="eidos_iq_store_")
os.environ["EIDOS_STORAGE_ROOT"] = _TMP
os.environ.setdefault("EIDOS_QDRANT_URL", "http://localhost:6333")

import sys

import pytest
from iq_helpers import FAKE_PROVIDER, PREFIX, build_kb, delete_kb

SEED_ROOT = Path(__file__).resolve().parents[2] / "config" / "seed"
EXPORT_TESTS = str(Path(__file__).resolve().parents[1] / "export")  # shared synthetic graph builder (graph_synth)
if EXPORT_TESTS not in sys.path:
    sys.path.append(EXPORT_TESTS)


def _clear_caches():
    from eidos import storage
    from eidos.db import session as sess
    from eidos.index import embedder, qdrant_store
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    qdrant_store.get_client.cache_clear()
    storage._default = None
    embedder._CACHE.clear()


def _drop_test_collections():
    from eidos.index.qdrant_store import get_client

    c = get_client()
    for col in c.get_collections().collections:
        if col.name.startswith(PREFIX):
            c.delete_collection(col.name)


@pytest.fixture(scope="session")
def db():
    _clear_caches()
    from sqlalchemy import select

    from eidos.db.models import ModelProvider
    from eidos.db.session import init_db, session_scope
    from eidos.registry import load_seed

    init_db()
    # Seed only the files this area depends on (other agents' seed files may be mid-edit); overwrite so the
    # current YAML is what the tests exercise.
    seed = Path(tempfile.mkdtemp(prefix="eidos_iq_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query", "graph"):  # graph = foundation edge taxonomy (add_edge in graph tests)
        shutil.copytree(SEED_ROOT / d, seed / d)
    load_seed(seed, overwrite=True)
    with session_scope() as s:
        p = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == FAKE_PROVIDER))
        if p is None:
            s.add(ModelProvider(provider_key=FAKE_PROVIDER, kind="embedding", adapter="fake",
                                model_name="fake-hash-64", params={"dim": 64, "distance": "Cosine", "batch_size": 16}))
    _drop_test_collections()
    yield
    _drop_test_collections()
    shutil.rmtree(seed, ignore_errors=True)
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="session")
def opts():
    return {"index": {"text_collection": f"{PREFIX}text", "toc_collection": f"{PREFIX}toc",
                      "embedding_provider": FAKE_PROVIDER}}


@pytest.fixture(autouse=True)
def no_remote_llm(monkeypatch):
    """Any call to the remote LLM fails loudly unless a test installs its own fake."""
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError

    def _blocked(self, *a, **k):
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)


@pytest.fixture(scope="session")
def kb(db, opts):
    from eidos.index.enrich import enrich_version
    from eidos.index.indexer import run_index

    ids = build_kb("main")
    ids["enrich_result"] = enrich_version(ids["version_id"])
    ids["index_result"] = run_index(ids["version_id"], overrides=opts["index"])
    yield ids
    # session-scoped teardown runs after every other test module; other suites (e.g. tests/ui) may have pointed
    # the shared settings at their own schema meanwhile - restore ours before cleaning up.
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    _clear_caches()
    delete_kb(ids)


@pytest.fixture(scope="module")
def gq(db):
    """Synthetic multi-view sheet version (tests/export/graph_synth.py) for graph retrieval tests."""
    from graph_synth import build_graph_version, delete_graph_version

    ids = build_graph_version("iq")
    yield ids
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    _clear_caches()
    delete_graph_version(ids)
