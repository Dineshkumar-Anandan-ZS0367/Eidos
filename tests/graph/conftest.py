"""Fixtures for the graph-layer tests: eidos_test DB, seeded config, a tiny synthetic version built via the ORM."""

from __future__ import annotations

import os
import tempfile
import uuid

_TMP = tempfile.mkdtemp(prefix="eidos_graph_test_")
os.environ["EIDOS_DATABASE_URL"] = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
os.environ["EIDOS_STORAGE_ROOT"] = _TMP

import pytest
from sqlalchemy import delete

import eidos.storage as _storage
from eidos.db import session as _dbs
from eidos.settings import get_settings

get_settings.cache_clear()
_dbs.get_engine.cache_clear()
_dbs._factory.cache_clear()
_storage._default = None

from eidos.db.models import Document, DocumentVersion, Page, Region, TocNode
from eidos.db.session import init_db, session_scope
from eidos.extract.common import add_object, add_region
from eidos.ids import stable_id
from eidos.registry import SEED_DIR, load_seed


@pytest.fixture(scope="session", autouse=True)
def seeded():
    init_db()
    load_seed()
    load_seed(SEED_DIR / "graph" / "edges.yaml", overwrite=True)
    yield


@pytest.fixture
def version():
    """Version with 3 pages, one TOC node, regions and objects on page 1. Yields a dict of ids."""
    with session_scope() as s:
        d = Document(filename=f"g-{uuid.uuid4().hex[:8]}.pdf", checksum_sha256=uuid.uuid4().hex,
                     storage_uri="file://x", size_bytes=1, total_pages=3)
        s.add(d)
        s.flush()
        v = DocumentVersion(document_id=d.id, checksum=d.checksum_sha256, source_uri="")
        s.add(v)
        s.flush()
        node = TocNode(id=stable_id("toc", v.id, "doc1"), document_version_id=v.id, node_type="document",
                       order_index=0, title="Doc 1", title_normalized="doc 1", start_page=1, end_page=3,
                       source="printed_toc")
        s.add(node)
        s.flush()
        pages = []
        for n in (1, 2, 3):
            p = Page(id=stable_id("page", v.id, n), document_version_id=v.id, document_id=d.id,
                     toc_node_id=node.id, page_number=n, pdf_page_index=n - 1, width=1000, height=700)
            s.add(p)
            pages.append(p)
        s.flush()
        sheet = add_region(s, pages[0], stage="t_stage", region_type="drawing_area",
                           bbox={"x0": 0.05, "y0": 0.05, "x1": 0.7, "y1": 0.9}, detector="test")
        view_a = add_region(s, pages[0], stage="t_stage", region_type="view", label="SECTION A-A",
                            bbox={"x0": 0.05, "y0": 0.05, "x1": 0.35, "y1": 0.45}, detector="test",
                            parent_region_id=sheet.id)
        view_b = add_region(s, pages[0], stage="t_stage", region_type="view", label="PLAN",
                            bbox={"x0": 0.4, "y0": 0.05, "x1": 0.7, "y1": 0.45}, detector="test",
                            parent_region_id=sheet.id)
        tag = add_object(s, pages[0], stage="t_stage", object_type="finding", extraction_method="rules",
                         title="P-101A", content_text="P-101A", region=view_a,
                         bbox={"x0": 0.1, "y0": 0.1, "x1": 0.15, "y1": 0.12})
        out = {"version_id": v.id, "document_id": d.id, "toc_id": node.id, "page_ids": [p.id for p in pages],
               "sheet": sheet.id, "view_a": view_a.id, "view_b": view_b.id, "tag": tag.id}
    yield out
    with session_scope() as s:
        s.execute(delete(Region).where(Region.document_version_id == out["version_id"]))
        s.execute(delete(Document).where(Document.id == out["document_id"]))
