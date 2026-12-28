"""Shared fixtures of the column-semantics (tests/copilot_semantics) and applicability (tests/copilot_applicability)
packages: each package has its own test database (created when missing), tmp storage and only the seed files these
modules read (profiles, providers, copilot/workbook.yaml, semantics.yaml, applicability.yaml). No model endpoint is
ever called: the real chat client is blocked and the applicability agent gets scripted fake clients. Workbooks are
the synthetic templates of tests/copilot_workbook/synth.py."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
SYNTH_DIR = ROOT / "tests" / "copilot_workbook"
if str(SYNTH_DIR) not in sys.path:
    sys.path.append(str(SYNTH_DIR))
SEED_FILES = ("workbook.yaml", "semantics.yaml", "applicability.yaml")


class Env:
    def __init__(self, db_name: str):
        self.url = os.environ.get("EIDOS_TEST_DATABASE_URL",
                                  f"postgresql+psycopg://eidos:eidos@localhost:5432/{db_name}")
        self.tmp = tempfile.mkdtemp(prefix=f"{db_name}_store_")

    def clear_caches(self):
        from eidos import storage
        from eidos.copilot import caches
        from eidos.copilot.workbook import reset_rules_cache
        from eidos.db import session as sess
        from eidos.settings import get_settings

        get_settings.cache_clear()
        sess.get_engine.cache_clear()
        sess._factory.cache_clear()
        storage._default = None
        reset_rules_cache()
        caches.clear_snapshot_memo()

    def use(self):
        os.environ["EIDOS_DATABASE_URL"] = self.url
        os.environ["EIDOS_STORAGE_ROOT"] = self.tmp
        for k in ("EIDOS_LLM_BASE_URL", "EIDOS_LLM_MODEL", "EIDOS_LLM_API_KEY", "EIDOS_VLM_BASE_URL", "EIDOS_RUN_ID"):
            os.environ.pop(k, None)
        self.clear_caches()

    def ensure_database(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.engine import make_url

        u = make_url(self.url)
        eng = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
        try:
            with eng.connect() as c:
                if not c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": u.database}).scalar():
                    c.execute(text(f'CREATE DATABASE "{u.database}"'))
        finally:
            eng.dispose()

    def setup(self):
        self.ensure_database()
        self.use()
        from eidos.db.session import init_db
        from eidos.registry import load_seed

        init_db()
        seed = Path(tempfile.mkdtemp(prefix="eidos_cop_sem_seed_"))
        for f in ("profiles.yaml", "providers.yaml"):
            shutil.copy(SEED_ROOT / f, seed / f)
        (seed / "copilot").mkdir()
        for f in SEED_FILES:
            shutil.copy(SEED_ROOT / "copilot" / f, seed / "copilot" / f)
        load_seed(seed, overwrite=True)  # the test database only
        shutil.rmtree(seed, ignore_errors=True)

    def teardown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def per_test(self, monkeypatch):
        from sqlalchemy import text

        from eidos.db.session import session_scope
        from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
        from eidos.settings import Settings

        monkeypatch.setitem(Settings.model_config, "env_file", None)
        self.use()

        def _blocked(self, *a, **k):  # a real endpoint is never reached
            raise ProviderError("remote LLM disabled in tests", retryable=False)

        monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
        with session_scope() as s:
            s.execute(text("TRUNCATE copilot_workbooks CASCADE"))
            s.execute(text("DELETE FROM copilot_query_plan_cache"))


class FakeChat:
    """Scripted chat client: `reply` is a dict, or a callable (messages) -> dict | Exception. Records every call."""

    model_name = "fake-applicability-llm"

    def __init__(self, reply):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        self.calls.append(messages)
        r = self.reply(messages) if callable(self.reply) else self.reply
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(content=json.dumps(r), parsed=r, model=self.model_name, raw={})


def stored(kind: str, salt: str | None = None):
    import synth

    from eidos.copilot.workbook.parser import store_workbook

    return store_workbook(synth.ALL[kind](salt), f"{kind}.xlsx")


def approve(wb, edit=None):
    from eidos.copilot.workbook import schema_agent as sa

    prop = sa.propose_schema(wb.id, use_llm=False)
    if edit:
        prop = edit(prop.model_copy(deep=True))
    sa.approve_schema(wb.id, prop, "test", None)
    return prop
