"""Fixtures for the visual (ColQwen) index tests (package V).

Own test database (EIDOS_TEST_DATABASE_URL, e.g. eidos_test_rag_v), tmp storage, Qdrant collections prefixed
`test_rag_v_` (only those are ever created / deleted), synthetic PDFs drawn with pymupdf (sheet fixtures of
tests/extract_drawing), FakeColQwen instead of the remote model (never called from tests)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_v")
PREFIX = "test_rag_v_"
SEED_ROOT = ROOT / "config" / "seed"
MY_SEEDS = ["providers.yaml", "rag/visual.yaml", "extract/drawing.yaml", "extract/vlm.yaml", "extract/graph.yaml",
            "extract/taxonomy.yaml"]
_TMP = Path(tempfile.mkdtemp(prefix="eidos_rag_v_"))
STORE, LOGS = _TMP / "store", _TMP / "logs"
for _d in (ROOT / "tests" / "extract_drawing",):
    if str(_d) not in sys.path:
        sys.path.append(str(_d))

import pymupdf as fitz
import pytest

from rag_visual.fakes import FakeColQwen, plant

A1 = (2384.0, 1684.0)
A3 = (1191.0, 842.0)
A4 = (595.0, 842.0)


def clear_caches() -> None:
    from eidos import storage
    from eidos.db import session
    from eidos.index import qdrant_store
    from eidos.rag import visual_store
    from eidos.settings import get_settings

    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    qdrant_store.get_client.cache_clear()
    storage._default = None
    visual_store.clear_query_cache()
    try:
        from eidos.api import common
        from eidos.api.settings import get_api_settings

        get_api_settings.cache_clear()
        common.stage_defs.cache_clear()
    except ImportError:
        return


MY_ENV = {"EIDOS_DATABASE_URL": TEST_DB_URL, "EIDOS_STORAGE_ROOT": str(STORE), "EIDOS_UI_LOG_DIR": str(LOGS),
          "EIDOS_API_KEY": ""}
MODEL_ENV = ["EIDOS_COLQWEN_BASE_URL", "EIDOS_COLQWEN_MODEL", "EIDOS_COLQWEN_API_KEY", "EIDOS_CLASSIFIER_API_STYLE",
             "EIDOS_CLASSIFIER_BASE_URL", "EIDOS_CLASSIFIER_MODEL", "EIDOS_CLASSIFIER_API_KEY", "EIDOS_RUN_ID"]


def use_env() -> None:
    os.environ.update(MY_ENV)
    for k in MODEL_ENV:
        os.environ.pop(k, None)
    clear_caches()


def drop_test_collections() -> None:
    from eidos.index.qdrant_store import get_client

    c = get_client()
    for col in c.get_collections().collections:
        if col.name.startswith(PREFIX):
            c.delete_collection(col.name)


def reseed_mine() -> None:
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_rag_v_seed_"))
    for rel in MY_SEEDS:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_ROOT / rel, d / rel)
    load_seed(d, overwrite=True)  # my config files always reflect the working tree
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def vdb():
    saved = {k: os.environ.get(k) for k in [*MY_ENV, *MODEL_ENV]}
    use_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    for attempt in range(3):
        try:
            init_db()
            break
        except Exception:
            if attempt == 2:
                raise
    load_seed(SEED_ROOT)
    reseed_mine()
    drop_test_collections()
    yield
    use_env()
    drop_test_collections()
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    clear_caches()
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_env(vdb, monkeypatch):
    """My env for every test (other test folders change env / caches too); the developer's .env never leaks in.
    Safety net: any visual collection that is not a test collection is redirected to one."""
    from eidos.rag import visual_store
    from eidos.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    saved = {k: os.environ.get(k) for k in [*MY_ENV, *MODEL_ENV]}
    use_env()
    real = visual_store.visual_settings

    def guarded(*a, **kw):
        cfg = real(*a, **kw)
        if not str(cfg.get("collection", "")).startswith(PREFIX):
            cfg["collection"] = PREFIX + "unguarded"
        return cfg

    monkeypatch.setattr(visual_store, "visual_settings", guarded)
    import eidos.rag.visual_stage as vs

    monkeypatch.setattr(vs, "visual_settings", guarded)
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    clear_caches()


@pytest.fixture()
def collection():
    """A fresh test collection name (dropped afterwards)."""
    name = f"{PREFIX}{uuid.uuid4().hex[:10]}"
    yield name
    from eidos.index.qdrant_store import get_client

    c = get_client()
    if c.collection_exists(name):
        c.delete_collection(name)


@pytest.fixture()
def fake(monkeypatch):
    """FakeColQwen installed as the ColQwen client factory (stage + store)."""
    from eidos.providers import colqwen

    f = FakeColQwen()
    monkeypatch.setattr(colqwen, "client_for", lambda provider, transport=None: f)
    return f


@pytest.fixture()
def colqwen_role():
    """The `colqwen` provider active with a dummy URL (no request is ever sent: the fake replaces the client).
    set(**cols) changes columns; restored to the seed afterwards."""
    from sqlalchemy import select

    from eidos.db.models import ModelProvider
    from eidos.db.session import session_scope

    def _set(**cols):
        with session_scope() as s:
            row = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "colqwen"))
            for k, v in cols.items():
                setattr(row, k, v)

    _set(active=True, base_url="http://colqwen.test", max_concurrency=4)
    yield _set
    reseed_mine()


# ------------------------------------------------------------------------------------------- synthetic PDFs
def _t(page, x, y, text, size=9.0):
    page.insert_text((x, y), text, fontsize=size, fontname="helv")


def words_json(page) -> dict:
    words = [[*w[:5], w[5], w[6], w[7]] for w in page.get_text("words")]
    lines = []
    for b in page.get_text("dict")["blocks"]:
        for li, ln in enumerate(b.get("lines", [])):
            spans = ln.get("spans", [])
            if not spans:
                continue
            lines.append({"text": "".join(s["text"] for s in spans), "bbox": list(ln["bbox"]),
                          "block": b["number"], "line": li, "size": spans[0]["size"],
                          "bold": bool(spans[0]["flags"] & 16)})
    return {"page_w": page.rect.width, "page_h": page.rect.height, "rotation": page.rotation,
            "coord": "pt_topleft_displayed", "words": words, "lines": lines}


@pytest.fixture
def make_version():
    """make_version(pages=[{"kind": "multiview"|"sld"|"text", "marks": [(keyword, x, y)], "render": bool,
    "toc": key}], tocs={key: {doc_number, title, doc_kind, discipline, start_page, end_page}})
    -> dict(version_id, document_id, page_ids, toc_ids). Pattern of tests/extract_drawing/conftest.py."""
    from sheet_fixtures import draw_multiview_sheet, draw_sld_sheet
    from sqlalchemy import delete

    from eidos.db.models import Document, DocumentVersion, Page, TocNode
    from eidos.db.session import session_scope
    from eidos.storage import get_storage, keys

    created: list = []

    def _make(pages: list[dict], tocs: dict | None = None, status: str = "ready"):
        st = get_storage()
        doc = fitz.open()
        for spec in pages:
            size = A1 if spec["kind"] in ("multiview", "sld") else A4
            pg = doc.new_page(width=size[0], height=size[1])
            if spec["kind"] == "multiview":
                draw_multiview_sheet(pg)
            elif spec["kind"] == "sld":
                draw_sld_sheet(pg)
            else:
                y = 60
                for line in spec.get("text", "GENERAL NOTES\nSee drawing list.").split("\n"):
                    _t(pg, 50, y, line)
                    y += 14
            for kw, x, y in spec.get("marks", []):
                plant(pg, kw, x, y)
        pdf_bytes = doc.tobytes()
        with session_scope() as s:
            d = Document(filename=f"synthetic-{uuid.uuid4().hex[:8]}.pdf", checksum_sha256=uuid.uuid4().hex,
                         storage_uri="file://x", size_bytes=len(pdf_bytes), total_pages=len(pages))
            s.add(d)
            s.flush()
            v = DocumentVersion(document_id=d.id, checksum=d.checksum_sha256, source_uri="", status=status)
            s.add(v)
            s.flush()
            v.source_uri = st.put_bytes(keys(v.id)["source"], pdf_bytes)
            toc_ids = {}
            for i, (k, t) in enumerate((tocs or {}).items()):
                node = TocNode(document_version_id=v.id, node_type="document", order_index=i,
                               doc_number=t.get("doc_number"), title=t.get("title", k),
                               title_normalized=t.get("title", k).lower(), doc_kind=t.get("doc_kind"),
                               discipline=t.get("discipline"), start_page=t.get("start_page"),
                               end_page=t.get("end_page"), source="printed_toc")
                s.add(node)
                s.flush()
                toc_ids[k] = node.id
            page_ids = []
            for n, spec in enumerate(pages, 1):
                fp = doc[n - 1]
                wj = words_json(fp)
                st.put_json(keys(v.id)["page_words"].format(page=n), wj)
                image_uri = None
                if spec.get("render", True):
                    image_uri = st.put_bytes(keys(v.id)["page_render"].format(page=n),
                                             fp.get_pixmap(dpi=40).tobytes("png"))
                fam = "drawing" if spec["kind"] in ("multiview", "sld") else "text"
                p = Page(document_version_id=v.id, document_id=d.id, page_number=n, pdf_page_index=n - 1,
                         width=fp.rect.width, height=fp.rect.height, rotation=0,
                         dpi=40 if image_uri else None, image_uri=image_uri, page_family=fam,
                         printed_label=f"Sheet {n}", text_layer="good", is_scanned=False,
                         toc_node_id=toc_ids.get(spec.get("toc")),
                         full_text="\n".join(ln["text"] for ln in wj["lines"]),
                         page_classifications=[{"source": "title_block", "drawing_type": spec.get("drawing_type")}]
                         if spec.get("drawing_type") else [],
                         triage={"size_class": "A1" if fam == "drawing" else "A4", "boilerplate_lines": []})
                s.add(p)
                s.flush()
                page_ids.append(p.id)
            created.append(d.id)
            return {"version_id": v.id, "document_id": d.id, "page_ids": page_ids, "toc_ids": toc_ids}

    yield _make
    if created:
        with session_scope() as s:
            s.execute(delete(Document).where(Document.id.in_(created)))
