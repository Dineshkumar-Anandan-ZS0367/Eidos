"""Package P tests (cell provenance, diagnosis, review, viewer, traceability export): own database
(EIDOS_TEST_DATABASE_URL, default eidos_test_cop_p), tmp storage, seeded results + viewer rulesets, synthetic
workbooks built with openpyxl (merges, SUM ranges, cross-sheet refs, hidden rows / columns, fills / fonts, an
embedded image) and package R's fake Q functions (tests/copilot_results/cop_r_fakes.py). No model calls."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
R_TESTS = HERE.parent / "copilot_results"
for _p in (HERE, R_TESTS):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))
from cop_p_synth import build_workbook, run_req

TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_p")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = Path(tempfile.mkdtemp(prefix="eidos_cop_p_test_"))
NS = uuid.UUID("6f1d3c2a-0000-4000-8000-00000000c0b5")  # cop_r_fakes namespace

ENV = {
    "EIDOS_DATABASE_URL": TEST_DB_URL,
    "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
    "EIDOS_UI_LOG_DIR": str(_TMP / "logs"),
    "EIDOS_API_KEY": "",
    "EIDOS_COPILOT_RUN_LAUNCH": "thread",
    "EIDOS_COP_R_CALLS": str(_TMP / "calls.jsonl"),
    "EIDOS_COP_R_SLOW_S": "0",
}
_SAVED = {k: os.environ.get(k) for k in [*ENV, "EIDOS_RUN_ID", "EIDOS_COPILOT_HOOKS"]}


def clear_caches() -> None:
    from eidos import storage
    from eidos.api.settings import get_api_settings
    from eidos.copilot import calc, dependents, provenance, viewer
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    get_api_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    calc.clear_policy_cache()
    provenance.DIAGNOSIS_CACHE.clear()
    viewer.clear_cache()
    dependents.clear_cache()


def apply_env() -> None:
    os.environ.update(ENV)
    os.environ.pop("EIDOS_RUN_ID", None)
    os.environ.pop("EIDOS_COPILOT_HOOKS", None)
    clear_caches()


@pytest.fixture(scope="session")
def _cop_p_session():
    apply_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    for f in (SEED_ROOT / "profiles.yaml", SEED_ROOT / "providers.yaml", SEED_ROOT / "copilot" / "results.yaml",
              SEED_ROOT / "copilot" / "viewer.yaml"):
        load_seed(f, overwrite=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="module")
def cop_p_db(_cop_p_session):
    apply_env()
    yield
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    clear_caches()


@pytest.fixture(autouse=True)
def _env(cop_p_db, monkeypatch):
    apply_env()
    import cop_r_fakes

    from eidos.copilot import graph

    for k, fn in cop_r_fakes.FAKES.items():
        monkeypatch.setitem(graph.OVERRIDES, k, fn)
    yield


def make_workbook(name: str = "viewer_synthetic.xlsx") -> str:
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope
    from eidos.storage import get_storage

    src = build_workbook(_TMP / f"src_{uuid.uuid4().hex[:8]}.xlsx")
    data = src.read_bytes()
    wid = uuid.uuid4()
    uri = get_storage().put_bytes(f"copilot/{wid}/original/{name}", data)
    with session_scope() as s:
        s.add(Workbook(id=wid, filename=name, sha256=hashlib.sha256(data).hexdigest(), storage_uri=uri,
                       size_bytes=len(data), sheets=[], status="normalized",
                       evidence_version_ids=[str(uuid.uuid4())]))
    return str(wid)


def make_req(wid: str, sheet: str, row: int, cell: str, desc: str, unit: str | None, label: str | None = None,
             *, field: str = "location_quantity") -> str:
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    rid = uuid.uuid4()
    col = "".join(ch for ch in cell if ch.isalpha())
    with session_scope() as s:
        s.add(EngineeringRequirement(
            id=rid, workbook_id=uuid.UUID(wid), sheet_name=sheet, source_row=row,
            source_cells={"description": f"B{row}", "unit": f"C{row}", "dimension_header": f"{col}3",
                          "target": cell},
            discipline="civil", item_code=str(row), description_raw=desc, description_normalized=desc.lower(),
            unit_raw=unit, unit_normalized=None, dimension={"kind": "location", "label": label, "column": col}
            if label else {}, parent_context=["Civil works"], attributes={}, existing=None,
            target={"field": field, "cell": cell, "writable": True}, status="pending"))
    return str(rid)


def make_document(doc_number: str = "020-T-1001", filename: str = "TANK-GA.pdf", title: str = "Tank GA") -> str:
    """A Document + DocumentVersion whose id is the one cop_r_fakes uses for `doc_number`."""
    from eidos.db.models import Document, DocumentVersion
    from eidos.db.session import session_scope

    vid = uuid.uuid5(NS, f"doc|{doc_number}")
    with session_scope() as s:
        if s.get(DocumentVersion, vid) is not None:
            return str(vid)
        did = uuid.uuid4()
        s.add(Document(id=did, filename=filename, title=title, checksum_sha256="0" * 64, storage_uri="file://x",
                       size_bytes=1, metadata_={"doc_number": doc_number}))
        s.flush()
        s.add(DocumentVersion(id=vid, document_id=did, version_label="v1", revision="R1", checksum="0" * 64,
                              source_uri="file://x"))
    return str(vid)


def make_page(req_id: str, key: str = "a", doc_number: str = "020-T-1001", printed_label: str = "Sheet 3 of 9") -> str:
    from eidos.db.models import DocumentVersion, Page
    from eidos.db.session import session_scope

    vid = uuid.UUID(make_document(doc_number))
    pid = uuid.uuid5(NS, f"page|{req_id}|{key}")
    from sqlalchemy import delete

    with session_scope() as s:
        v = s.get(DocumentVersion, vid)
        s.execute(delete(Page).where(Page.document_version_id == vid, Page.page_number == 3))  # one per test
        s.add(Page(id=pid, document_version_id=vid, document_id=v.document_id, page_number=3, pdf_page_index=2,
                   printed_label=printed_label, width=842.0, height=595.0))
    return str(pid)


def delete_workbook(wid: str) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("DELETE FROM copilot_workbooks WHERE id = :w"), {"w": wid})


@pytest.fixture()
def workbook():
    made: list[str] = []

    def _make(name: str = "viewer_synthetic.xlsx") -> str:
        wid = make_workbook(name)
        made.append(wid)
        return wid

    yield _make
    for w in made:
        delete_workbook(w)


@pytest.fixture()
def filled(workbook):
    """A workbook with answered requirements (cop_r_fakes behaviour): D4 default (value = source row = 4,
    supported, with a real document + page row), E4 AGG (3 + 4 = 7, calculated), D5 REJ (5 + one rejected source),
    E5 MISSING (not_found), F4 a formula cell targeted on purpose (so a dependent has provenance and can be
    flagged), Summary!C2 default (value 2)."""
    wid = workbook()
    reqs = {
        "D4": make_req(wid, "General Civil", 4, "D4", "PCC 1:4:8", "Cum", "ADMIN BLDG"),
        "E4": make_req(wid, "General Civil", 4, "E4", "PCC AGG", "Cum", "WARE HOUSE"),
        "D5": make_req(wid, "General Civil", 5, "D5", "RCC REJ", "Cum", "ADMIN BLDG"),
        "E5": make_req(wid, "General Civil", 5, "E5", "RCC MISSING", "Cum", "WARE HOUSE"),
        "F4": make_req(wid, "General Civil", 4, "F4", "PCC total", "Cum", "Total", field="total"),
        "Summary!C2": make_req(wid, "Summary", 2, "C2", "Summary item", "Nos", "Summary"),
    }
    make_page(reqs["D4"])
    for rid in reqs.values():
        run_req(rid, investigate=False)
    from types import SimpleNamespace

    return SimpleNamespace(wid=wid, reqs=reqs)


@pytest.fixture()
def client(cop_p_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    return TestClient(create_app())
