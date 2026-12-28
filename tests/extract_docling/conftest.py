"""Fixtures for the Docling reader tests: test DB, tmp storage, seeded config, synthetic PDFs + DoclingDocuments,
and a fake Docling Serve (DoclingClient.convert / health are monkeypatched - no network)."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

os.environ["EIDOS_DATABASE_URL"] = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
_STORE = tempfile.mkdtemp(prefix="eidos_test_docling_")
os.environ["EIDOS_STORAGE_ROOT"] = _STORE

import pymupdf
import pytest
from sqlalchemy import delete

import eidos.db.session as dbs
import eidos.settings as settings_mod
import eidos.storage as storage_mod

settings_mod.get_settings.cache_clear()
dbs.get_engine.cache_clear()
dbs._factory.cache_clear()
storage_mod._default = None

from eidos.db.models import Document, DocumentVersion, Page, TocNode
from eidos.db.session import init_db, session_scope
from eidos.docling.client import DoclingClient, DoclingError, DoclingResult
from eidos.registry import SEED_DIR, load_seed
from eidos.storage import FileStorage, keys

W, H = 595.0, 842.0
TEST_PROFILE = "test_docling_small"


@pytest.fixture(scope="session")
def db():
    init_db()
    tmp = Path(tempfile.mkdtemp(prefix="eidos_seed_docling_"))
    for rel in ("profiles.yaml", "extract_routing.yaml", "extract/docling.yaml", "graph/edges.yaml"):
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SEED_DIR / rel, tmp / rel)
    (tmp / "test_profile.yaml").write_text(f"""
profiles:
  - profile_key: {TEST_PROFILE}
    version: 1
    name: docling test profile (small chunks)
    settings:
      docling: {{max_pages_per_request: 2, ocr_for_families: [scan_text], force_ocr_text_layers: [poor]}}
      concurrency: {{docling: 1}}
""")
    load_seed(tmp, overwrite=True)
    shutil.rmtree(tmp, ignore_errors=True)
    yield
    shutil.rmtree(_STORE, ignore_errors=True)


@pytest.fixture()
def storage(db) -> FileStorage:
    return storage_mod.get_storage()


# ------------------------------------------------------------------------------------------- synthetic data
@dataclass
class PageSpec:
    family: str = "text"
    text_layer: str = "good"
    is_scanned: bool = False
    toc: str | None = "spec"  # key into toc specs (None = no TOC node)
    boilerplate_lines: list[str] = field(default_factory=list)
    size_class: str = "A4"


@dataclass
class Built:
    document_id: uuid.UUID
    version_id: uuid.UUID
    page_ids: dict[int, uuid.UUID]
    toc_ids: dict[str, uuid.UUID]


def make_pdf(n_pages: int) -> bytes:
    d = pymupdf.open()
    for i in range(n_pages):
        p = d.new_page(width=W, height=H)
        p.insert_text((72, 72), f"Synthetic page {i + 1}", fontsize=11)
    return d.tobytes()


@pytest.fixture()
def build_version(db, storage):
    created: list[uuid.UUID] = []

    def _build(pages: list[PageSpec], tocs: dict[str, dict] | None = None) -> Built:
        tocs = tocs or {"spec": {"doc_kind": "spec", "discipline": "piping", "doc_number": "6-52-0014",
                                 "title": "Standard specification for piping"}}
        pdf = make_pdf(len(pages))
        with session_scope() as s:
            doc = Document(filename="synthetic.pdf", checksum_sha256=uuid.uuid4().hex, storage_uri="x",
                           size_bytes=len(pdf), total_pages=len(pages))
            s.add(doc)
            s.flush()
            v = DocumentVersion(document_id=doc.id, checksum=doc.checksum_sha256, source_uri="x")
            s.add(v)
            s.flush()
            storage.put_bytes(keys(v.id)["source"], pdf)
            toc_ids: dict[str, uuid.UUID] = {}
            for key, spec in tocs.items():
                nums = [i + 1 for i, p in enumerate(pages) if p.toc == key]
                n = TocNode(document_version_id=v.id, node_type="document", source="manual",
                            start_page=min(nums) if nums else None, end_page=max(nums) if nums else None,
                            **spec)
                s.add(n)
                s.flush()
                toc_ids[key] = n.id
            page_ids = {}
            for i, ps in enumerate(pages, start=1):
                p = Page(document_version_id=v.id, document_id=doc.id, page_number=i, pdf_page_index=i - 1,
                         width=W, height=H, page_family=ps.family, text_layer=ps.text_layer,
                         is_scanned=ps.is_scanned, toc_node_id=toc_ids.get(ps.toc) if ps.toc else None,
                         triage={"size_class": ps.size_class, "boilerplate_lines": ps.boilerplate_lines})
                s.add(p)
                s.flush()
                page_ids[i] = p.id
            created.append(doc.id)
            return Built(doc.id, v.id, page_ids, toc_ids)

    yield _build
    with session_scope() as s:
        s.execute(delete(Document).where(Document.id.in_(created)))


# ------------------------------------------------------------------------------------------- Docling JSON
class DocBuilder:
    """Minimal DoclingDocument JSON (docling-core schema subset) for one converted slice."""

    def __init__(self, n_pages: int, w: float = W, h: float = H):
        self.d: dict = {"schema_name": "DoclingDocument", "version": "1.5.0", "name": "synthetic",
                        "body": {"self_ref": "#/body", "children": [], "label": "unspecified"},
                        "furniture": {"self_ref": "#/furniture", "children": []}, "groups": [],
                        "texts": [], "tables": [], "pictures": [], "key_value_items": [], "form_items": [],
                        "pages": {str(i): {"page_no": i, "size": {"width": w, "height": h}}
                                  for i in range(1, n_pages + 1)}}

    @staticmethod
    def _prov(page: int, bbox: tuple[float, float, float, float], origin: str = "BOTTOMLEFT") -> list[dict]:
        l, t, r, b = bbox
        return [{"page_no": page, "bbox": {"l": l, "t": t, "r": r, "b": b, "coord_origin": origin},
                 "charspan": [0, 0]}]

    def text(self, label: str, text: str, page: int, bbox=(50, 800, 545, 780), *, level: int | None = None,
             marker: str | None = None, layer: str = "body") -> str:
        ref = f"#/texts/{len(self.d['texts'])}"
        item = {"self_ref": ref, "parent": {"$ref": "#/body"}, "children": [], "content_layer": layer,
                "label": label, "prov": self._prov(page, bbox), "orig": text, "text": text}
        if level is not None:
            item["level"] = level
        if marker is not None:
            item["marker"], item["enumerated"] = marker, True
        self.d["texts"].append(item)
        (self.d["body"] if layer == "body" else self.d["furniture"])["children"].append({"$ref": ref})
        return ref

    def table(self, page: int, rows: list[list], bbox=(50, 600, 545, 400), *, header_rows: int = 1,
              spans: dict | None = None, caption: str | None = None) -> str:
        """rows: list of row lists (None = covered by a span). spans: {(r, c): (row_span, col_span)}."""
        spans = spans or {}
        cells = []
        n_rows, n_cols = len(rows), max(len(r) for r in rows)
        for r, row in enumerate(rows):
            for c, txt in enumerate(row):
                if txt is None:
                    continue
                rs, cs = spans.get((r, c), (1, 1))
                cells.append({"bbox": {"l": 50 + c * 100, "t": 250 + r * 20, "r": 140 + c * 100 + (cs - 1) * 100,
                                       "b": 268 + r * 20 + (rs - 1) * 20, "coord_origin": "TOPLEFT"},
                              "row_span": rs, "col_span": cs, "start_row_offset_idx": r,
                              "end_row_offset_idx": r + rs, "start_col_offset_idx": c,
                              "end_col_offset_idx": c + cs, "text": txt, "column_header": r < header_rows,
                              "row_header": False, "row_section": False})
        ref = f"#/tables/{len(self.d['tables'])}"
        item = {"self_ref": ref, "parent": {"$ref": "#/body"}, "children": [], "content_layer": "body",
                "label": "table", "prov": self._prov(page, bbox), "captions": [], "references": [],
                "footnotes": [], "data": {"table_cells": cells, "num_rows": n_rows, "num_cols": n_cols}}
        self.d["tables"].append(item)
        if caption:
            cref = self.text("caption", caption, page, (50, 620, 545, 605))
            self.d["body"]["children"].pop()  # caption is a child of the table, not of the body
            item["captions"].append({"$ref": cref})
            item["children"].append({"$ref": cref})
        self.d["body"]["children"].append({"$ref": ref})
        return ref

    def key_values(self, page: int, pairs: list[tuple[str, str]]) -> None:
        cells, links = [], []
        for i, (k, v) in enumerate(pairs):
            y = 300 - i * 20
            cells.append({"cell_id": 2 * i, "text": k, "label": "key",
                          "prov": {"page_no": page, "bbox": {"l": 50, "t": y, "r": 150, "b": y - 15,
                                                             "coord_origin": "BOTTOMLEFT"}}})
            cells.append({"cell_id": 2 * i + 1, "text": v, "label": "value",
                          "prov": {"page_no": page, "bbox": {"l": 160, "t": y, "r": 400, "b": y - 15,
                                                             "coord_origin": "BOTTOMLEFT"}}})
            links.append({"label": "to_value", "source_cell_id": 2 * i, "target_cell_id": 2 * i + 1})
        ref = f"#/key_value_items/{len(self.d['key_value_items'])}"
        self.d["key_value_items"].append({"self_ref": ref, "parent": {"$ref": "#/body"}, "children": [],
                                          "content_layer": "body", "label": "key_value_region",
                                          "prov": self._prov(page, (50, 300, 400, 300 - 20 * len(pairs))),
                                          "graph": {"cells": cells, "links": links}})

    def multi_text(self, label: str, parts: list[tuple[str, int, tuple]], *, charspans: bool = True) -> str:
        """One text item over several prov fragments [(text, page, bbox)]; charspans split the joined text."""
        text, provs, pos = "", [], 0
        for i, (t, page, bbox) in enumerate(parts):
            if i:
                text += " "
                pos += 1
            l, tp, r, b = bbox
            provs.append({"page_no": page, "bbox": {"l": l, "t": tp, "r": r, "b": b, "coord_origin": "BOTTOMLEFT"},
                          "charspan": [pos, pos + len(t)] if charspans else [0, 0]})
            text += t
            pos += len(t)
        ref = f"#/texts/{len(self.d['texts'])}"
        self.d["texts"].append({"self_ref": ref, "parent": {"$ref": "#/body"}, "children": [],
                                "content_layer": "body", "label": label, "prov": provs, "orig": text, "text": text})
        self.d["body"]["children"].append({"$ref": ref})
        return ref

    def list_group(self, items: list[tuple[str, int, tuple]], *, label: str = "list") -> str:
        gref = f"#/groups/{len(self.d['groups'])}"
        group = {"self_ref": gref, "parent": {"$ref": "#/body"}, "children": [], "content_layer": "body",
                 "name": "list", "label": label}
        self.d["groups"].append(group)
        self.d["body"]["children"].append({"$ref": gref})
        for t, page, bbox in items:
            ref = self.text("list_item", t, page, bbox, marker="-")
            self.d["body"]["children"].pop()
            self.d["texts"][-1]["parent"] = {"$ref": gref}
            group["children"].append({"$ref": ref})
        return gref

    def picture(self, page: int, bbox=(100, 600, 400, 300), *, cls: str | None = None, conf: float = 0.9,
                shape: str = "meta", caption: str | None = None, footnote: str | None = None,
                layer: str = "body") -> str:
        """Picture item; classification in docling-core's newer `meta` shape, the legacy `annotations` shape,
        or both."""
        ref = f"#/pictures/{len(self.d['pictures'])}"
        item = {"self_ref": ref, "parent": {"$ref": "#/body"}, "children": [], "content_layer": layer,
                "label": "picture", "prov": self._prov(page, bbox), "captions": [], "references": [],
                "footnotes": [], "annotations": []}
        if cls and shape in ("meta", "both"):
            item["meta"] = {"classification": {"predictions": [
                {"class_name": cls, "confidence": conf, "created_by": "DocumentPictureClassifier"},
                {"class_name": "other", "confidence": round(1 - conf, 3), "created_by": "DocumentPictureClassifier"}]}}
        if cls and shape in ("annotations", "both"):
            item["annotations"].append({"kind": "classification", "provenance": "DocumentPictureClassifier",
                                        "predicted_classes": [{"class_name": "other", "confidence": round(1 - conf, 3)},
                                                              {"class_name": cls, "confidence": conf}]})
        self.d["pictures"].append(item)
        (self.d["body"] if layer == "body" else self.d["furniture"])["children"].append({"$ref": ref})
        for key, txt, label, box in (("captions", caption, "caption", (100, 290, 400, 275)),
                                     ("footnotes", footnote, "footnote", (100, 270, 400, 255))):
            if txt:
                cref = self.text(label, txt, page, box)
                self.d["body"]["children"].pop()
                item[key].append({"$ref": cref})
                item["children"].append({"$ref": cref})
        return ref

    def table_footnote(self, table_ref: str, text: str, page: int, bbox=(50, 390, 545, 375)) -> str:
        """Footnote text in the body (reading order after the table) referenced by the table."""
        fref = self.text("footnote", text, page, bbox)
        tbl = self.d["tables"][int(table_ref.split("/")[-1])]
        tbl["footnotes"].append({"$ref": fref})
        return fref

    def build(self) -> dict:
        return self.d


# ------------------------------------------------------------------------------------------- fake Docling
class FakeDocling:
    """Serves synthetic documents keyed by chunk page range "start-end" (parsed from the upload filename)."""

    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.fail: set[str] = set()
        self.calls: list[dict] = []
        self.healthy = True

    def convert(self, _client, pdf_bytes: bytes, filename: str = "document.pdf", **kw) -> DoclingResult:
        rng = re.search(r"_(\d+-\d+)\.pdf$", filename).group(1)
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as d:
            n = d.page_count
        self.calls.append({"range": rng, "n_pages": n, "filename": filename, **kw})
        if rng in self.fail:
            raise DoclingError(f"synthetic failure for {rng}")
        doc = self.docs.get(rng) or DocBuilder(n).build()
        opts = {"to_formats": ["json"], "do_ocr": kw.get("do_ocr"), "force_ocr": kw.get("force_ocr"),
                "table_mode": "accurate"}
        return DoclingResult(status="success", document=doc, md=None, processing_time=0.01, errors=[],
                             raw={"status": "success"}, request_options=opts)

    def health(self, _client) -> dict:
        if not self.healthy:
            return {"ok": False, "error": "connection refused", "url": "http://fake"}
        return {"ok": True, "status": {"status": "ok"}, "version": {"docling-serve": "9.9.9"}, "url": "http://fake"}


@pytest.fixture()
def fake_docling(monkeypatch) -> FakeDocling:
    fake = FakeDocling()
    monkeypatch.setattr(DoclingClient, "convert", lambda self, *a, **k: fake.convert(self, *a, **k))
    monkeypatch.setattr(DoclingClient, "health", lambda self: fake.health(self))
    return fake


def pytest_configure(config):
    config.addinivalue_line("markers", "docling_live: needs the local Docling Serve (synthetic PDFs only); "
                                       "skipped when it is down")
