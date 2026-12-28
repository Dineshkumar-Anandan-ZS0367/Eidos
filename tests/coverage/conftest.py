"""Fixtures for the coverage-stage and validate tests: test DB, tmp storage, seeded config, a synthetic version
whose pages get words.json + objects written directly (no Docling, no client data)."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

os.environ["EIDOS_DATABASE_URL"] = os.environ.get("EIDOS_TEST_DATABASE_URL",
                                                  "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
_STORE = tempfile.mkdtemp(prefix="eidos_test_coverage_")
os.environ["EIDOS_STORAGE_ROOT"] = _STORE
os.environ.setdefault("EIDOS_QDRANT_URL", "http://localhost:6333")

import pytest
from sqlalchemy import delete

import eidos.db.session as dbs
import eidos.settings as settings_mod
import eidos.storage as storage_mod

settings_mod.get_settings.cache_clear()
dbs.get_engine.cache_clear()
dbs._factory.cache_clear()
storage_mod._default = None

from eidos.db.models import Document, DocumentVersion, GraphEdge, Page, TableGroup, TocNode
from eidos.db.session import init_db, session_scope
from eidos.registry import SEED_DIR, load_seed
from eidos.storage import FileStorage, keys

W, H = 595.0, 842.0
PREFIX = "test_cov_"


@pytest.fixture(scope="session")
def db():
    init_db()
    tmp = Path(tempfile.mkdtemp(prefix="eidos_seed_coverage_"))
    for rel in ("profiles.yaml", "extract_routing.yaml", "extract/docling.yaml", "graph/edges.yaml",
                "coverage/coverage.yaml"):
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_DIR / rel, tmp / rel)
    load_seed(tmp, overwrite=True)
    load_seed(SEED_DIR / "index" / "index.yaml")  # index/validate defaults (owned elsewhere; never overwritten)
    shutil.rmtree(tmp, ignore_errors=True)
    yield
    shutil.rmtree(_STORE, ignore_errors=True)


@pytest.fixture()
def storage(db) -> FileStorage:
    return storage_mod.get_storage()


def line_words(text: str, x: float, y: float, *, size: float = 10.0, block: int = 0, line: int = 0) -> list[list]:
    """Words of one text line in points (top-left origin), 6pt per character, 4pt gaps."""
    out, cx = [], x
    for i, tok in enumerate(text.split()):
        w = 6.0 * len(tok)
        out.append([cx, y, cx + w, y + size, tok, block, line, i])
        cx += w + 4.0
    return out


def norm_box(words: list[list], pad: float = 1.0) -> dict:
    return {"x0": (min(w[0] for w in words) - pad) / W, "y0": (min(w[1] for w in words) - pad) / H,
            "x1": (max(w[2] for w in words) + pad) / W, "y1": (max(w[3] for w in words) + pad) / H}


@dataclass
class Built:
    document_id: uuid.UUID
    version_id: uuid.UUID
    page_ids: dict[int, uuid.UUID]
    toc_id: uuid.UUID


@pytest.fixture()
def make_version(db, storage):
    created: list[uuid.UUID] = []

    def _make(families: list[str], *, boilerplate: dict[int, list[str]] | None = None,
              doc_kind: str = "specification") -> Built:
        with session_scope() as s:
            doc = Document(filename="synthetic.pdf", checksum_sha256=uuid.uuid4().hex, storage_uri="x",
                           size_bytes=1, total_pages=len(families))
            s.add(doc)
            s.flush()
            v = DocumentVersion(document_id=doc.id, checksum=doc.checksum_sha256, source_uri="x")
            s.add(v)
            s.flush()
            node = TocNode(document_version_id=v.id, node_type="document", source="manual", start_page=1,
                           end_page=len(families), doc_kind=doc_kind, title="Synthetic spec")
            s.add(node)
            s.flush()
            ids = {}
            for i, fam in enumerate(families, start=1):
                p = Page(document_version_id=v.id, document_id=doc.id, page_number=i, pdf_page_index=i - 1,
                         width=W, height=H, page_family=fam, text_layer="good", is_scanned=False,
                         toc_node_id=node.id,
                         triage={"size_class": "A4", "boilerplate_lines": (boilerplate or {}).get(i, [])})
                s.add(p)
                s.flush()
                ids[i] = p.id
            created.append(doc.id)
            return Built(doc.id, v.id, ids, node.id)

    yield _make
    with session_scope() as s:
        vids = [v.id for v in s.query(DocumentVersion).filter(DocumentVersion.document_id.in_(created))]
        if vids:
            s.execute(delete(GraphEdge).where(GraphEdge.document_version_id.in_(vids)))
            s.execute(delete(TableGroup).where(TableGroup.document_version_id.in_(vids)))
        s.execute(delete(Document).where(Document.id.in_(created)))


def put_words(storage: FileStorage, version_id, page_number: int, words: list[list]) -> None:
    storage.put_json(keys(version_id)["page_words"].format(page=page_number), {"words": words})
