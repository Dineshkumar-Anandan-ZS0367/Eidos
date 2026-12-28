"""Package R tests: own database (EIDOS_TEST_DATABASE_URL, default eidos_test_cop_r), tmp storage + job logs, seeded
results/profile/provider config, synthetic workbooks built with openpyxl, fake Q functions (cop_r_fakes)."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
TEST_DB_URL = os.environ.get("EIDOS_TEST_DATABASE_URL",
                             "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_r")
SEED_ROOT = ROOT / "config" / "seed"
_TMP = Path(tempfile.mkdtemp(prefix="eidos_cop_r_test_"))
CALLS = _TMP / "calls.jsonl"

ENV = {
    "EIDOS_DATABASE_URL": TEST_DB_URL,
    "EIDOS_STORAGE_ROOT": str(_TMP / "store"),
    "EIDOS_UI_LOG_DIR": str(_TMP / "logs"),
    "EIDOS_API_KEY": "",
    "EIDOS_RUN_HEARTBEAT_S": "0.3",
    "EIDOS_RUN_CHECKPOINT_TTL_S": "0.1",
    "EIDOS_RUN_KILL_GRACE_S": "3",
    "EIDOS_COPILOT_RUN_LAUNCH": "thread",
    "EIDOS_COP_R_CALLS": str(CALLS),
    "EIDOS_COP_R_SLOW_S": "0",
    "PYTHONPATH": os.pathsep.join([str(HERE), *[p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
                                                 if p]]),
}
_SAVED = {k: os.environ.get(k) for k in [*ENV, "EIDOS_RUN_ID", "EIDOS_COPILOT_HOOKS"]}


def clear_caches() -> None:
    from eidos import storage
    from eidos.api.settings import get_api_settings
    from eidos.copilot import calc
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    get_api_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    calc.clear_policy_cache()


def apply_env() -> None:
    os.environ.update(ENV)
    os.environ.pop("EIDOS_RUN_ID", None)
    os.environ.pop("EIDOS_COPILOT_HOOKS", None)
    clear_caches()


def _restore_env() -> None:
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(scope="session")
def _cop_db_session():
    apply_env()
    from eidos.db.session import init_db
    from eidos.registry import load_seed

    init_db()
    for f in (SEED_ROOT / "profiles.yaml", SEED_ROOT / "providers.yaml", SEED_ROOT / "copilot" / "results.yaml"):
        load_seed(f, overwrite=True)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="module")
def cop_db(_cop_db_session):
    apply_env()
    yield
    _stop_runs()
    _restore_env()
    clear_caches()


@pytest.fixture(autouse=True)
def _env(cop_db, monkeypatch):
    apply_env()
    CALLS.unlink(missing_ok=True)
    import cop_r_fakes

    from eidos.copilot import graph

    for k, fn in cop_r_fakes.FAKES.items():
        monkeypatch.setitem(graph.OVERRIDES, k, fn)
    cop_r_fakes.reset()
    yield
    _stop_runs()


def _stop_runs() -> None:
    try:
        from eidos.copilot import runner

        for r in runner.list_runs(active=True, refresh=False, limit=500):
            try:
                runner.kill(r["id"], grace=2.0)
            except runner.RunError:
                pass
    except Exception as e:  # noqa: BLE001
        print("cleanup failed:", e)


# ------------------------------------------------------------------------------------------ synthetic workbook
def build_workbook(path: Path) -> Path:
    """Civil-like location matrix with merged headers/items, formulas, an existing value, a #REF! error and a GI
    sheet whose total column stays a formula; plus a comparison sheet with a #REF! inside a formula."""
    from datetime import datetime

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "General Civil"
    ws["A1"] = "CSA BOQ - synthetic"
    ws.merge_cells("A1:G1")
    ws["D3"] = "LOCATIONS"
    ws.merge_cells("D3:F3")
    for col, h in zip("ABCDEFG", ("Sl", "Description", "Unit", "ADMIN BLDG", "WARE HOUSE", "GATE HOUSE", "Qty"),
                      strict=True):
        ws[f"{col}4"] = h
    items = [(5, 1.0, "PCC 1:4:8", "Cum"), (6, 2.1, "RCC M25", "Cum"), (7, 2.2, "Reinforcement steel", "MT"),
             (8, 3.0, "PVC Door", "Nos"), (9, 4.0, "Earth work", "Cum"), (10, 5.0, "Flooring two-row item", "Sqm")]
    for r, serial, desc, unit in items:
        ws[f"A{r}"] = serial
        ws[f"A{r}"].number_format = "0.0"
        ws[f"B{r}"] = desc
        ws[f"C{r}"] = unit
        ws[f"G{r}"] = f"=SUM(D{r}:F{r})"
    ws["E7"] = "=94+75+102+82+77"  # existing hand formula (kept)
    ws["D8"] = 12  # existing value (kept)
    ws["F9"] = "#REF!"  # error value (kept)
    ws.merge_cells("B10:B11")
    ws.merge_cells("D10:D11")  # D10 writable top-left, D11 a covered cell
    ws["B12"] = "Note: rates exclude GST"
    ws["B13"] = datetime(2023, 9, 2)
    gi = wb.create_sheet("GI")
    for col, h in zip("BCDETU", ("Description", "TFA1", "TFA2", "Pump House", "Total", "Unit"), strict=True):
        gi[f"{col}4"] = h
    for r in (5, 6):
        gi[f"B{r}"] = f"Stone column {r}"
        gi[f"T{r}"] = f"=+SUM(C{r}:S{r})"
        gi[f"U{r}"] = "Nos"
    cmp_ = wb.create_sheet("Sheet1")
    cmp_["A2"] = "Tank"
    cmp_["J23"] = 5
    cmp_["K23"] = "=J23*#REF!"
    wb.save(path)
    return path


def make_workbook(name: str = "synthetic.xlsx") -> str:
    """A stored synthetic workbook (Workbook row + original in storage). Returns its id."""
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


def make_req(wid: str, sheet: str, row: int, cell: str, desc: str, unit: str | None, label: str | None = None, *,
             kind: str = "location", status: str = "pending", existing: dict | None = None, writable: bool = True,
             attributes: dict | None = None, unit_normalized: str | None = None) -> str:
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    rid = uuid.uuid4()
    with session_scope() as s:
        s.add(EngineeringRequirement(
            id=rid, workbook_id=uuid.UUID(wid), sheet_name=sheet, source_row=row,
            source_cells={"description": f"B{row}", "target": cell}, discipline="civil", item_code=str(row),
            description_raw=desc, description_normalized=desc.lower(), unit_raw=unit,
            unit_normalized=unit_normalized, dimension={"kind": kind, "label": label, "column": cell.rstrip("0123456789")}
            if label else {}, parent_context=[], attributes=attributes or {}, existing=existing,
            target={"field": "quantity", "cell": cell, "writable": writable}, status=status))
    return str(rid)


def standard_reqs(wid: str) -> dict[str, str]:
    """Requirements on the synthetic General Civil sheet (+ GI) -> {cell: requirement id}."""
    out = {
        "D5": make_req(wid, "General Civil", 5, "D5", "PCC 1:4:8", "Cum", "ADMIN BLDG"),
        "E5": make_req(wid, "General Civil", 5, "E5", "PCC 1:4:8", "Cum", "WARE HOUSE"),
        "F5": make_req(wid, "General Civil", 5, "F5", "PCC 1:4:8", "Cum", "GATE HOUSE"),
        "D6": make_req(wid, "General Civil", 6, "D6", "RCC M25", "Cum", "ADMIN BLDG"),
        "E7": make_req(wid, "General Civil", 7, "E7", "Reinforcement steel", "MT", "WARE HOUSE",
                       status="skipped_existing", existing={"formula": "=94+75+102+82+77", "kind": "formula"}),
        "D8": make_req(wid, "General Civil", 8, "D8", "PVC Door", "Nos", "ADMIN BLDG",
                       status="skipped_existing", existing={"value": 12, "kind": "value"}),
        "E8": make_req(wid, "General Civil", 8, "E8", "PVC Door", "Nos", "WARE HOUSE"),
        "D10": make_req(wid, "General Civil", 10, "D10", "Flooring two-row item", "Sqm", "ADMIN BLDG"),
        "GI!C5": make_req(wid, "GI", 5, "C5", "Stone column 5", "Nos", "TFA1"),
    }
    return out


def delete_workbook(wid: str) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("DELETE FROM copilot_workbooks WHERE id = :w"), {"w": wid})


@pytest.fixture()
def workbook():
    made: list[str] = []

    def _make(name: str = "synthetic.xlsx") -> str:
        wid = make_workbook(name)
        made.append(wid)
        return wid

    yield _make
    _stop_runs()
    for w in made:
        delete_workbook(w)


def wait_for(fn, timeout: float = 30.0, step: float = 0.05, what: str = "condition"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {what}; last={last!r}")


@pytest.fixture()
def h():
    from types import SimpleNamespace

    return SimpleNamespace(make_req=make_req, standard_reqs=standard_reqs, wait_for=wait_for, TMP=_TMP,
                           CALLS=CALLS, build_workbook=build_workbook)
