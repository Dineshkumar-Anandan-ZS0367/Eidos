"""Acceptance run of package W on the REAL client workbooks (not collected by pytest).

    uv run python tests/copilot_workbook/acceptance_real.py [--folder PATH]

Read-only on the originals: each file is read once into memory and stored as an immutable copy (sha256) in the
dev storage (./data-dev). Uses the dev database from .env (eidos_copilot_dev). No model calls: the proposal is
deterministic (or the template approved by a previous run of this script), approved as "acceptance", then
normalized. Prints per sheet: header rows, column roles, target columns, item rows, requirements, preserved
existing values; then checks the expectations from the plan and lists deviations.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FOLDER = Path.home() / "Workspace/Intics/Clients/Afcon/HRRL_BOQ Template"


def _roles(columns: list[dict]) -> str:
    """Runs of equal role/kind compressed: 'A serial | B description | D..BL dimension:location(61) | ...'."""
    from eidos.copilot.workbook.profiler import col_index

    out, run = [], []

    def key(c):
        return (c["role"], c.get("dimension_kind") or c.get("attribute"))

    def flush():
        if not run:
            return
        role, extra = key(run[0])
        name = f"{role}:{extra}" if extra else role
        cols = run[0]["column"] if len(run) == 1 else f"{run[0]['column']}..{run[-1]['column']}"
        out.append(f"{cols} {name}" + (f"({len(run)})" if len(run) > 1 else ""))

    for c in columns:
        if c["role"] == "ignore":
            continue
        if run and (key(c) != key(run[-1]) or col_index(c["column"]) != col_index(run[-1]["column"]) + 1
                    or c["role"] in ("attribute",)):
            flush()
            run = []
        run.append(c)
    flush()
    return " | ".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    args = ap.parse_args()
    os.chdir(ROOT)  # .env and ./data-dev are relative to the project root
    sys.path.insert(0, str(ROOT / "src"))

    from eidos.copilot.requirements import normalize
    from eidos.copilot.workbook import SEED_FILE, reset_rules_cache
    from eidos.copilot.workbook.parser import store_workbook
    from eidos.copilot.workbook.profiler import profile_workbook
    from eidos.copilot.workbook.schema_agent import approve_schema, latest_proposal, propose_schema
    from eidos.registry import load_seed
    from eidos.settings import get_settings

    db = get_settings().database_url
    if not db.rsplit("/", 1)[-1].startswith("eidos_copilot_dev"):
        print(f"refusing to run against {db.rsplit('/', 1)[-1]!r}: expected the eidos_copilot_dev database")
        return 2
    load_seed(SEED_FILE)  # W's rulesets / prompt (existing versions kept)
    reset_rules_cache()

    files = sorted(p for p in args.folder.rglob("*.xlsx") if not p.name.startswith((".~", "~$")))
    print(f"database: {db.rsplit('/', 1)[-1]} | storage: {get_settings().storage_root} | {len(files)} workbooks\n")
    results: dict[str, dict] = {}
    for path in files:
        data = path.read_bytes()  # the only access to the original
        wb = store_workbook(data, path.name, actor="acceptance")
        prof = profile_workbook(wb.id, actor="acceptance").body
        propose_schema(wb.id, use_llm=False, actor="acceptance")
        source = (latest_proposal(wb.id) or {}).get("meta", {}).get("source")
        approve_schema(wb.id, None, "acceptance", "deterministic acceptance run (no model)")
        reqs = normalize(wb.id, actor="acceptance")
        print(f"=== {path.parent.name}/{path.name}  (workbook {wb.id}, proposal: {source}, "
              f"discipline: {prof.get('discipline')})")
        for sp in prof["sheets"]:
            name = sp["sheet_name"]
            sreqs = [r for r in reqs if r.sheet_name == name]
            st = Counter(r.status for r in sreqs)
            targets = [c for c in sp["columns"] if c.get("target")]
            tdesc = ", ".join(f"{c['column']}={c.get('dimension_label') or c.get('header')}" for c in targets[:6])
            if len(targets) > 6:
                tdesc += f", ... ({len(targets)} target columns)"
            existing = [f"{r.target['cell']}({r.existing.kind}{': ' + r.existing.formula if r.existing.formula else ''})"
                        for r in sreqs if r.existing]
            print(f"  -- {name}: {sp['table_type']} | header rows {sp['header_rows']}"
                  + (f" | repeated headers {len(sp['repeated_header_rows'])}" if sp["repeated_header_rows"] else "")
                  + f" | data {sp['data_start_row']}..{sp['data_end_row']}")
            print(f"     roles: {_roles(sp['columns'])}")
            print(f"     unit source: {sp['unit_source'] or (sp.get('unit_from_header') or {}).get('unit')} | "
                  f"targets: {tdesc or '-'}")
            print(f"     rows: {sp['row_counts']} | item rows {sp['item_rows']} (with unit {sp['unit_rows']})")
            print(f"     requirements: {len(sreqs)} {dict(st)}")
            if existing:
                print(f"     existing preserved ({len(existing)}): {', '.join(existing[:8])}"
                      + (" ..." if len(existing) > 8 else ""))
            if sp["error_cells"]:
                print(f"     error cells kept: {', '.join(e['cell'] + ' ' + e['error'] for e in sp['error_cells'])}")
            flags = [r for r in sreqs if any("size_mismatch" in f for f in r.attributes.get("flags", []))]
            if flags:
                rows = sorted({r.source_row for r in flags})
                print(f"     size inch/mm mismatches flagged on {len(rows)} rows: {rows[:12]}")
            results[f"{path.name}::{name}"] = {"profile": sp, "reqs": sreqs, "status": st}
        print()

    # ---------------------------------------------------------------- expectations (plan) -> deviations
    def get(fname_part: str, sheet: str) -> dict | None:
        return next((v for k, v in results.items() if fname_part in k.split("::")[0] and k.endswith("::" + sheet)),
                    None)

    checks: list[tuple[str, bool, str]] = []

    def check(label, ok, got):
        checks.append((label, bool(ok), got))

    gc = get("CSA BOQ", "General Civil")
    if gc:
        p = gc["profile"]
        locs = [c for c in p["columns"] if c.get("dimension_kind") == "location"]
        i63 = next((r for r in gc["reqs"] if r.target["cell"] == "I63"), None)
        check("Civil General Civil: 101 description+unit rows", p["unit_rows"] == 101, p["unit_rows"])
        check("Civil General Civil: 61 location columns", len(locs) == 61, len(locs))
        check("Civil General Civil: unit in C", p["unit_source"] == "C", p["unit_source"])
        check("Civil General Civil: I63 existing formula preserved",
              i63 is not None and i63.status == "skipped_existing" and i63.existing.formula == "=94+75+102+82+77",
              i63.existing.model_dump() if i63 and i63.existing else None)
    gi = get("CSA BOQ", "GI")
    if gi:
        p = gi["profile"]
        locs = [c for c in p["columns"] if c.get("dimension_kind") == "location"]
        t = next((c for c in p["columns"] if c["column"] == "T"), {})
        check("Civil GI: 8 items", p["item_rows"] == 8, p["item_rows"])
        check("Civil GI: 19 location columns", len(locs) == 19,
              f"{len(locs)} in C..S ({sum(1 for c in locs if c['target'])} labelled targets; S has no label)")
        check("Civil GI: T total kept (formula, not a target)", t.get("role") == "total" and not t.get("target"),
              t.get("role"))
        check("Civil GI: unit in U", p["unit_source"] == "U", p["unit_source"])
    el = get("Electrical", "Sheet1")
    if el:
        check("Electrical: ~239 unit rows", abs(el["profile"]["unit_rows"] - 239) <= 3, el["profile"]["unit_rows"])
    ins = get("Instrumentation", "Instrumentation-BOQ_MTO")
    if ins:
        p = ins["profile"]
        areas = [c["dimension_label"] for c in p["columns"] if c.get("dimension_kind") == "area"]
        ex_rows = sorted({r.source_row for r in ins["reqs"] if r.existing})
        check("Instrumentation: ~231 unit rows", abs(p["unit_rows"] - 231) <= 3, p["unit_rows"])
        check("Instrumentation: F/G areas", areas == ["COT Area", "RT Area"], areas)
        check("Instrumentation: rows 34-36 existing", ex_rows == [34, 35, 36], ex_rows)
    cot = get("PP-MT-MTO", "COT")
    if cot:
        p = cot["profile"]
        revs = [c["dimension_label"] for c in p["columns"] if c["role"] == "revision_quantity"]
        ex_rows = sorted({r.source_row for r in cot["reqs"] if r.existing})
        check("Piping COT: 359 material rows (excl. repeated headers)", p["item_rows"] == 359,
              f"{p['item_rows']} numbered material rows + {len(p['repeated_header_rows'])} repeated header rows")
        check("Piping COT: R0/R1 revision columns", revs == ["R-0", "R-1"], revs)
        check("Piping COT: 21 rows with existing quantities", len(ex_rows) == 21, len(ex_rows))
        check("Piping COT: ~13 repeated headers", len(p["repeated_header_rows"]) == 13, len(p["repeated_header_rows"]))
    tk = [(k, v) for k, v in results.items() if "Tank" in k]
    if tk:
        types = {k.split("::")[1]: v["profile"]["table_type"] for k, v in tk}
        check("Tank MTO: Sheet1 comparison (BID / POST-BID)", types.get("Sheet1") == "comparison", types.get("Sheet1"))
        wb_sheets = [k for k, t in types.items() if t == "weight_breakup"]
        check("Tank MTO: 4 weight-breakup sheets", len(wb_sheets) == 4, wb_sheets)
        s1 = dict(tk).get(next(k for k, _ in tk if k.endswith("::Sheet1")))
        check("Tank MTO: #REF! in K23 kept and reported",
              any(e["cell"] == "K23" for e in s1["profile"]["error_cells"]), s1["profile"]["error_cells"])
    print("=== expectations")
    for label, ok, got in checks:
        print(f"  [{'ok' if ok else 'DEVIATION'}] {label}" + ("" if ok else f"  -> got {got}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
