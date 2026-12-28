"""Fixtures for the domain / knowledge-base / evaluation tests (work package D).

Own database (EIDOS_TEST_DATABASE_URL, e.g. eidos_test_rag_d), tmp storage, seeded config (the working-tree
domain / kb seed files always overwrite), synthetic versions built directly through the ORM (rag_d_synth).
No model endpoint is ever called: the classifier client is a fake.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_d")
_TMP = tempfile.mkdtemp(prefix="eidos_rag_d_")
os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
os.environ["EIDOS_STORAGE_ROOT"] = _TMP

import pytest

MY_SEEDS = ["domain/domain.yaml", "domain/prompts.yaml", "kb/kb.yaml"]


def _clear_caches() -> None:
    from eidos import storage
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None


@pytest.fixture(scope="session", autouse=True)
def rag_d_db():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    os.environ.pop("EIDOS_RUN_ID", None)
    _clear_caches()
    from eidos.db.session import init_db
    from eidos.registry import SEED_DIR, load_seed

    for attempt in range(3):
        try:
            init_db()
            break
        except Exception:
            if attempt == 2:
                raise
    load_seed()
    mine = Path(tempfile.mkdtemp(prefix="eidos_rag_d_seed_"))
    for rel in MY_SEEDS:
        dst = mine / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_DIR / rel, dst)
    load_seed(mine, overwrite=True)
    shutil.rmtree(mine, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _db_env(rag_d_db):
    """Other test packages in the same session may switch the database env; re-apply ours per test."""
    if os.environ.get("EIDOS_DATABASE_URL") != TEST_DB_URL:
        os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
        _clear_caches()
    yield


@pytest.fixture
def synth():
    """synth(label) -> ids of a fresh synthetic version (rag_d_synth.build_version); deleted afterwards."""
    from rag_d_synth import build_version, delete_documents

    made: list = []

    def _make(label: str = "d", **kw) -> dict:
        ids = build_version(label, **kw)
        made.append(ids["document_id"])
        return ids

    yield _make
    delete_documents(made)


def _set_classifier(active: bool):
    """Set the `classifier_llm` provider row; returns a restore function."""
    from sqlalchemy import select

    from eidos.db.models import ModelProvider
    from eidos.db.session import session_scope

    cols = ("active", "base_url", "model_name", "params")
    with session_scope() as s:
        row = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "classifier_llm"))
        saved = None if row is None else {c: getattr(row, c) for c in cols}
        if row is None:
            row = ModelProvider(provider_key="classifier_llm", kind="llm", adapter="openai_compatible")
            s.add(row)
        row.active, row.base_url, row.model_name = active, "http://classifier.invalid/v1", "fake-classifier-8b"
        row.params = {"model_size_b": 8}

    def restore():
        with session_scope() as s:
            r = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "classifier_llm"))
            if saved is None:
                s.delete(r)
            else:
                for k, v in saved.items():
                    setattr(r, k, v)
    return restore


@pytest.fixture
def active_classifier():
    """A fake, active `classifier_llm` provider row (no endpoint is ever reached: tests patch make_client)."""
    restore = _set_classifier(True)
    yield
    restore()


@pytest.fixture
def inactive_classifier():
    restore = _set_classifier(False)
    yield
    restore()
