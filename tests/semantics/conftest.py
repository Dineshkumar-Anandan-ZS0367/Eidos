"""Semantics test fixtures: test DB + tmp storage, current graph/edge seeds, synthetic versions built from rows
(no PDF, no client data)."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import uuid
import warnings
from pathlib import Path

import pytest

TEST_DB = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
_STORE = tempfile.mkdtemp(prefix="eidos_semantics_test_")
MY_SEEDS = ["extract/graph.yaml", "graph/edges.yaml"]


def _reset_infra() -> None:
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB
    os.environ["EIDOS_STORAGE_ROOT"] = _STORE
    import eidos.storage as storage_mod
    from eidos.db import session as sess
    from eidos.settings import get_settings

    s = get_settings()
    if s.database_url != TEST_DB or str(Path(s.storage_root).resolve()) != str(Path(_STORE).resolve()):
        get_settings.cache_clear()
        if sess.get_engine.cache_info().currsize:
            sess.get_engine().dispose()
        sess.get_engine.cache_clear()
        sess._factory.cache_clear()
        storage_mod._default = None


@pytest.fixture(scope="session", autouse=True)
def semantics_env():
    _reset_infra()
    from eidos.db.session import init_db
    from eidos.registry import SEED_DIR, load_seed

    init_db()
    try:
        load_seed()  # other areas' rulesets (tag_patterns ...); existing rows are kept
    except Exception as e:  # noqa: BLE001 - another agent's half-written seed must not break these tests
        warnings.warn(f"full seed load failed ({e!r})", stacklevel=1)
    mine = Path(tempfile.mkdtemp(prefix="eidos_semantics_seed_"))
    for rel in MY_SEEDS:
        (mine / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_DIR / rel, mine / rel)
    load_seed(mine, overwrite=True)  # my config always reflects the working tree
    yield
    shutil.rmtree(_STORE, ignore_errors=True)


@pytest.fixture(autouse=True)
def _env():
    _reset_infra()
    yield


@pytest.fixture
def make_rows_version():
    """Document + version + n pages (rows only). Returns {"vid", "did", "pages": {n: page_id}}."""
    from eidos.db.models import Document, DocumentVersion, Page
    from eidos.db.session import session_scope
    from eidos.ids import stable_id

    created = []

    def _make(n_pages: int, texts: dict[int, str] | None = None, size=(1191.0, 842.0)) -> dict:
        vid, did = uuid.uuid4(), uuid.uuid4()
        with session_scope() as s:
            s.add(Document(id=did, filename=f"synthetic-{did}.pdf", title="synthetic",
                           checksum_sha256=hashlib.sha256(did.bytes).hexdigest(), storage_uri="file://none",
                           size_bytes=1, total_pages=n_pages))
            s.flush()
            s.add(DocumentVersion(id=vid, document_id=did, checksum=hashlib.sha256(vid.bytes).hexdigest(),
                                  source_uri="file://none"))
            s.flush()
            pages = {}
            for n in range(1, n_pages + 1):
                pid = stable_id("page", vid, n)
                s.add(Page(id=pid, document_version_id=vid, document_id=did, page_number=n, pdf_page_index=n - 1,
                           pack_page_number=n, width=size[0], height=size[1],
                           full_text=(texts or {}).get(n), page_family="drawing"))
                pages[n] = pid
        created.append(did)
        return {"vid": vid, "did": did, "pages": pages}

    yield _make
    with session_scope() as s:
        for did in created:
            d = s.get(Document, did)
            if d is not None:
                s.delete(d)
