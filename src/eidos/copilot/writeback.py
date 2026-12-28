"""Excel write-back with an evidence trail and an integrity check (package R).

`export(workbook_id, approved_only=True)` works on a COPY of the stored original (Workbook.storage_uri; the
original is never opened for writing):

1. Selects the current answers to write: approved ones (the engineer's correction wins over the computed value);
   with approved_only=False (draft) every answer that has a value, except rejected ones.
2. Writes a value only into a target cell that is writable, empty in the original, not a formula, not an error and
   not a covered cell of a merged range. Existing values, formulas and `#REF!` are never touched.
3. Adds a "Copilot Evidence" sheet (cell, value, unit, status, basis, sources with doc number / revision / page /
   region, retrieval methods, approval, written or why not) and a short cell comment on every written cell. The
   draft export also colours the target cells by status (copilot_writeback.status_fills) and gets its own name.
4. Traceability (ruleset copilot_viewer, default on): a worksheet with one row per Copilot cell from its
   provenance (value, unit, fill method, status, sources, calculation, validation, reviewer, decision, version),
   added inside the package by `xlsx_patch.add_sheet_parts` (text edits; every other part byte-identical).
5. Integrity check: reopens the original and the output; every cell outside the written targets must have the same
   value / formula, the merged ranges and sheet order must be identical. Any mismatch fails the export (the output
   is deleted) - a zero-answer round trip is therefore identical to the original.

Limits of openpyxl (reported in the result): charts, images and some extensions of the original are not carried
over; .xlsm macros are dropped (keep_vba=False) and the copy is saved as .xlsx.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.cell import coordinate_from_string
from sqlalchemy import select

from eidos.copilot.answers import current_answers, effective_value
from eidos.copilot.calc import load_policy
from eidos.db.models import AnswerEvidence, HitlApproval, Workbook
from eidos.db.session import session_scope

log = logging.getLogger("eidos.copilot.writeback")

EVIDENCE_COLUMNS = ["Sheet", "Cell", "Row", "Item", "Description", "Value", "Unit", "Status", "Basis",
                    "Confidence", "Sources", "Retrieval methods", "Approval", "Written", "Note", "Answer ID"]


class ExportError(Exception):
    status = 409


class ExportIntegrityError(ExportError):
    status = 500

    def __init__(self, mismatches: list[dict]):
        super().__init__(f"integrity check failed: {len(mismatches)} cell(s) differ from the original")
        self.mismatches = mismatches


# ---------------------------------------------------------------------------------------------- helpers
def original_path(wb: Workbook) -> Path:
    uri = wb.storage_uri or ""
    if uri.startswith("file://"):
        from eidos.storage import get_storage

        return get_storage().local_path(uri)
    return Path(uri)


def _cell_norm(v: Any) -> Any:
    """Comparable form of a cell value (array / data-table formulas compared by their text)."""
    if v is None:
        return None
    cls = type(v).__name__
    if cls == "ArrayFormula":
        return ("array", str(getattr(v, "ref", "")), str(getattr(v, "text", "")))
    if cls == "DataTableFormula":
        return ("table", tuple(sorted((k, str(x)) for k, x in vars(v).items())))
    if isinstance(v, datetime):
        return ("dt", v.isoformat())
    return v


def _is_formula(cell) -> bool:
    v = cell.value
    return cell.data_type == "f" or (isinstance(v, str) and v.startswith("=")) or \
        type(v).__name__ in ("ArrayFormula", "DataTableFormula")


def _is_error(cell) -> bool:
    return cell.data_type == "e" or (isinstance(cell.value, str) and cell.value.startswith("#")
                                     and cell.value.rstrip("!?").upper() in ("#REF", "#VALUE", "#DIV/0", "#N/A",
                                                                             "#NAME", "#NUM", "#NULL"))


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _norm_coord(cell: str) -> str | None:
    try:
        col, row = coordinate_from_string(str(cell).replace("$", "").strip().upper())
        return f"{col}{row}"
    except Exception:  # noqa: BLE001
        return None


def _has_existing(ex: Any) -> bool:
    return isinstance(ex, dict) and (not _blank(ex.get("value")) or bool(ex.get("formula")))


def _write_value(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip()
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    if re.fullmatch(r"[-+]?\d*\.\d+", s):
        return float(s)
    return s


def _sources(evs: list[AnswerEvidence], limit: int | None = None) -> str:
    parts = []
    for e in evs:
        if e.role in ("conflict", "rejected"):
            continue
        doc = e.doc_number or (str(e.document_version_id)[:8] if e.document_version_id else "?")
        bits = [doc]
        if e.revision:
            bits.append(f"rev {e.revision}")
        if e.page_number is not None:
            bits.append(f"p.{e.page_number}")
        if e.region_id:
            bits.append(f"region {str(e.region_id)[:8]}")
        parts.append(" ".join(bits))
    uniq = list(dict.fromkeys(parts))
    if limit is not None and len(uniq) > limit:
        return "; ".join(uniq[:limit]) + f"; +{len(uniq) - limit} more"
    return "; ".join(uniq)


def _approval_text(a, approvals: list[HitlApproval]) -> str:
    if approvals:
        x = approvals[0]
        when = x.created_at.strftime("%Y-%m-%d %H:%M") if x.created_at else ""
        return f"{x.action} by {x.actor} {when}" + (f": {x.note}" if x.note else "")
    if a.reviewed_by:
        return f"{a.status} by {a.reviewed_by}"
    return "not reviewed"


def _sheet_name(wb, wanted: str) -> str:
    name, k = wanted[:31], 2
    while name in wb.sheetnames:
        suffix = f" ({k})"
        name = wanted[:31 - len(suffix)] + suffix
        k += 1
    return name


# ---------------------------------------------------------------------------------------------- integrity
def integrity_check(original: Path, output: Path, targets: set[tuple[str, str]], added_sheets: list[str]) -> list[dict]:
    """Mismatches between original and output outside `targets` ({(sheet, coord)}); [] when identical."""
    a = load_workbook(original, data_only=False, keep_vba=False)
    b = load_workbook(output, data_only=False, keep_vba=False)
    out: list[dict] = []
    expected = list(a.sheetnames)
    got = [n for n in b.sheetnames if n not in added_sheets]
    if expected != got:
        out.append({"kind": "sheets", "original": expected, "output": got})
    for name in expected:
        if name not in b.sheetnames:
            continue
        wa, wb_ = a[name], b[name]
        coords = set(wa._cells) | set(wb_._cells)
        for (r, c) in sorted(coords):
            ca, cb = wa._cells.get((r, c)), wb_._cells.get((r, c))
            va = _cell_norm(ca.value) if ca is not None else None
            vb = _cell_norm(cb.value) if cb is not None else None
            coord = (ca or cb).coordinate
            if (name, coord) in targets:
                continue
            if va != vb:
                out.append({"kind": "cell", "sheet": name, "cell": coord, "original": repr(va)[:200],
                            "output": repr(vb)[:200]})
                if len(out) > 200:
                    return out
        ma = sorted(str(m) for m in wa.merged_cells.ranges)
        mb = sorted(str(m) for m in wb_.merged_cells.ranges)
        if ma != mb:
            out.append({"kind": "merged", "sheet": name, "missing": sorted(set(ma) - set(mb))[:20],
                        "extra": sorted(set(mb) - set(ma))[:20]})
    return out


# ---------------------------------------------------------------------------------------------- export
def _traceability(workbook_id, traceability: bool | None, sheet_order: list[str]) -> tuple[str, list[list]] | None:
    """(sheet name, rows incl. header) of the Traceability sheet, or None when it is off (ruleset default)."""
    from eidos.copilot import provenance

    cfg = provenance.viewer_config()
    if traceability is None:
        traceability = bool(cfg.get("traceability_default", True))
    if not traceability:
        return None
    header = list(cfg.get("traceability_columns") or provenance.VIEWER_DEFAULTS["traceability_columns"])
    header += provenance._status_columns()  # spec status + confidence factors (ruleset copilot_status)
    rows = provenance.traceability_rows(workbook_id, sheet_order)
    if not rows:  # nothing filled by Copilot: a zero-answer round trip stays identical to the original
        return None
    return str(cfg.get("traceability_sheet_name") or "Traceability"), [header, *rows]


def export_detail(workbook_id, *, approved_only: bool = True, out_dir: Path | None = None,
                  actor: str = "engineer", request=None, traceability: bool | None = None,
                  spec_check: bool | None = None) -> dict:
    """Build the filled copy; returns {path, filename, written, skipped, evidence_rows, mismatches, notes,
    traceability_sheet, spec_check_sheet}. `traceability` (None = ruleset copilot_viewer.traceability_default) adds
    a worksheet with one row per Copilot cell (value, fill method, status, sources, calculation, validation,
    review); `spec_check` (None = ruleset copilot_spec_check.export.default) adds the latest specification check,
    one row per checked workbook row. Both are added sheets: the original's cells are never changed by them."""
    policy = load_policy("copilot_writeback")
    wid = uuid.UUID(str(workbook_id))
    with session_scope() as s:
        wbrow = s.get(Workbook, wid)
        if wbrow is None:
            raise ExportError("workbook not found")
        src = original_path(wbrow)
        filename = wbrow.filename or "workbook.xlsx"
        rows = []
        for a, r in current_answers(s, wid):
            evs = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id)
                                 .order_by(AnswerEvidence.created_at, AnswerEvidence.id)))
            apps = list(s.scalars(select(HitlApproval).where(HitlApproval.target_kind == "answer",
                                                             HitlApproval.target_id == a.id)
                                  .order_by(HitlApproval.created_at.desc()).limit(1)))
            rows.append({"answer_id": str(a.id), "status": a.status, "basis": a.basis, "confidence": a.confidence,
                         "value": effective_value(a), "corrected": bool(a.corrected_value),
                         "sheet": r.sheet_name, "row": r.source_row, "cell": (r.target or {}).get("cell"),
                         "writable": bool((r.target or {}).get("writable", True)), "existing": r.existing,
                         "req_status": r.status, "item": r.item_code, "description": r.description_raw,
                         "unit": r.unit_normalized or r.unit_raw, "sources": _sources(evs),
                         "sources_short": _sources(evs, int(policy.get("comment_max_sources") or 3)),
                         "methods": ", ".join(sorted({e.retrieval_method for e in evs if e.retrieval_method})),
                         "approval": _approval_text(a, apps)})
    if not src.exists():
        raise ExportError(f"the stored original is missing: {src}")
    stem = Path(filename).stem
    suffix = policy.get("approved_suffix") if approved_only else policy.get("draft_suffix")
    out_name = f"{stem}{suffix}.xlsx"
    out_dir = Path(out_dir) if out_dir else _export_dir(wid)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / out_name
    notes = []
    if src.suffix.lower() == ".xlsm":
        notes.append("macros of the .xlsm original are not carried over (saved as .xlsx)")

    with tempfile.TemporaryDirectory(prefix="copilot_export_") as td:
        work = Path(td) / ("work" + src.suffix.lower())
        shutil.copyfile(src, work)  # the original itself is only ever read
        wb = load_workbook(work, data_only=False, keep_vba=False)
        if getattr(wb, "_charts", None) or any(getattr(ws, "_charts", None) or getattr(ws, "_images", None)
                                               for ws in wb.worksheets):
            notes.append("charts / images of the original are not preserved by openpyxl")
        fills = policy.get("status_fills") or {}
        patch_writes: dict[tuple[str, str], Any] = {}
        written: list[dict] = []
        skipped: list[dict] = []
        targets: set[tuple[str, str]] = set()
        for row in rows:
            row["written"], row["note"] = False, ""
            val = row["value"]
            if approved_only and row["status"] != "approved":
                row["note"] = "not approved"
                continue
            if row["status"] == "rejected":
                row["note"] = "rejected"
                continue
            if not val or val.get("value") is None or (isinstance(val.get("value"), str) and not val["value"].strip()):
                row["note"] = "no value"
                continue
            coord = _norm_coord(row["cell"] or "")
            reason = None
            if row["sheet"] not in wb.sheetnames:
                reason = "sheet not found"
            elif coord is None:
                reason = "no target cell"
            elif not row["writable"]:
                reason = "target not writable"
            elif _has_existing(row["existing"]) or row["req_status"] == "skipped_existing":
                reason = "existing value kept"
            else:
                cell = wb[row["sheet"]][coord]
                if isinstance(cell, MergedCell):
                    reason = "covered cell of a merged range"
                elif _is_formula(cell):
                    reason = "formula kept"
                elif _is_error(cell):
                    reason = "error value kept"
                elif not _blank(cell.value):
                    reason = "existing value kept"
            if reason:
                row["note"] = reason
                skipped.append({"answer_id": row["answer_id"], "sheet": row["sheet"], "cell": row["cell"],
                                "reason": reason})
                continue
            if approved_only:  # surgical patch of the original package (images / links / styles kept)
                patch_writes[(row["sheet"], coord)] = _write_value(val.get("value"))
                targets.add((row["sheet"], coord))
                row["written"], row["note"] = True, ("corrected by engineer" if row["corrected"] else "")
                written.append({"answer_id": row["answer_id"], "sheet": row["sheet"], "cell": coord,
                                "value": val.get("value"), "unit": val.get("unit"), "status": row["status"]})
                continue
            cell = wb[row["sheet"]][coord]
            cell.value = _write_value(val.get("value"))
            if cell.comment is None:
                text = (f"Eidos Copilot: {val.get('value')} {val.get('unit') or ''} [{row['status']}"
                        f"{', corrected' if row['corrected'] else ''}]\n"
                        f"Basis: {row['basis'] or '-'}\nSources: {row['sources_short'] or '-'}\n"
                        f"Answer {row['answer_id'][:8]}")
                cm = Comment(text, str(policy.get("comment_author") or "Eidos Copilot"))
                cm.width, cm.height = int(policy.get("comment_width") or 320), int(policy.get("comment_height") or 120)
                cell.comment = cm
            if not approved_only:
                color = fills.get(row["status"])
                if color:
                    cell.fill = PatternFill(fill_type="solid", start_color=color, end_color=color)
            targets.add((row["sheet"], coord))
            row["written"], row["note"] = True, ("corrected by engineer" if row["corrected"] else "")
            written.append({"answer_id": row["answer_id"], "sheet": row["sheet"], "cell": coord,
                            "value": val.get("value"), "unit": val.get("unit"), "status": row["status"]})
        ev_name = _sheet_name(wb, str(policy.get("evidence_sheet_name") or "Copilot Evidence"))
        evidence_file = None
        trace = _traceability(wid, traceability, list(wb.sheetnames))
        trace_name = None
        from eidos.copilot import spec_check as _spec

        spec = _spec.export_sheet(wid, spec_check)
        spec_name = None
        extra = [x for x in (trace, spec) if x]
        if approved_only:
            # the original package is patched cell by cell (every other part byte-identical, Excel recalculates
            # dependent formulas on open); the evidence goes to a companion workbook next to it
            from openpyxl import Workbook as _NewWorkbook

            from eidos.copilot.xlsx_patch import patch_cells, unchanged_entries

            tmp_out = Path(td) / out_name
            info = patch_cells(src, tmp_out, patch_writes, add_sheets=extra or None)
            added = list(info.get("added_sheets") or [])
            trace_name = added.pop(0) if trace and added else None
            spec_name = added.pop(0) if spec and added else None
            mismatches = integrity_check(src, tmp_out, targets, [n for n in (trace_name, spec_name) if n])
            mismatches += [{"part": n, "reason": "package part changed"}
                           for n in unchanged_entries(src, tmp_out, set(info["patched_parts"]))]
            if mismatches:
                raise ExportIntegrityError(mismatches)
            ev_wb = _NewWorkbook()
            ws = ev_wb.active
            ws.title = ev_name
            ws.append(EVIDENCE_COLUMNS)
            for c in ws[1]:
                c.font = Font(bold=True)
            for row in rows:
                v = row["value"] or {}
                ws.append([row["sheet"], row["cell"], row["row"], row["item"], row["description"], v.get("value"),
                           v.get("unit") or row["unit"], row["status"], row["basis"], row["confidence"],
                           row["sources"], row["methods"], row["approval"], "yes" if row["written"] else "no",
                           row["note"], row["answer_id"]])
            ws.freeze_panes = "A2"
            evidence_file = out_dir / f"{stem}{suffix}_evidence.xlsx"
            ev_wb.save(evidence_file)
            shutil.move(str(tmp_out), out_path)
            notes.append("original package patched in place: images, drawings, external links and styles kept; "
                         "dependent formulas recalculate when the file is opened in Excel")
            ws = None
        if ws_needed := not approved_only:
            ws = wb.create_sheet(ev_name)
        if ws_needed:  # draft (status-coloured review copy): openpyxl path; images of the original are not kept
            ws.append(EVIDENCE_COLUMNS)
            for c in ws[1]:
                c.font = Font(bold=True)
            for row in rows:
                v = row["value"] or {}
                ws.append([row["sheet"], row["cell"], row["row"], row["item"], row["description"], v.get("value"),
                           v.get("unit") or row["unit"], row["status"], row["basis"], row["confidence"],
                           row["sources"], row["methods"], row["approval"], "yes" if row["written"] else "no",
                           row["note"], row["answer_id"]])
            for col, width in zip("ABCDEFGHIJKLMNOP", (18, 8, 6, 8, 50, 12, 8, 13, 17, 10, 60, 22, 36, 8, 28, 38),
                                  strict=False):
                ws.column_dimensions[col].width = width
            ws.freeze_panes = "A2"
            if trace:
                trace_name = _sheet_name(wb, trace[0])
                tws = wb.create_sheet(trace_name)
                for r in trace[1]:
                    tws.append(r)
                for c in tws[1]:
                    c.font = Font(bold=True)
                tws.freeze_panes = "A2"
            if spec:
                spec_name = _sheet_name(wb, spec[0])
                sws = wb.create_sheet(spec_name)
                for r in spec[1]:
                    sws.append(r)
                for c in sws[1]:
                    c.font = Font(bold=True)
                sws.freeze_panes = "A2"
            tmp_out = Path(td) / out_name
            wb.save(tmp_out)
            mismatches = integrity_check(src, tmp_out, targets,
                                         [ev_name, *[n for n in (trace_name, spec_name) if n]])
            if mismatches:
                raise ExportIntegrityError(mismatches)
            shutil.move(str(tmp_out), out_path)

    with session_scope() as s:
        from eidos.audit import record

        wbrow = s.get(Workbook, wid)
        if approved_only and wbrow is not None:
            wbrow.status = "exported"
        record(s, "copilot.export", "copilot_workbook", wid,
               f"Exported {'approved' if approved_only else 'draft'} workbook “{filename}” ({len(written)} cell(s))",
               {"file": out_name, "written": len(written), "skipped": len(skipped), "approved_only": approved_only},
               request=request, actor=actor)
    return {"path": str(out_path), "filename": out_name, "written": written, "skipped": skipped,
            "evidence_rows": len(rows), "evidence_sheet": ev_name, "mismatches": [], "notes": notes,
            "evidence_file": str(evidence_file) if evidence_file else None,
            "approved_only": approved_only, "traceability_sheet": trace_name, "spec_check_sheet": spec_name}


def _export_dir(wid: uuid.UUID) -> Path:
    from eidos.storage import get_storage

    prefix = str(load_policy("copilot_writeback").get("export_prefix") or "copilot")
    st = get_storage()
    return st.local_path(f"{prefix}/{wid}/exports/x").parent


def export(workbook_id, *, approved_only: bool = True, out_dir: Path | None = None,
           traceability: bool | None = None) -> Path:
    """Filled copy of the original (only approved values unless approved_only=False). Raises ExportIntegrityError
    when anything outside the written target cells differs from the original."""
    return Path(export_detail(workbook_id, approved_only=approved_only, out_dir=out_dir,
                              traceability=traceability)["path"])
