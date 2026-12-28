"""Package B tests (copilot learning): own database (EIDOS_TEST_DATABASE_URL, default eidos_test_mem_b), tmp
storage, the whole config/seed tree loaded through the normal `eidos seed` path (load_seed over the directory),
synthetic workbooks from tests/copilot_workbook/synth.py, fake chat clients only (remote LLM / VLM blocked)."""

from __future__ import annotations

import atexit
import copy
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
W_TESTS = HERE.parent / "copilot_workbook"
for _p in (HERE, W_TESTS):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))
SEED_ROOT = ROOT / "config" / "seed"
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_mem_b")
_TMP = Path(tempfile.mkdtemp(prefix="eidos_mem_b_"))
atexit.register(shutil.rmtree, _TMP, True)
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
       "EIDOS_UI_LOG_DIR": str(_TMP / "logs"), "EIDOS_API_KEY": ""}
_SAVED = {k: os.environ.get(k) for k in [*ENV, "EIDOS_RUN_ID", "EIDOS_COPILOT_HOOKS"]}


def clear_caches() -> None:
    from eidos import storage
    from eidos.copilot import caches, learning
    from eidos.copilot.workbook import reset_rules_cache
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    reset_rules_cache()
    caches.clear_snapshot_memo()
    learning.clear_memo()
    try:
        from eidos.copilot import calc, provenance

        calc.clear_policy_cache()
        provenance.DIAGNOSIS_CACHE.clear()
    except Exception:  # noqa: BLE001, S110
        pass


def apply_env() -> None:
    os.environ.update(ENV)
    os.environ.pop("EIDOS_RUN_ID", None)
    os.environ.pop("EIDOS_COPILOT_HOOKS", None)
    for k in ("EIDOS_LLM_BASE_URL", "EIDOS_LLM_MODEL", "EIDOS_LLM_API_KEY", "EIDOS_VLM_BASE_URL"):
        os.environ.pop(k, None)
    clear_caches()


_SEEDED: dict = {}


@pytest.fixture(scope="module", autouse=True)
def mem_b_db():
    apply_env()
    if not _SEEDED:
        from eidos.db.session import init_db
        from eidos.registry import load_seed

        init_db()
        _SEEDED["counts"] = load_seed(SEED_ROOT, overwrite=True)  # the `eidos seed` path (whole tree)
    yield
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    clear_caches()


def set_memory(**kw) -> None:
    """Edit the active generic profile's `memory` block (nested dicts merged)."""
    from sqlalchemy import select

    from eidos.copilot import learning
    from eidos.db.models import ProcessingProfile
    from eidos.db.session import session_scope
    from eidos.index.config import deep_merge

    with session_scope() as s:
        p = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                     ProcessingProfile.active.is_(True))
                     .order_by(ProcessingProfile.version.desc()).limit(1))
        st = copy.deepcopy(p.settings or {})
        st["memory"] = deep_merge(st.get("memory") or {}, kw)
        p.settings = st
    learning.clear_memo()


@pytest.fixture(autouse=True)
def _clean(mem_b_db, monkeypatch):
    from sqlalchemy import text

    from eidos.db.session import session_scope
    from eidos.providers.openai_compat import OpenAICompatClient, ProviderError
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    apply_env()

    def _blocked(self, *a, **k):  # a real endpoint is never reached
        raise ProviderError("remote LLM disabled in tests", retryable=False)

    monkeypatch.setattr(OpenAICompatClient, "chat", _blocked)
    with session_scope() as s:
        s.execute(text("TRUNCATE copilot_workbooks CASCADE"))
        s.execute(text("DELETE FROM agent_memory_entries"))
        s.execute(text("DELETE FROM copilot_query_plan_cache"))
        s.execute(text("DELETE FROM copilot_retrieval_cache"))
    set_memory(enabled=False, auto_activate_from_hitl=True,
               copilot={"plan_hints": True, "learn_from_schema": True, "learn_from_corrections": True,
                        "learn_from_aliases": True})
    yield
    set_memory(enabled=False)


@pytest.fixture
def memory_on():
    set_memory(enabled=True)
    return set_memory


class FakeChat:
    """Scripted chat client: dict -> JSON answer (also returned when the script runs out). Records messages."""

    model_name = "fake-llm"

    def __init__(self, responses=None, default: dict | None = None):
        self.responses = list(responses or [])
        self.default = default
        self.calls: list[list[dict]] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        self.calls.append(messages)
        r = self.responses.pop(0) if self.responses else self.default
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(content=json.dumps(r), parsed=r, model="fake-llm", raw={})

    def user(self, i: int = -1) -> str:
        msg = self.calls[i][-1]["content"]
        return msg if isinstance(msg, str) else "".join(p.get("text", "") for p in msg
                                                        if isinstance(p, dict) and p.get("type") == "text")


@pytest.fixture
def fake_chat():
    return FakeChat


@pytest.fixture
def stored():
    """stored(kind, salt) -> Workbook row of a freshly stored synthetic workbook (tests/copilot_workbook/synth)."""
    import synth

    from eidos.copilot.workbook.parser import store_workbook

    def make(kind: str = "civil", salt: str | None = None):
        return store_workbook(synth.ALL[kind](salt), f"{kind}_{salt or 'a'}.xlsx")

    return make


def all_memory_text() -> str:
    """Every stored memory row (content, topic, source, history) as one JSON string; UUIDs and timestamps are
    masked so a number check cannot hit an id or a clock reading by chance."""
    import re

    from sqlalchemy import select

    from eidos.db.models import AgentMemoryEntry
    from eidos.db.session import session_scope

    with session_scope() as s:
        rows = s.scalars(select(AgentMemoryEntry)).all()
        blob = json.dumps([{"c": e.content, "s": e.source, "t": e.topic,
                            "h": [{k: v for k, v in x.items() if k != "at"} for x in e.history or []]}
                           for e in rows], default=str)
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>", blob)


@pytest.fixture
def h():
    return SimpleNamespace(set_memory=set_memory, all_memory_text=all_memory_text, TMP=_TMP)
