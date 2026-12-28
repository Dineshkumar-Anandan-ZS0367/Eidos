"""Fixtures for package Q (query planning, retrieval, adjudication, investigation): own test DB (eidos_test_cop_q),
tmp storage, cop_q_* Qdrant collections (only those are ever deleted), the fake hashing embedder, a synthetic
processed corpus (copq_synth). Remote LLM / VLM calls are blocked; the visual store is faked; tests use scripted
fake clients only."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
import uuid
from pathlib import Path

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_q")
_TMP = tempfile.mkdtemp(prefix="eidos_cop_q_store_")
os.environ.setdefault("EIDOS_QDRANT_URL", "http://localhost:6333")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

import pytest

PREFIX = "cop_q_"
FAKE_PROVIDER = "cop_q_fake_embedding"
SEED_ROOT = ROOT / "config" / "seed"


def clear_caches():
    from eidos import storage
    from eidos.copilot import caches
    from eidos.db import session as sess
    from eidos.index import embedder, qdrant_store
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    qdrant_store.get_client.cache_clear()
    storage._default = None
    embedder._CACHE.clear()
    caches.clear_snapshot_memo()


def use_env():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    clear_caches()


def _drop_own_collections():
    from eidos.index.qdrant_store import get_client

    c = get_client()
    for col in c.get_collections().collections:
        if col.name.startswith(PREFIX):  # never anything else on the shared Qdrant
            c.delete_collection(col.name)


@pytest.fixture(scope="session")
def db():
    use_env()
    from sqlalchemy import select

    from eidos.db.models import ModelProvider
    from eidos.db.session import init_db, session_scope
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_cop_q_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query", "graph"):
        shutil.copytree(SEED_ROOT / d, seed / d)
    (seed / "rag").mkdir()
    shutil.copy(SEED_ROOT / "rag" / "retrieval.yaml", seed / "rag" / "retrieval.yaml")
    (seed / "copilot").mkdir()
    shutil.copy(SEED_ROOT / "copilot" / "query.yaml", seed / "copilot" / "query.yaml")  # only package Q's file
    load_seed(seed, overwrite=True)
    from sqlalchemy import text

    with session_scope() as s:  # own test DB: start every session with empty Q caches
        s.execute(text("DELETE FROM copilot_query_plan_cache"))
        s.execute(text("DELETE FROM copilot_retrieval_cache"))
    with session_scope() as s:
        if s.scalar(select(ModelProvider).where(ModelProvider.provider_key == FAKE_PROVIDER)) is None:
            s.add(ModelProvider(provider_key=FAKE_PROVIDER, kind="embedding", adapter="fake",
                                model_name="fake-hash-64", params={"dim": 64, "distance": "Cosine", "batch_size": 16}))
    _drop_own_collections()
    yield
    use_env()
    _drop_own_collections()
    shutil.rmtree(seed, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env_and_fakes(monkeypatch):
    """Own DB settings for every test; remote LLM blocked; visual store faked (no hits unless a test installs
    some)."""
    if os.environ.get("EIDOS_DATABASE_URL") != TEST_DB_URL or os.environ.get("EIDOS_STORAGE_ROOT") != _TMP:
        use_env()
    from eidos.copilot import caches

    caches.clear_snapshot_memo()
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError

    def _blocked(self, *a, **k):
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    fake = types.ModuleType("eidos.rag.visual_store")
    fake.calls = []
    fake.hits = []

    def search_visual(query_text, *, version_ids, filters=None, top_k=10, text_page_ids=None):
        fake.calls.append({"query": query_text, "version_ids": list(version_ids), "filters": filters})
        return list(fake.hits)[:top_k]

    fake.search_visual = search_visual
    fake.visual_available = lambda version_ids: bool(fake.hits)
    monkeypatch.setitem(sys.modules, "eidos.rag.visual_store", fake)
    import eidos.rag as rag_pkg

    monkeypatch.setattr(rag_pkg, "visual_store", fake, raising=False)
    yield fake


@pytest.fixture(scope="session")
def opts():
    return {"index": {"text_collection": f"{PREFIX}text", "toc_collection": f"{PREFIX}toc",
                      "embedding_provider": FAKE_PROVIDER}}


@pytest.fixture(scope="session")
def corpus(db, opts):
    from copq_synth import build_corpus, delete_corpus

    from eidos.index.indexer import run_index

    ids = build_corpus("main")
    r = run_index(ids["version_id"], overrides=opts["index"])
    assert r.ok, r.message
    yield ids
    use_env()
    delete_corpus(ids)


@pytest.fixture
def svc(opts, corpus):
    from eidos.rag.retrieval_service import RetrievalService

    return RetrievalService([str(corpus["version_id"])], options={"index": opts["index"]})


# ---------------------------------------------------------------------------------------------- fakes
class FakeChat:
    """Scripted chat client (Eidos .chat() interface). replies: dicts / strings / Exceptions / callables
    (messages, schema) -> reply, consumed in order; `default` afterwards."""

    def __init__(self, replies=(), default=None, model_name="fake-llm-1"):
        self.replies = list(replies)
        self.default = default
        self.model_name = model_name
        self.calls: list[dict] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        from eidos.providers.openai_compat import ChatResult

        self.calls.append({"messages": messages, "schema": json_schema, "schema_name": schema_name})
        r = self.replies.pop(0) if self.replies else self.default
        if callable(r):
            r = r(messages, json_schema)
        if isinstance(r, Exception):
            raise r
        if r is None:
            raise RuntimeError("no scripted reply")
        content = json.dumps(r) if isinstance(r, dict) else str(r)
        return ChatResult(content, r if isinstance(r, dict) else None, {}, self.model_name, 0.01, 1)


@pytest.fixture
def fake_chat():
    return FakeChat


def make_req(**kw):
    from eidos.copilot.contracts import EngineeringRequirementModel

    base = {"id": str(uuid.uuid4()), "workbook_id": str(uuid.uuid4()), "sheet_name": "Sheet1", "source_row": 10,
            "source_cells": {"description": "B10", "target": "D10"}, "discipline": None, "item_code": "1",
            "description_raw": "PVC door", "description_normalized": None, "unit_raw": "Nos",
            "unit_normalized": None, "dimension": {}, "parent_context": [], "attributes": {}, "remarks": None,
            "existing": None, "target": {"field": "quantity", "cell": "D10", "writable": True}}
    base.update(kw)
    return EngineeringRequirementModel(**base)


@pytest.fixture
def req_factory():
    return make_req
