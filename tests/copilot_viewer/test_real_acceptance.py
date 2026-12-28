"""Acceptance against COPIES of the real HRRL workbooks (read-only originals; skipped when absent). No models.

- add_sheet + one cell patch keeps every media / drawing / externalLink part byte-identical and the package loads;
- viewer cell windows render for General Civil (CIVIL) and COT (PIPING); timings are printed (run with -s)."""

from __future__ import annotations

import hashlib
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
from openpyxl import load_workbook

BASE = Path.home() / "Workspace/Intics/Clients/Afcon/HRRL_BOQ Template"
CASES = [("CIVIL/CSA BOQ_STD_Format-R4.xlsx", "General Civil"),
         ("PIPING/4118-020-PP-MT-MTO-001_Rev-1_FD1.xlsx", "COT")]


def _empty_cell(ws) -> str:
    from openpyxl.utils import get_column_letter

    merged = set()
    for mr in ws.merged_cells.ranges:
        merged.update((r, c) for r in range(mr.min_row, mr.max_row + 1) for c in range(mr.min_col, mr.max_col + 1))
    for r in range(10, ws.max_row + 1):
        for c in range(4, ws.max_column + 1):
            cell = ws._cells.get((r, c))
            if (r, c) not in merged and (cell is None or cell.value is None):
                return f"{get_column_letter(c)}{r}"
    raise AssertionError("no empty cell")


@pytest.mark.parametrize(("rel", "sheet"), CASES)
def test_real_workbook_add_sheet_and_patch(rel, sheet, tmp_path):
    from eidos.copilot.xlsx_patch import patch_cells, unchanged_entries

    if not (BASE / rel).exists():
        pytest.skip("real workbook not available")
    src = tmp_path / Path(rel).name
    shutil.copyfile(BASE / rel, src)  # the original is only read
    target = _empty_cell(load_workbook(src)[sheet])
    out = tmp_path / "out.xlsx"
    info = patch_cells(src, out, {(sheet, target): 42},
                       add_sheets=[("Traceability", [["Sheet", "Cell", "Value"], [sheet, target, 42]])])
    assert unchanged_entries(src, out, set(info["patched_parts"])) == []
    za, zb = zipfile.ZipFile(src), zipfile.ZipFile(out)
    keep = [n for n in za.namelist() if n.startswith(("xl/media/", "xl/drawings/", "xl/externalLinks/"))]
    assert keep and all(za.read(n) == zb.read(n) for n in keep)
    wb = load_workbook(out)
    assert wb.sheetnames[-1] == "Traceability" and wb[sheet][target].value == 42
    assert "<vt:lpstr>Traceability</vt:lpstr>" in zb.read("docProps/app.xml").decode()
    print(f"\n{Path(rel).name}: patched {target}, {len(keep)} media/drawing/externalLink parts identical, "
          f"changed {info['patched_parts']}")


@pytest.mark.parametrize(("rel", "sheet"), CASES)
def test_real_workbook_viewer_windows(rel, sheet, client, cop_p_db):
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope
    from eidos.storage import get_storage

    if not (BASE / rel).exists():
        pytest.skip("real workbook not available")
    data = (BASE / rel).read_bytes()
    wid = uuid.uuid4()
    uri = get_storage().put_bytes(f"copilot/{wid}/original/{Path(rel).name}", data)  # a copy in test storage
    with session_scope() as s:
        s.add(Workbook(id=wid, filename=Path(rel).name, sha256=hashlib.sha256(data).hexdigest(), storage_uri=uri,
                       size_bytes=len(data), sheets=[], status="uploaded"))
    try:
        t = time.perf_counter()
        sheets = client.get(f"/api/copilot/workbooks/{wid}/sheets").json()
        t_sheets = time.perf_counter() - t
        info = next(x for x in sheets if x["name"] == sheet)
        url = f"/api/copilot/workbooks/{wid}/sheets/{quote(sheet)}/cells"
        times = []
        for params in ({"r0": 1, "r1": 200, "c0": 1, "c1": 80}, {"r0": 1, "r1": 200, "c0": 1, "c1": 80},
                       {"r0": 1, "r1": info["max_row"], "c0": 1, "c1": 1},
                       {"r0": 1, "r1": 1, "c0": 1, "c1": info["max_col"]}):
            t = time.perf_counter()
            r = client.get(url, params=params)
            times.append((time.perf_counter() - t) * 1000)
            assert r.status_code == 200, r.text
        w = client.get(url, params={"r0": 1, "r1": 200, "c0": 1, "c1": 80}).json()
        assert w["cells"] and w["rows"] and w["columns"]
        assert any(c.get("st") for c in w["cells"]) and any(c["t"] for c in w["cells"])
        if sheet == "COT":
            assert len(w["merges"]) > 100
        print(f"\n{sheet}: sheets (cold load) {t_sheets * 1000:.0f} ms; window 200x80 {times[0]:.0f} ms, "
              f"again {times[1]:.0f} ms; row probe {times[2]:.0f} ms; column probe {times[3]:.0f} ms; "
              f"{len(w['cells'])} cells, {len(w['merges'])} merges, max {info['max_row']}x{info['max_col']}")
    finally:
        with session_scope() as s:
            s.delete(s.get(Workbook, wid))
