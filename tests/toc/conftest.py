"""TOC test fixtures: test database, tmp storage, seeded config, synthetic document versions."""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
import warnings
from pathlib import Path

import pymupdf
import pytest

TEST_DB = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
_STORE = tempfile.mkdtemp(prefix="eidos_toc_test_")


def _reset_infra():
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB
    os.environ["EIDOS_STORAGE_ROOT"] = _STORE
    import eidos.storage as storage_mod
    from eidos.db import session as sess
    from eidos.settings import get_settings

    get_settings.cache_clear()
    if sess.get_engine.cache_info().currsize:
        sess.get_engine().dispose()
    sess.get_engine.cache_clear()
    sess._factory.cache_clear()
    storage_mod._default = None


@pytest.fixture(scope="session", autouse=True)
def toc_env():
    _reset_infra()
    from eidos.db.session import init_db
    from eidos.registry import SEED_DIR, load_seed

    init_db()
    try:
        load_seed()  # profiles/providers (+ other agents' seeds; existing rows are kept)
    except Exception as e:  # noqa: BLE001 - another agent's half-written seed must not break TOC tests
        warnings.warn(f"full seed load failed ({e!r}); loading TOC seed only", stacklevel=1)
    load_seed(SEED_DIR / "toc", overwrite=True)  # always the current TOC seed
    yield
    from eidos.db import session as sess

    sess.get_engine().dispose()


@pytest.fixture
def storage():
    from eidos.storage import get_storage

    return get_storage()


def write_words_json(storage, version_id, pdf_path: str) -> None:
    """Simulates the ingest triage output (words.json per page)."""
    from eidos.storage import keys

    with pymupdf.open(pdf_path) as d:
        for i, pg in enumerate(d):
            words = [[w[0], w[1], w[2], w[3], w[4], w[5], w[6], w[7]] for w in pg.get_text("words")]
            storage.put_json(keys(version_id)["page_words"].format(page=i + 1), {
                "page_w": pg.rect.width, "page_h": pg.rect.height, "rotation": pg.rotation,
                "coord": "pt_topleft_displayed", "words": words, "lines": []})


@pytest.fixture
def make_version(storage):
    """Create Document/DocumentVersion/Page rows for a synthetic PDF (cleaned up afterwards)."""
    from eidos.db.models import Document, DocumentVersion, Page
    from eidos.db.session import session_scope
    from eidos.storage import keys

    created: list[uuid.UUID] = []

    def _make(pdf_path: str, *, page_offset: int = 0, stamp_total: int | None = None,
              families: dict[int, str] | None = None, words: bool = True, full_text: bool = True,
              title: str = "Synthetic tender pack") -> uuid.UUID:
        data = Path(pdf_path).read_bytes()
        vid, did = uuid.uuid4(), uuid.uuid4()
        uri = storage.put_bytes(keys(vid)["source"], data)
        with pymupdf.open(pdf_path) as d:
            pages = [(i + 1, pg.rect.width, pg.rect.height, pg.get_text()) for i, pg in enumerate(d)]
        with session_scope() as s:
            s.add(Document(id=did, filename=Path(pdf_path).name, title=title,
                           checksum_sha256=hashlib.sha256(data + vid.bytes).hexdigest(), storage_uri=uri,
                           size_bytes=len(data), total_pages=len(pages)))
            s.flush()
            s.add(DocumentVersion(id=vid, document_id=did, checksum=hashlib.sha256(data).hexdigest(),
                                  source_uri=uri, page_offset=page_offset))
            s.flush()
            for n, w, h, txt in pages:
                pack = page_offset + n
                s.add(Page(document_version_id=vid, document_id=did, page_number=n, pdf_page_index=n - 1,
                           pack_page_number=pack, width=w, height=h, full_text=txt if full_text else None,
                           page_family=(families or {}).get(n),
                           triage={"stamp": {"n": pack, "total": stamp_total}} if stamp_total else {}))
        if words:
            write_words_json(storage, vid, pdf_path)
        created.append(did)
        return vid

    yield _make
    with session_scope() as s:
        for did in created:
            d = s.get(Document, did)
            if d is not None:
                s.delete(d)


@pytest.fixture
def tmp_pdf(tmp_path):
    def _p(name="pack.pdf"):
        return str(tmp_path / name)
    return _p
