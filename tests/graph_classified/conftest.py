"""Classified graph tests (agent G): own test DB (EIDOS_TEST_DATABASE_URL, default eidos_test_g), seeded graph
config (incl. config/seed/graph/classified.yaml), one synthetic version = tests/export/graph_synth + the extra
page-1 content of classified_synth.py. Synthetic data only; no documents, no remote calls."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tests" / "export", Path(__file__).parent):
    if str(_d) not in sys.path:
        sys.path.append(str(_d))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_g")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = tempfile.mkdtemp(prefix="eidos_classified_store_")


def use_test_db() -> None:
    from eidos import storage
    from eidos.api import common
    from eidos.api.settings import get_api_settings
    from eidos.db import session
    from eidos.settings import get_settings
    from eidos.ui_data import classified

    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    os.environ["EIDOS_API_KEY"] = ""
    get_settings.cache_clear()
    get_api_settings.cache_clear()
    common.stage_defs.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    classified.reset_config()


def _seed() -> None:
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_classified_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, d / f)
    for sub in ("graph", "query", "index"):
        shutil.copytree(SEED_ROOT / sub, d / sub)
    shutil.copy(SEED_ROOT / "extract" / "taxonomy.yaml", d / "taxonomy.yaml")  # entity_type labels
    load_seed(d, overwrite=True)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def cg_db():
    use_test_db()
    from eidos.db.session import init_db

    init_db()
    _seed()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_db(cg_db):
    if os.environ.get("EIDOS_DATABASE_URL") != TEST_DB_URL or os.environ.get("EIDOS_STORAGE_ROOT") != _TMP:
        use_test_db()
    yield


@pytest.fixture(scope="module")
def cv(cg_db):
    """The synthetic classified version: graph_synth ids + classified_synth extras."""
    from classified_synth import build_classified_version, delete_classified_version

    use_test_db()
    ids = build_classified_version()
    yield ids
    use_test_db()
    delete_classified_version(ids)


@pytest.fixture()
def client(cg_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c
