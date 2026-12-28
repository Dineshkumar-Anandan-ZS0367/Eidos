"""Fixtures for the usage telemetry package (eidos.usage + /api/usage): own test database (eidos_test_usage, created
when missing), tmp storage, no seed beyond the tables. No model endpoint is ever called: provider clients get an
httpx MockTransport."""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_usage")
_TMP = tempfile.mkdtemp(prefix="eidos_usage_store_")


def clear_caches():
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


def use_env():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    os.environ["EIDOS_API_KEY"] = ""
    os.environ.pop("EIDOS_USAGE_DISABLED", None)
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
    from eidos import usage

    usage.FLUSH_S = 3600.0  # tests write with usage.flush(); the background writer stays idle
    _ensure_database(TEST_DB_URL)
    use_env()
    from eidos.db.session import init_db

    init_db()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from sqlalchemy import text

    from eidos import usage
    from eidos.db.session import session_scope
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()
    usage.flush()
    usage.discard()
    with session_scope() as s:
        s.execute(text("TRUNCATE usage_events, chat_sessions, query_logs, pipeline_runs, copilot_query_plan_cache, "
                       "copilot_retrieval_cache, copilot_runs, vector_index_references, extraction_runs, documents "
                       "CASCADE"))
    monkeypatch.setattr(usage, "_default", {})
    yield
    usage.discard()


@pytest.fixture
def events():
    """Flush the recorder and return the usage_events rows (oldest first) as dicts."""
    from sqlalchemy import text

    from eidos import usage
    from eidos.db.session import session_scope

    def read() -> list[dict]:
        usage.flush()
        with session_scope() as s:
            return [dict(r._mapping) for r in s.execute(text("SELECT * FROM usage_events ORDER BY at, id"))]

    return read
