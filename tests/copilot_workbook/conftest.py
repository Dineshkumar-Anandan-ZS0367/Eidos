"""Fixtures for package W (workbook intelligence): own test database (eidos_test_cop_w), tmp storage, only the seed
files W reads (profiles, providers, copilot/workbook.yaml). Workbooks are synthetic (synth.py). No model endpoint
is ever called: the real chat client is blocked and the schema agent gets scripted fake clients."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEED_ROOT = ROOT / "config" / "seed"
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_w")
_TMP = tempfile.mkdtemp(prefix="eidos_cop_w_store_")
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))


def clear_caches():
    from eidos import storage
    from eidos.copilot.workbook import reset_rules_cache
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage._default = None
    reset_rules_cache()


def use_env():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = _TMP
    for k in ("EIDOS_LLM_BASE_URL", "EIDOS_LLM_MODEL", "EIDOS_LLM_API_KEY", "EIDOS_VLM_BASE_URL", "EIDOS_RUN_ID"):
        os.environ.pop(k, None)
    clear_caches()


@pytest.fixture(scope="session")
def db():
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    seed = Path(tempfile.mkdtemp(prefix="eidos_cop_w_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, seed / f)
    (seed / "copilot").mkdir()
    shutil.copy(SEED_ROOT / "copilot" / "workbook.yaml", seed / "copilot" / "workbook.yaml")
    load_seed(seed, overwrite=True)
    shutil.rmtree(seed, ignore_errors=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    from sqlalchemy import text

    from eidos.db.session import session_scope
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    use_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    with session_scope() as s:  # every test starts without copilot workbooks (template reuse is global)
        s.execute(text("TRUNCATE copilot_workbooks CASCADE"))
    yield


class FakeChat:
    """Scripted chat client: each call pops the next response (dict -> JSON answer, str -> raw text,
    Exception -> raised). Records the messages it received."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        self.calls.append(messages)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, dict):
            return SimpleNamespace(content=json.dumps(r), parsed=r, model="fake-llm", raw={})
        return SimpleNamespace(content=r, parsed=None, model="fake-llm", raw={})


@pytest.fixture
def fake_chat():
    return FakeChat


@pytest.fixture
def stored():
    """stored(kind) -> Workbook row of a freshly stored synthetic workbook."""
    import synth

    from eidos.copilot.workbook.parser import store_workbook

    def make(kind: str, salt: str | None = None):
        return store_workbook(synth.ALL[kind](salt), f"{kind}.xlsx")

    return make
