"""Fixtures for package A (evidence mapping + retrieval service): own test DB (eidos_test_rag_a), tmp storage,
test_rag_a_* Qdrant collections (only those are ever deleted), the fake hashing embedder, two identical synthetic
knowledge sets (tests/index_query/iq_helpers.build_kb, for version isolation) and the synthetic multi-view sheet
version (tests/export/graph_synth). The visual store (package V) and the remote LLM are always faked."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types
import uuid
from pathlib import Path

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_a")
os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
_TMP = tempfile.mkdtemp(prefix="eidos_rag_a_store_")
os.environ["EIDOS_STORAGE_ROOT"] = _TMP
os.environ.setdefault("EIDOS_QDRANT_URL", "http://localhost:6333")

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tests" / "export", ROOT / "tests" / "index_query"):  # graph_synth, iq_helpers (shared)
    if str(_d) not in sys.path:
        sys.path.append(str(_d))

import pytest

PREFIX = "test_rag_a_"
FAKE_PROVIDER = "test_rag_a_fake_embedding"
SEED_ROOT = ROOT / "config" / "seed"
VISUAL_COL = f"{PREFIX}visual"


def clear_caches():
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
    seed = Path(tempfile.mkdtemp(prefix="eidos_rag_a_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    for d in ("index", "query", "graph"):
        shutil.copytree(SEED_ROOT / d, seed / d)
    (seed / "rag").mkdir()
    shutil.copy(SEED_ROOT / "rag" / "retrieval.yaml", seed / "rag" / "retrieval.yaml")  # only package A's file
    load_seed(seed, overwrite=True)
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
    """Own DB settings for every test; remote LLM blocked; visual store faked (returns nothing unless a test
    installs hits) so package V's real ColQwen client is never reached."""
    if os.environ.get("EIDOS_DATABASE_URL") != TEST_DB_URL:
        use_env()
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError

    def _blocked(self, *a, **k):
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    fake = types.ModuleType("eidos.rag.visual_store")
    fake.calls = []
    fake.hits = []

    def search_visual(query_text, *, version_ids, filters=None, top_k=10, text_page_ids=None):
        fake.calls.append({"query": query_text, "version_ids": list(version_ids), "filters": filters,
                           "top_k": top_k, "text_page_ids": list(text_page_ids or [])})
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


def _index(vid, opts):
    from eidos.index.indexer import run_index

    r = run_index(vid, overrides=opts["index"])
    assert r.ok, r.message
    return r


@pytest.fixture(scope="session")
def kb(db, opts):
    from iq_helpers import build_kb, delete_kb

    ids = build_kb("rag_a_main")
    ids["index_result"] = _index(ids["version_id"], opts)
    yield ids
    use_env()
    delete_kb(ids)


@pytest.fixture(scope="session")
def kb2(db, opts):
    """An identical second version (same texts / identifiers) - must never leak into kb's results."""
    from iq_helpers import build_kb, delete_kb

    ids = build_kb("rag_a_other")
    ids["index_result"] = _index(ids["version_id"], opts)
    yield ids
    use_env()
    delete_kb(ids)


@pytest.fixture(scope="session")
def gq(db, opts):
    """graph_synth version + a legend region / legend_entry (EXPLAINS_SYMBOL_TYPE -> tag), an object without a
    bbox, a cross-sheet CONTINUES_TO edge; text-indexed."""
    from graph_synth import STAGE, bb, build_graph_version, delete_graph_version

    from eidos.db.models import InformationObject, ObjectEvidence, Region
    from eidos.db.session import session_scope
    from eidos.graph import EdgeEvidence, add_edge
    from eidos.ids import stable_id

    ids = build_graph_version("rag_a")
    vid = ids["version_id"]
    p1, p2 = ids["pages"][1], ids["pages"][2]
    with session_scope() as s:
        leg = Region(id=stable_id("region", p1, STAGE, "legend"), page_id=p1, document_version_id=vid,
                     region_type="legend", label="LEGEND", bbox_normalized=bb(.82, .5, .98, .9),
                     detector="rules:segment", metadata_={"stage": STAGE})
        s.add(leg)
        s.flush()
        ids["regions"]["legend"] = leg.id
        doc_id = ids["document_id"]

        def obj(key, page, otype, content, bbox, region=None):
            o = InformationObject(id=stable_id("object", page, STAGE, key), document_id=doc_id,
                                  document_version_id=vid, page_id=page, region_id=region, object_type=otype,
                                  normalized_type=otype, status="observed", content_text=content,
                                  normalized_text=content.lower(), bbox_normalized=bbox, extraction_method="rules",
                                  confidence=0.9, metadata_={"stage": STAGE})
            s.add(o)
            s.flush()
            if bbox:
                s.add(ObjectEvidence(id=stable_id("evidence", o.id), information_object_id=o.id, document_id=doc_id,
                                     document_version_id=vid, page_id=page, region_id=region, evidence_type="bbox",
                                     bbox_normalized=bbox, source_text=content, extraction_method="rules"))
            ids["objects"][key] = o.id
            return o

        le = obj("legend_entry", p1, "legend_entry", "PUMP SYMBOL - centrifugal pump", bb(.83, .55, .97, .6),
                 region=leg.id)
        obj("no_bbox", p2, "note", "GENERAL NOTE without location", None)
        cont = obj("match_line", p2, "callout", "MATCH LINE CONTINUED ON SHEET 1", bb(.9, .1, .98, .2))
        e = add_edge(s, version_id=vid, rel_type="EXPLAINS_SYMBOL_TYPE", src=("object", le.id),
                     tgt=("object", ids["objects"]["tag"]), stage=STAGE, page_id=p1,
                     evidence=EdgeEvidence(page_id=p1, rule="synth:legend"))
        ids["edges"]["legend_explains"] = e.id
        e = add_edge(s, version_id=vid, rel_type="CONTINUES_TO", src=("object", cont.id),
                     tgt=("region", ids["regions"]["plan"]), stage=STAGE, page_id=p2, method="vlm", confidence=0.8,
                     evidence=EdgeEvidence(page_id=p2, rule="synth:match_line"))
        ids["edges"]["match_line"] = e.id
    ids["index_result"] = _index(vid, opts)
    yield ids
    use_env()
    delete_graph_version(ids)


@pytest.fixture
def svc_for(opts):
    def make(*vids, **kw):
        from eidos.rag.retrieval_service import RetrievalService

        return RetrievalService([str(v) for v in vids], options={"index": opts["index"], **kw})
    return make


def new_id() -> str:
    return str(uuid.uuid4())
