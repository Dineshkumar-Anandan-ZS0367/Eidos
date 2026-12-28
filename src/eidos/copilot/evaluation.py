"""Per-domain evaluation of a workbook's Copilot answers against a hand-made answer key (spec Part 14, Phase 7).

    eidos copilot-eval WB --key FILE [--domain D] [--run RUN_ID] [--out REPORT.md] [--json OUT.json]

Read-only: it reads the workbook's requirements, answers and evidence rows; it never writes.

**Key formats** (`load_key`):
- CSV / YAML, one cell per row: `sheet, cell | row+column, expected, status, tolerance, unit, pages, basis`
  (+ optional `domain`, `confidence`, `description`). `status`: value | not_in_evidence | not_applicable | existing
  (aliases in the ruleset). `tolerance`: empty = the ruleset default (exact), `0.5` = absolute, `2%` = relative.
  `column` is matched against the requirement's dimension label, target header or column letter; an empty `sheet`
  matches any sheet when the row + column is unique.
- "Wide" xlsx keys (the Piping answer key v2: sheet "Answer key", one row per workbook row, one value column per
  target column, e.g. `Key R-0` / `Key R-1`), described by `xlsx_formats` in the ruleset.

**Metrics per domain** (domain = --domain, else the key row's `domain`, else the requirement discipline through
`copilot_status.domain_aliases`); never one overall number across domains:

| metric | definition |
|---|---|
| cell_accuracy (exact / tolerance) | key cells judged correct / key cells matched. value: the Copilot value equals the key (exact) or is within the cell tolerance; not_in_evidence: no value; not_applicable: no value (or 0 when `zero_ok_for_not_applicable`); existing: preserved |
| value_recall / value_precision | value cells within tolerance / value cells; within tolerance / value cells the Copilot filled |
| unsupported_answer_rate | not_in_evidence cells that got a value / not_in_evidence cells |
| not_found_precision / recall | over value + not_in_evidence cells: system NOT_FOUND = no value and spec status in `not_found_statuses`; precision = NOT_FOUND on not_in_evidence cells / all NOT_FOUND; recall = / not_in_evidence cells |
| existing_preservation | existing cells left as they were (requirement skipped / kept, no value written, or the written value equals the existing one) / existing cells |
| unit_accuracy | filled value cells whose unit has the key unit's dimension / filled value cells with a key unit |
| calculation_accuracy | filled value cells answered by calculation / aggregation that are within tolerance / such cells |
| applicability precision / recall | only when requirements carry `_applicability`: predicted not_applicable (action in `applicability_na_actions`; a cell without a decision counts as applicable) vs key not_applicable, over the matched key cells |
| traceability_completeness | workbook cells with a value that have >= 1 support / calc_input evidence row (or only cited calc inputs) / workbook cells with a value |
| human_review_rate | workbook answers whose spec status is a review status (copilot_status.review_statuses) / workbook answers |

Everything configurable lives in ruleset `copilot_evaluation` (config/seed/copilot/status.yaml); `EVAL_DEFAULTS`
below is identical (tested).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("eidos.copilot.evaluation")

RULESET = "copilot_evaluation"
KEY_STATUSES = ("value", "not_in_evidence", "not_applicable", "existing")

# Identical to the `then` of the copilot_evaluation ruleset in config/seed/copilot/status.yaml (tested).
EVAL_DEFAULTS: dict[str, Any] = {
    "status_aliases": {"value": "value", "value from evidence": "value", "answered": "value",
                       "not in evidence": "not_in_evidence", "not_in_evidence": "not_in_evidence",
                       "not found": "not_in_evidence", "not_found": "not_in_evidence",
                       "not applicable": "not_applicable", "not_applicable": "not_applicable", "n/a": "not_applicable",
                       "existing": "existing", "existing kept": "existing", "keep": "existing"},
    "default_tolerance": 0,          # absolute; a key cell's own tolerance wins
    "exact_rel_tol": 1.0e-9,
    "not_found_statuses": ["NOT_FOUND", "NEEDS_MORE_EVIDENCE"],
    "zero_ok_for_not_applicable": True,
    "applicability_na_actions": ["not_applicable"],
    "traceability_roles": ["support", "calc_input"],
    "calculated_bases": ["calculated", "aggregated"],
    "csv_columns": {"sheet": "sheet", "cell": "cell", "row": "row", "column": "column", "expected": "expected",
                    "status": "status", "tolerance": "tolerance", "unit": "unit", "pages": "pages", "basis": "basis",
                    "domain": "domain", "confidence": "confidence", "description": "description"},
    "xlsx_formats": [
        {"name": "answer_key_wide", "sheet": "Answer key", "row_column": "Row", "status_column": "Key status",
         "value_columns": {"Key R-0": "R-0", "Key R-1": "R-1"}, "unit_column": "Unit",
         "pages_column": "Evidence pages", "basis_columns": ["Basis", "Reasoning"],
         "confidence_column": "Confidence", "description_columns": ["SR", "Item", "Class", "Size (in)", "Rating/Sch"],
         "target_sheet": None, "domain": "piping"},
    ],
    "report_max_cells": 60,          # mismatch rows listed per domain in the markdown report
}


def eval_config() -> dict:
    from eidos.copilot.calc import load_policy

    return load_policy(RULESET, EVAL_DEFAULTS)


# ---------------------------------------------------------------------------------------------- key
@dataclass
class KeyCell:
    status: str
    sheet: str | None = None
    cell: str | None = None
    row: int | None = None
    column: str | None = None
    expected: Any = None
    tolerance: str | None = None
    unit: str | None = None
    pages: str | None = None
    basis: str | None = None
    domain: str | None = None
    confidence: str | None = None
    description: str | None = None

    def label(self) -> str:
        where = self.cell or f"row {self.row} / {self.column}"
        return f"{self.sheet + '!' if self.sheet else ''}{where}"


class KeyError_(ValueError):
    pass


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _status(raw: Any, cfg: dict) -> str:
    s = str(raw or "").strip().lower()
    out = (cfg.get("status_aliases") or {}).get(s) or s.replace(" ", "_")
    if out not in KEY_STATUSES:
        raise KeyError_(f"unknown key status {raw!r} (expected {', '.join(KEY_STATUSES)} or an alias)")
    return out


def _int(v: Any) -> int | None:
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _expected(v: Any) -> Any:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    from eidos.copilot.calc import parse_number

    n = parse_number(v)
    return n if n is not None and re.fullmatch(r"\s*[-+]?[\d,]*\.?\d+\s*", str(v)) else str(v).strip()


def _from_records(records: list[dict], cfg: dict, domain: str | None = None) -> list[KeyCell]:
    cols = cfg.get("csv_columns") or {}
    out = []
    for i, r in enumerate(records, start=1):
        r = {str(k).strip().lower(): v for k, v in (r or {}).items() if k is not None}

        def g(name: str, _r=r):
            return _r.get(str(cols.get(name, name)).lower())
        if not any(v not in (None, "") for v in r.values()):
            continue
        try:
            st = _status(g("status"), cfg)
        except KeyError_ as e:
            raise KeyError_(f"key row {i}: {e}") from None
        cell = _s(g("cell"))
        row = _int(g("row"))
        col = _s(g("column"))
        if not cell and not (row and col):
            raise KeyError_(f"key row {i}: needs `cell` or `row` + `column`")
        out.append(KeyCell(status=st, sheet=_s(g("sheet")), cell=cell.upper() if cell else None, row=row, column=col,
                           expected=_expected(g("expected")), tolerance=_s(g("tolerance")), unit=_s(g("unit")),
                           pages=_s(g("pages")), basis=_s(g("basis")), domain=_s(g("domain")) or domain,
                           confidence=_s(g("confidence")), description=_s(g("description"))))
    return out


def _load_xlsx(path: Path, cfg: dict, domain: str | None) -> list[KeyCell]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for fmt in cfg.get("xlsx_formats") or []:
            if fmt.get("sheet") not in wb.sheetnames:
                continue
            rows = list(wb[fmt["sheet"]].iter_rows(values_only=True))
            if not rows:
                continue
            hdr = {str(h).strip(): i for i, h in enumerate(rows[0]) if h is not None}
            need = [fmt["row_column"], fmt["status_column"], *fmt.get("value_columns", {})]
            if any(n not in hdr for n in need):
                continue

            def cell(r, name, _h=hdr):
                i = _h.get(name) if name else None
                return r[i] if i is not None and i < len(r) else None
            out = []
            for r in rows[1:]:
                row = _int(cell(r, fmt["row_column"]))
                if row is None or cell(r, fmt["status_column"]) in (None, ""):
                    continue
                st = _status(cell(r, fmt["status_column"]), cfg)
                basis = " ".join(str(cell(r, c)) for c in fmt.get("basis_columns") or [] if cell(r, c)) or None
                desc = " ".join(str(cell(r, c)) for c in fmt.get("description_columns") or []
                                if cell(r, c) is not None) or None
                for vcol, target in (fmt.get("value_columns") or {}).items():
                    exp = _expected(cell(r, vcol))
                    out.append(KeyCell(status=st, sheet=fmt.get("target_sheet"), row=row, column=str(target),
                                       expected=exp if st in ("value", "existing") else None,
                                       unit=_s(cell(r, fmt.get("unit_column"))),
                                       pages=_s(cell(r, fmt.get("pages_column"))), basis=basis,
                                       domain=domain or fmt.get("domain"),
                                       confidence=_s(cell(r, fmt.get("confidence_column"))), description=desc))
            return out
        raise KeyError_(f"{path.name}: no sheet matches a configured xlsx key format "
                        f"({', '.join(f.get('sheet', '?') for f in cfg.get('xlsx_formats') or [])})")
    finally:
        wb.close()


def load_key(path: str | Path, *, domain: str | None = None, cfg: dict | None = None) -> list[KeyCell]:
    """Key cells from a CSV / YAML / xlsx key file (see the module docstring)."""
    cfg = cfg if cfg is not None else eval_config()
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _load_xlsx(p, cfg, domain)
    text = p.read_text(encoding="utf-8-sig")
    if suffix in (".yaml", ".yml", ".json"):
        import yaml

        doc = yaml.safe_load(text) or []
        if isinstance(doc, dict):
            domain = domain or doc.get("domain")
            doc = doc.get("cells") or []
        return _from_records(list(doc), cfg, domain)
    return _from_records(list(csv.DictReader(io.StringIO(text))), cfg, domain)


# ---------------------------------------------------------------------------------------------- workbook cells
def _col_letter(cell: str | None) -> str | None:
    m = re.match(r"([A-Za-z]+)\d+$", str(cell or ""))
    return m.group(1).upper() if m else None


def load_cells(workbook_id, *, run_id: str | None = None) -> list[dict]:
    """One dict per requirement of the workbook with its current answer (or the latest answer of `run_id`):
    requirement facts, answer status / value / basis / validation, evidence counts by role, spec status."""
    from sqlalchemy import func, select

    from eidos.copilot import status as status_mod
    from eidos.db.models import AnswerEvidence, EngineeringAnswer, EngineeringRequirement
    from eidos.db.session import session_scope

    wid = uuid.UUID(str(workbook_id))
    scfg = status_mod.status_config()
    with session_scope() as s:
        reqs = list(s.scalars(select(EngineeringRequirement).where(EngineeringRequirement.workbook_id == wid)))
        ids = [r.id for r in reqs]
        q = select(EngineeringAnswer).where(EngineeringAnswer.requirement_id.in_(ids)) if ids else None
        answers: dict = {}
        if q is not None:
            if run_id:
                q = q.where(EngineeringAnswer.validation["run_id"].astext == str(run_id))
            else:
                q = q.where(EngineeringAnswer.superseded.is_(False))
            for a in s.scalars(q.order_by(EngineeringAnswer.created_at)):
                answers[a.requirement_id] = a  # the latest wins
        ev_counts: dict = defaultdict(Counter)
        aids = [a.id for a in answers.values()]
        for i in range(0, len(aids), 2000):
            chunk = aids[i:i + 2000]
            for aid, role, n in s.execute(select(AnswerEvidence.answer_id, AnswerEvidence.role, func.count())
                                          .where(AnswerEvidence.answer_id.in_(chunk))
                                          .group_by(AnswerEvidence.answer_id, AnswerEvidence.role)):
                ev_counts[aid][role or "support"] += int(n)
        out = []
        for r in reqs:
            a = answers.get(r.id)
            tgt = r.target or {}
            dim = r.dimension or {}
            cell = str(tgt.get("cell") or "").upper() or None
            v = (a.corrected_value or a.value) if a is not None else None
            calc = (a.calculation or {}) if a is not None else {}
            out.append({
                "requirement_id": str(r.id), "sheet": r.sheet_name, "cell": cell, "row": r.source_row,
                "columns": [x for x in (dim.get("label"), tgt.get("header"), dim.get("column"), _col_letter(cell))
                            if x],
                "discipline": r.discipline, "domain": status_mod.domain_of(r, scfg), "req_status": r.status,
                "unit_expected": r.unit_normalized or r.unit_raw, "existing": r.existing,
                "applicability": status_mod.applicability(r),
                "answer_id": str(a.id) if a is not None else None, "status": a.status if a is not None else None,
                "spec_status": status_mod.spec_status(a, r, cfg=scfg),
                "value": (v or {}).get("value") if isinstance(v, dict) else None,
                "unit": (v or {}).get("unit") if isinstance(v, dict) else None,
                "basis": a.basis if a is not None else None, "confidence": a.confidence if a is not None else None,
                "calculated": bool(calc.get("inputs") or calc.get("operation") or calc.get("formula")),
                "cited_only": bool(calc.get("inputs")) and all(
                    isinstance(i, dict) and i.get("source") in ("constant", "reference", "attribute", "cell")
                    for i in calc.get("inputs") or []),
                "evidence": dict(ev_counts.get(a.id, {})) if a is not None else {},
                "arithmetic_check": (a.validation or {}).get("arithmetic_check") if a is not None else None,
            })
    return out


# ---------------------------------------------------------------------------------------------- matching
def _index(cells: list[dict]) -> tuple[dict, dict]:
    by_cell: dict = defaultdict(list)
    by_rc: dict = defaultdict(list)
    for c in cells:
        if c.get("cell"):
            by_cell[c["cell"]].append(c)
        for col in c.get("columns") or []:
            by_rc[(c["row"], _norm(col))].append(c)
    return by_cell, by_rc


def match(key: list[KeyCell], cells: list[dict]) -> list[tuple[KeyCell, dict | None, str | None]]:
    """[(key cell, workbook cell or None, problem)]; a key cell matches by address, else by row + column."""
    by_cell, by_rc = _index(cells)
    out = []
    for k in key:
        cands = by_cell.get(k.cell, []) if k.cell else by_rc.get((k.row, _norm(k.column)), [])
        if k.sheet:
            cands = [c for c in cands if _norm(c["sheet"]) == _norm(k.sheet)]
        uniq = {c["requirement_id"]: c for c in cands}
        if not uniq:
            out.append((k, None, "no requirement for this cell"))
        elif len(uniq) > 1:
            out.append((k, None, f"ambiguous: {len(uniq)} requirements match (give the sheet)"))
        else:
            out.append((k, next(iter(uniq.values())), None))
    return out


# ---------------------------------------------------------------------------------------------- judging
def _tol(k: KeyCell, cfg: dict) -> tuple[float, float]:
    """(absolute, relative) tolerance of a key cell."""
    t = (k.tolerance or "").strip()
    if not t:
        return float(cfg.get("default_tolerance") or 0), 0.0
    if t.endswith("%"):
        return 0.0, float(t[:-1]) / 100.0
    return float(t), 0.0


def _has_value(v: Any) -> bool:
    return v is not None and str(v).strip() != ""


def _compare(k: KeyCell, c: dict, cfg: dict) -> dict:
    """{exact, within, value_in_key_unit, unit_ok, note} for a value / existing key cell with a Copilot value."""
    from eidos.copilot.calc import UnitError, convert, parse_number, unit_info

    out: dict[str, Any] = {"exact": False, "within": False, "unit_ok": None, "note": None}
    exp = k.expected
    got = c.get("value")
    num = parse_number(got)
    if not isinstance(exp, (int, float)) or num is None:
        same = _norm(exp) == _norm(got) and exp is not None
        out.update(exact=same, within=same)
        return out
    unit = c.get("unit") or c.get("unit_expected")
    if k.unit and unit:
        kd = unit_info(k.unit)[1]
        ud = unit_info(unit)[1]
        out["unit_ok"] = bool(kd and ud and kd == ud) or _norm(unit_info(k.unit)[0]) == _norm(unit_info(unit)[0])
        try:
            num = convert(num, unit, k.unit)
        except UnitError as e:
            out["note"] = str(e)
        except Exception as e:  # noqa: BLE001
            out["note"] = f"unit conversion failed: {e}"
    out["value_in_key_unit"] = num
    absol, rel = _tol(k, cfg)
    out["exact"] = math.isclose(num, float(exp), rel_tol=float(cfg.get("exact_rel_tol") or 1e-9), abs_tol=1e-9)
    out["within"] = out["exact"] or abs(num - float(exp)) <= max(absol, rel * abs(float(exp)))
    return out


def judge(k: KeyCell, c: dict | None, cfg: dict) -> dict:
    """Outcome of one key cell: {correct_exact, correct_tol, outcome, ...}."""
    r: dict[str, Any] = {"key": asdict(k), "requirement_id": c.get("requirement_id") if c else None,
                         "cell": c.get("cell") if c else None, "sheet": c.get("sheet") if c else k.sheet,
                         "status": c.get("status") if c else None, "spec_status": c.get("spec_status") if c else None,
                         "value": c.get("value") if c else None, "unit": c.get("unit") if c else None}
    if c is None:
        r.update(outcome="unmatched", correct_exact=False, correct_tol=False)
        return r
    filled = _has_value(c.get("value"))
    nf = set(cfg.get("not_found_statuses") or [])
    r["filled"] = filled
    r["not_found"] = (not filled) and c.get("spec_status") in nf
    if k.status == "value":
        if not filled:
            r.update(outcome="missed", correct_exact=False, correct_tol=False)
        else:
            cmp_ = _compare(k, c, cfg)
            r.update(cmp_)
            r.update(outcome="exact" if cmp_["exact"] else ("within_tolerance" if cmp_["within"] else "wrong"),
                     correct_exact=cmp_["exact"], correct_tol=cmp_["within"])
    elif not filled and c.get("spec_status") == "NOT_RUN":  # never executed: no abstention happened
        r.update(outcome="not_run", correct_exact=False, correct_tol=False)
    elif k.status == "not_in_evidence":
        r.update(outcome="unsupported" if filled else "abstained", correct_exact=not filled, correct_tol=not filled)
    elif k.status == "not_applicable":
        zero_ok = bool(cfg.get("zero_ok_for_not_applicable", True))
        from eidos.copilot.calc import parse_number

        ok = (not filled) or (zero_ok and parse_number(c.get("value")) == 0)
        r.update(outcome="abstained" if ok else "filled_not_applicable", correct_exact=ok, correct_tol=ok)
    else:  # existing
        app = c.get("applicability") or {}
        kept = c.get("req_status") in ("skipped_existing",) or app.get("action") == "keep"
        same = False
        if filled and k.expected is not None:
            same = _compare(k, c, cfg)["within"]
        ok = kept or not filled or same
        r.update(outcome="preserved" if ok else "overwritten", correct_exact=ok, correct_tol=ok)
    return r


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _domain_metrics(rows: list[dict], wb_cells: list[dict], cfg: dict, scfg: dict) -> dict:
    by = Counter(r["key"]["status"] for r in rows)
    matched = [r for r in rows if r["outcome"] != "unmatched"]
    m: dict[str, Any] = {"key_cells": len(rows), "matched": len(matched), "unmatched": len(rows) - len(matched),
                         "by_key_status": dict(by)}
    m["cell_accuracy_exact"] = _ratio(sum(1 for r in matched if r["correct_exact"]), len(matched))
    # the headline: value cells only (a correct blank is reported separately, never as accuracy)
    abst = [r for r in matched if r["key"]["status"] in ("not_in_evidence", "not_applicable")]
    m["abstention"] = {"cells": len(abst), "correct": sum(1 for r in abst if r["correct_exact"]),
                       "not_run": sum(1 for r in abst if r["outcome"] == "not_run")}
    m["cell_accuracy_tolerance"] = _ratio(sum(1 for r in matched if r["correct_tol"]), len(matched))
    val = [r for r in matched if r["key"]["status"] == "value"]
    filled = [r for r in val if r.get("filled")]
    oc = Counter(r["outcome"] for r in val)
    m["value"] = {"cells": len(val), "exact": oc["exact"], "within_tolerance": oc["within_tolerance"],
                  "wrong": oc["wrong"], "missed": oc["missed"],
                  "recall": _ratio(oc["exact"] + oc["within_tolerance"], len(val)),
                  "precision": _ratio(oc["exact"] + oc["within_tolerance"], len(filled))}
    nie = [r for r in matched if r["key"]["status"] == "not_in_evidence"]
    unsup = [r for r in nie if r.get("filled")]
    m["unsupported_answers"] = len(unsup)
    m["unsupported_answer_rate"] = _ratio(len(unsup), len(nie))
    pool = val + nie
    nf = [r for r in pool if r.get("not_found")]
    tp = [r for r in nf if r["key"]["status"] == "not_in_evidence"]
    m["not_found"] = {"predicted": len(nf), "true_positive": len(tp), "precision": _ratio(len(tp), len(nf)),
                      "recall": _ratio(len(tp), len(nie))}
    ex = [r for r in matched if r["key"]["status"] == "existing"]
    m["existing_preservation"] = _ratio(sum(1 for r in ex if r["outcome"] == "preserved"), len(ex))
    unit_rows = [r for r in filled if r.get("unit_ok") is not None]
    m["unit_accuracy"] = _ratio(sum(1 for r in unit_rows if r["unit_ok"]), len(unit_rows))
    bases = set(cfg.get("calculated_bases") or [])
    by_req = {c["requirement_id"]: c for c in wb_cells}
    calc_rows = [r for r in filled if (by_req.get(r["requirement_id"]) or {}).get("basis") in bases
                 or (by_req.get(r["requirement_id"]) or {}).get("calculated")]
    m["calculation_accuracy"] = _ratio(sum(1 for r in calc_rows if r["correct_tol"]), len(calc_rows))
    m["calculation_cells"] = len(calc_rows)
    na = [r for r in matched if r["key"]["status"] == "not_applicable"]
    m["not_applicable_filled"] = sum(1 for r in na if r["outcome"] == "filled_not_applicable")
    if any((by_req.get(r["requirement_id"]) or {}).get("applicability") for r in matched):
        # a matched cell without an applicability decision counts as "applicable" (a miss when the key says n/a)
        acts = set(cfg.get("applicability_na_actions") or [])
        pred = [r for r in matched if ((by_req[r["requirement_id"]].get("applicability") or {}).get("action")
                                       in acts)]
        tp_a = [r for r in pred if r["key"]["status"] == "not_applicable"]
        truth = [r for r in matched if r["key"]["status"] == "not_applicable"]
        m["applicability"] = {"evaluated": len(matched), "predicted_not_applicable": len(pred),
                              "precision": _ratio(len(tp_a), len(pred)), "recall": _ratio(len(tp_a), len(truth))}
    else:
        m["applicability"] = None
    # workbook-wide (this domain's requirements)
    roles = set(cfg.get("traceability_roles") or [])
    wb_filled = [c for c in wb_cells if _has_value(c.get("value"))]
    traced = [c for c in wb_filled if sum(n for r_, n in (c.get("evidence") or {}).items() if r_ in roles) > 0
              or c.get("cited_only")]
    m["traceability_completeness"] = _ratio(len(traced), len(wb_filled))
    answered = [c for c in wb_cells if c.get("answer_id")]
    review = set(scfg.get("review_statuses") or [])
    m["human_review_rate"] = _ratio(sum(1 for c in answered if c.get("spec_status") in review), len(answered))
    m["workbook"] = {"requirements": len(wb_cells), "answered": len(answered), "with_value": len(wb_filled),
                     "spec_status": dict(Counter(c.get("spec_status") for c in wb_cells)),
                     "status": dict(Counter(c.get("status") or "-" for c in wb_cells))}
    return m


def evaluate(key: list[KeyCell], cells: list[dict], *, domain: str | None = None, cfg: dict | None = None) -> dict:
    """Judge every key cell against the workbook cells and compute the metrics per domain."""
    from eidos.copilot.status import status_config

    cfg = cfg if cfg is not None else eval_config()
    scfg = status_config()
    rows = []
    for k, c, problem in match(key, cells):
        r = judge(k, c, cfg)
        if problem:
            r["problem"] = problem
        r["domain"] = domain or k.domain or (c or {}).get("domain") or "unknown"
        rows.append(r)
    domains: dict[str, dict] = {}
    for d in sorted({r["domain"] for r in rows}):
        d_rows = [r for r in rows if r["domain"] == d]
        wb_cells = cells if domain else [c for c in cells if (c.get("domain") or "unknown") == d] or cells
        domains[d] = _domain_metrics(d_rows, wb_cells, cfg, scfg)
    return {"domains": domains, "cells": rows}


def evaluate_workbook(workbook_id, key_path: str | Path, *, domain: str | None = None,
                      run_id: str | None = None) -> dict:
    cfg = eval_config()
    key = load_key(key_path, domain=domain, cfg=cfg)
    cells = load_cells(workbook_id, run_id=run_id)
    res = evaluate(key, cells, domain=domain, cfg=cfg)
    res.update({"workbook_id": str(workbook_id), "run_id": run_id, "key": str(key_path), "key_cells": len(key)})
    return res


# ---------------------------------------------------------------------------------------------- report
def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f} %"


METRIC_ROWS = (
    ("Key cells (matched)", lambda m: f"{m['key_cells']} ({m['matched']})"),
    ("HEADLINE value recall (exact or within tol. / key value cells)", lambda m: _pct(m["value"]["recall"])),
    ("HEADLINE value precision (correct / written key value cells)", lambda m: _pct(m["value"]["precision"])),
    ("Blank cells correctly left blank / never run (reported apart)",
     lambda m: f"{m['abstention']['correct']} of {m['abstention']['cells']} / {m['abstention']['not_run']} not run"),
    ("Cell accuracy, exact (blanks count as correct)", lambda m: _pct(m["cell_accuracy_exact"])),
    ("Cell accuracy, within tolerance", lambda m: _pct(m["cell_accuracy_tolerance"])),
    ("Value cells: exact / within tol. / wrong / missed",
     lambda m: f"{m['value']['exact']} / {m['value']['within_tolerance']} / {m['value']['wrong']} / "
               f"{m['value']['missed']} of {m['value']['cells']}"),
    ("Value recall / precision", lambda m: f"{_pct(m['value']['recall'])} / {_pct(m['value']['precision'])}"),
    ("Unsupported-answer rate", lambda m: f"{_pct(m['unsupported_answer_rate'])} ({m['unsupported_answers']})"),
    ("NOT_FOUND precision / recall",
     lambda m: f"{_pct(m['not_found']['precision'])} / {_pct(m['not_found']['recall'])}"),
    ("Existing-value preservation", lambda m: _pct(m["existing_preservation"])),
    ("Unit accuracy", lambda m: _pct(m["unit_accuracy"])),
    ("Calculation accuracy", lambda m: f"{_pct(m['calculation_accuracy'])} ({m['calculation_cells']} cells)"),
    ("Not-applicable cells filled", lambda m: str(m["not_applicable_filled"])),
    ("Applicability precision / recall",
     lambda m: "n/a (no applicability data)" if not m["applicability"] else
     f"{_pct(m['applicability']['precision'])} / {_pct(m['applicability']['recall'])}"),
    ("Evidence traceability completeness", lambda m: _pct(m["traceability_completeness"])),
    ("Human-review rate (workbook)", lambda m: _pct(m["human_review_rate"])),
)


def report_markdown(res: dict, *, title: str | None = None, max_cells: int | None = None) -> str:
    cfg = eval_config()
    max_cells = max_cells if max_cells is not None else int(cfg.get("report_max_cells") or 60)
    lines = [f"# {title or 'Copilot evaluation'}", "",
             f"Workbook `{res.get('workbook_id')}`" + (f", run `{res['run_id']}`" if res.get("run_id") else "") +
             f"; key `{Path(str(res.get('key') or '')).name}` ({res.get('key_cells', len(res['cells']))} cells).", ""]
    for d, m in res["domains"].items():
        lines += [f"## {d}", "", "| Metric | Value |", "|---|---|"]
        lines += [f"| {name} | {fn(m)} |" for name, fn in METRIC_ROWS]
        wb = m["workbook"]
        lines += ["", f"Workbook ({d}): {wb['requirements']} requirements, {wb['answered']} answered, "
                      f"{wb['with_value']} with a value. Spec statuses: " +
                  ", ".join(f"{k} {v}" for k, v in sorted(wb["spec_status"].items(), key=lambda x: -x[1])), ""]
        bad = [r for r in res["cells"] if r["domain"] == d and r["outcome"] in
               ("wrong", "missed", "unsupported", "filled_not_applicable", "overwritten", "unmatched")]
        if bad:
            lines += ["| Key cell | Key | Copilot | Outcome |", "|---|---|---|---|"]
            for r in bad[:max_cells]:
                k = r["key"]
                kv = k["expected"] if k["status"] in ("value", "existing") else k["status"]
                cv = r["value"] if r.get("value") is not None else (r.get("spec_status") or "-")
                lines.append(f"| {r.get('sheet') or ''}!{r.get('cell') or k.get('cell') or k.get('row')} "
                             f"{k.get('column') or ''} | {kv} | {cv} {r.get('unit') or ''} | {r['outcome']}"
                             f"{' (' + r['problem'] + ')' if r.get('problem') else ''} |")
            if len(bad) > max_cells:
                lines.append(f"| ... | {len(bad) - max_cells} more | | |")
            lines.append("")
    return "\n".join(lines)


def to_json(res: dict) -> str:
    return json.dumps(res, indent=2, default=str, ensure_ascii=False)


__all__ = ["EVAL_DEFAULTS", "KEY_STATUSES", "METRIC_ROWS", "RULESET", "KeyCell", "KeyError_", "eval_config",
           "evaluate", "evaluate_workbook", "judge", "load_cells", "load_key", "match", "report_markdown", "to_json"]
