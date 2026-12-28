"""Foundation tests for eidos.memory.service: own database (EIDOS_TEST_DATABASE_URL, default eidos_test_mem_core)."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_mem_core")
_TMP = Path(tempfile.mkdtemp(prefix="eidos_mem_core_"))
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
       "EIDOS_UI_LOG_DIR": str(_TMP / "logs"), "EIDOS_API_KEY": ""}
_SAVED = {k: os.environ.get(k) for k in ENV}


def _clear() -> None:
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()


@pytest.fixture(scope="module", autouse=True)
def mem_db():
    os.environ.update(ENV)
    _clear()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    load_seed(SEED_ROOT / "profiles.yaml", overwrite=True)
    from sqlalchemy import delete

    from eidos.db.models import AgentMemoryEntry
    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(delete(AgentMemoryEntry))
    yield
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    _clear()
    shutil.rmtree(_TMP, ignore_errors=True)
