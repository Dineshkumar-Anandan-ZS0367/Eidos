"""Memory API / Admin / purge tests (package C): own database (EIDOS_TEST_DATABASE_URL, default eidos_test_mem_c),
tmp storage + job log dir, seeded profiles, FastAPI TestClient. Synthetic rows only; no model, no Qdrant."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED_ROOT = ROOT / "config" / "seed"
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_mem_c")
_TMP = Path(tempfile.mkdtemp(prefix="eidos_mem_api_"))
ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
       "EIDOS_UI_LOG_DIR": str(_TMP / "logs"), "EIDOS_API_KEY": ""}
_SAVED = {k: os.environ.get(k) for k in ENV}


def _clear() -> None:
    from eidos import storage
    from eidos.api import common
    from eidos.api.settings import get_api_settings
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    get_api_settings.cache_clear()
    common.stage_defs.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None


def reseed_profiles() -> None:
    """Profiles back to the seed: seeded rows overwritten, versions saved later (Admin) removed, seed active."""
    import yaml
    from sqlalchemy import delete, select

    from eidos.db.models import ProcessingProfile
    from eidos.db.session import session_scope
    from eidos.registry import load_seed

    load_seed(SEED_ROOT / "profiles.yaml", overwrite=True)
    seeded = {p["profile_key"]: int(p.get("version") or 1)
              for p in (yaml.safe_load((SEED_ROOT / "profiles.yaml").read_text()) or {}).get("profiles") or []}
    with session_scope() as s:
        for key, ver in seeded.items():
            s.execute(delete(ProcessingProfile).where(ProcessingProfile.profile_key == key,
                                                      ProcessingProfile.version > ver))
            for row in s.scalars(select(ProcessingProfile).where(ProcessingProfile.profile_key == key)):
                row.active = row.version == ver


@pytest.fixture(scope="session", autouse=True)
def mem_db():
    os.environ.update(ENV)
    os.environ.pop("EIDOS_API_CORS_ORIGINS", None)
    _clear()
    from sqlalchemy import delete

    from eidos.db.models import AgentMemoryEntry
    from eidos.db.session import init_db, session_scope

    init_db()
    reseed_profiles()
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


@pytest.fixture()
def fresh_profiles(mem_db):
    """The seeded profiles before and after the test (Admin saves new profile versions)."""
    reseed_profiles()
    yield
    reseed_profiles()


@pytest.fixture()
def client(mem_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture()
def make_document():
    """Synthetic document with n versions (rows only): returns (document_id, [version_ids]). Cleaned up after."""
    from eidos.db.models import Document, DocumentVersion
    from eidos.db.session import session_scope

    made: list[uuid.UUID] = []

    def _make(n_versions: int = 1, title: str = "Synthetic tank pack") -> tuple[str, list[str]]:
        tag = uuid.uuid4().hex
        with session_scope() as s:
            d = Document(filename=f"synthetic_{tag[:8]}.pdf", title=title, checksum_sha256=tag + tag[:32],
                         storage_uri=f"memory://{tag}", size_bytes=1)
            s.add(d)
            s.flush()
            vids = []
            for i in range(n_versions):
                v = DocumentVersion(document_id=d.id, version_label=f"v{i + 1}", checksum=f"{tag[:56]}{i:08d}",
                                    source_uri=f"memory://{tag}/{i}")
                s.add(v)
                s.flush()
                vids.append(str(v.id))
            made.append(d.id)
            return str(d.id), vids

    yield _make
    from sqlalchemy import delete

    with session_scope() as s:
        s.execute(delete(Document).where(Document.id.in_(made)))


@pytest.fixture()
def make_workbook():
    """Synthetic workbook + approved profile with a header signature (rows only). Cleaned up after."""
    from eidos.db.models import Workbook, WorkbookProfile
    from eidos.db.session import session_scope

    made: list[uuid.UUID] = []

    def _make(filename: str = "synthetic_boq.xlsx", signature: str | None = None) -> tuple[str, str]:
        sig = signature or uuid.uuid4().hex
        with session_scope() as s:
            w = Workbook(filename=filename, sha256=uuid.uuid4().hex, storage_uri="memory://wb")
            s.add(w)
            s.flush()
            s.add(WorkbookProfile(workbook_id=w.id, version=1, kind="approved", status="approved", body={},
                                  header_signature=sig))
            made.append(w.id)
            return str(w.id), sig

    yield _make
    from sqlalchemy import delete

    with session_scope() as s:
        s.execute(delete(WorkbookProfile).where(WorkbookProfile.workbook_id.in_(made)))
        s.execute(delete(Workbook).where(Workbook.id.in_(made)))
