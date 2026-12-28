"""Fixtures for export tests: own test DB (EIDOS_TEST_DATABASE_URL), seeded graph/query config, one synthetic graph
version built through the ORM + eidos.graph.add_edge (tests/export/graph_synth.py). No documents, no remote calls."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
SEED_ROOT = Path(__file__).resolve().parents[2] / "config" / "seed"
_TMP = tempfile.mkdtemp(prefix="eidos_export_store_")


def use_test_db() -> None:
    """Point settings at the test DB / tmp storage (other suites may have switched them) and drop caches."""
    from eidos import storage
    from eidos.db import session
    from eidos.settings import get_settings

    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None


def seed_graph_config() -> None:
    """Foundation edge taxonomy + query/export config (own files only; others may be mid-edit)."""
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_export_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, d / f)
    for sub in ("graph", "query", "index"):
        shutil.copytree(SEED_ROOT / sub, d / sub)
    load_seed(d, overwrite=True)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def export_db():
    use_test_db()
    from eidos.db.session import init_db

    init_db()
    seed_graph_config()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_db():
    if os.environ.get("EIDOS_DATABASE_URL") != TEST_DB_URL or os.environ.get("EIDOS_STORAGE_ROOT") != _TMP:
        use_test_db()
    yield


@pytest.fixture(scope="module")
def gv(export_db):
    from graph_synth import build_graph_version, delete_graph_version

    ids = build_graph_version("export")
    yield ids
    use_test_db()
    delete_graph_version(ids)
