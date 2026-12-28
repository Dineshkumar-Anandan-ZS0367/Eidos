"""API tests: own test database (EIDOS_TEST_DATABASE_URL, e.g. eidos_test_api), tmp storage + job log dir, seeded
config, FastAPI TestClient. Synthetic data only (generated PDFs/images, tests/export/graph_synth); no remote
LLM/VLM calls (eidos.query.ask is monkeypatched in the chat tests)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tests" / "export", Path(__file__).parent):  # graph_synth (shared) + api_synth helpers
    if str(_d) not in sys.path:
        sys.path.append(str(_d))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_api")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = Path(tempfile.mkdtemp(prefix="eidos_api_test_"))
STORE, LOGS = _TMP / "store", _TMP / "logs"


def clear_caches() -> None:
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


def use_api_env() -> None:
    os.environ["EIDOS_DATABASE_URL"] = TEST_DB_URL
    os.environ["EIDOS_STORAGE_ROOT"] = str(STORE)
    os.environ["EIDOS_UI_LOG_DIR"] = str(LOGS)
    os.environ["EIDOS_API_KEY"] = ""  # no key unless a test sets one (a .env must not leak in)
    os.environ.pop("EIDOS_API_CORS_ORIGINS", None)
    clear_caches()


def _seed() -> None:
    from eidos.registry import load_seed

    d = Path(tempfile.mkdtemp(prefix="eidos_api_seed_"))
    for f in ("profiles.yaml", "providers.yaml"):
        shutil.copy(SEED_ROOT / f, d / f)
    for sub in ("graph", "query", "index", "ingest"):
        shutil.copytree(SEED_ROOT / sub, d / sub)
    load_seed(d, overwrite=True)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def api_db():
    use_api_env()
    from eidos.db.session import init_db

    init_db()
    _seed()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_env(api_db):
    use_api_env()
    yield
    use_api_env()


@pytest.fixture()
def client(api_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c


# ------------------------------------------------------------------------------------------ fixtures
@pytest.fixture()
def fake_launch(monkeypatch):
    """jobs.launch replaced: writes a job .json whose pid is this test process (alive = running). Nothing runs."""
    from eidos.ui_data import jobs

    launched: list[dict] = []

    def _launch(args, *, label, version_id=None, cwd=None, python=None):
        d = jobs.log_dir()
        stem = f"t{uuid.uuid4().hex[:12]}_{label}"
        log_path, meta_path = d / f"{stem}.log", d / f"{stem}.json"
        log_path.write_text(f"$ {jobs.display_command(args)}\nline 1\nline 2\n")
        meta = {"label": label, "version_id": version_id, "args": args, "command": jobs.display_command(args),
                "log": str(log_path), "meta": str(meta_path), "started_at": "2026-12-02T10:00:00", "pid": os.getpid(),
                "exit_code": None, "finished_at": None}
        meta_path.write_text(json.dumps(meta))
        launched.append(meta)
        return meta

    monkeypatch.setattr(jobs, "launch", _launch)
    yield launched
    for m in launched:  # leave nothing "running" for later tests
        p = Path(m["meta"])
        if p.exists():
            cur = json.loads(p.read_text())
            if cur.get("exit_code") is None:
                cur.update(exit_code=0, finished_at="2026-12-02T10:01:00")
                p.write_text(json.dumps(cur))


@pytest.fixture(scope="module")
def rendered(api_db):
    """A registered tiny synthetic PDF with register_pages + render run (page PNGs in storage)."""
    use_api_env()
    from api_synth import make_pdf

    from eidos.ingest import register_document
    from eidos.pipeline.runner import run_pipeline

    src = _TMP / f"rendered_{uuid.uuid4().hex[:6]}.pdf"
    src.write_bytes(make_pdf(2))
    vid = register_document(src, title="API render test")
    res = run_pipeline(vid, ["register_pages", "render"], None, force=False, workers=1)
    assert all(r.ok for r in res.values()), {k: r.message for k, r in res.items()}
    from eidos.ui_data.read import _rows

    pages = _rows("SELECT id, page_number, image_uri FROM pages WHERE document_version_id = :version_id "
                  "ORDER BY page_number", version_id=str(vid))
    assert pages and all(p["image_uri"] for p in pages)
    yield {"version_id": str(vid), "pages": pages}
    use_api_env()
    _delete_version(str(vid))


def _delete_version(vid: str) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("DELETE FROM documents WHERE id IN (SELECT document_id FROM document_versions "
                       "WHERE id = :v)"), {"v": vid})


@pytest.fixture(scope="module")
def graph_version(api_db):
    """tests/export/graph_synth version with a real PNG behind page 1 (crop URLs work)."""
    use_api_env()
    from graph_synth import build_graph_version, delete_graph_version

    from eidos.storage import get_storage

    buf = io.BytesIO()
    Image.new("RGB", (1190, 842), (250, 250, 250)).save(buf, format="PNG")
    uri = get_storage().put_bytes(f"tests/api/{uuid.uuid4().hex}.png", buf.getvalue())
    ids = build_graph_version("api", image_uris={1: uri})
    yield ids
    use_api_env()
    delete_graph_version(ids)
