"""Evidence report per workbook (package R): JSON + Markdown + HTML.

`evidence_report(workbook_id)` writes `<prefix>/<workbook_id>/reports/evidence_report.{json,md,html}` in storage and
returns the JSON path. Content: status mix overall and per sheet (requirements without an answer count under their
own status, e.g. skipped_existing / pending), and one entry per answered cell with its value, status, basis,
confidence and evidence links into the page viewer (`/api/pages/{page_id}/image`, `/api/pages/{page_id}/crop?...`).
"""

from __future__ import annotations

import html
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from eidos.copilot.answers import current_answers, effective_value, evidence_out, status_counts
from eidos.copilot.calc import load_policy
from eidos.db.models import AnswerEvidence, CopilotRun, Workbook
from eidos.db.session import session_scope


class ReportError(Exception):
    status = 404


def report_data(workbook_id) -> dict:
    wid = uuid.UUID(str(workbook_id))
    with session_scope() as s:
        wb = s.get(Workbook, wid)
        if wb is None:
            raise ReportError("workbook not found")
        cells = []
        for a, r in current_answers(s, wid):
            evs = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id)
                                 .order_by(AnswerEvidence.created_at, AnswerEvidence.id)))
            checks = (a.validation or {}).get("evidence_checks") or []
            ev_out = []
            for i, e in enumerate(evs):
                d = evidence_out(e, checks[i] if i < len(checks) else None)
                ev_out.append({k: d[k] for k in ("doc_number", "revision", "page_number", "page_id", "region_id",
                                                 "role", "retrieval_method", "score", "image_url", "crop_url")}
                              | {"source_text": (d.get("source_text") or "")[:300]})
            cells.append({"answer_id": str(a.id), "requirement_id": str(r.id), "sheet": r.sheet_name,
                          "cell": (r.target or {}).get("cell"), "row": r.source_row, "item_code": r.item_code,
                          "description": r.description_raw, "unit": r.unit_normalized or r.unit_raw,
                          "dimension": r.dimension, "status": a.status, "value": a.value,
                          "effective_value": effective_value(a), "corrected": bool(a.corrected_value),
                          "basis": a.basis, "confidence": a.confidence, "reasoning": a.reasoning,
                          "issues": [i.get("message") for i in (a.validation or {}).get("issues") or []],
                          "reviewed_by": a.reviewed_by, "evidence": ev_out})
        run = s.scalar(select(CopilotRun).where(CopilotRun.workbook_id == wid)
                       .order_by(CopilotRun.created_at.desc()).limit(1))
        latest = {"id": str(run.id), "state": run.state, "progress": run.progress} if run else None
        wb_out = {"id": str(wb.id), "filename": wb.filename, "status": wb.status, "sha256": wb.sha256,
                  "evidence_version_ids": wb.evidence_version_ids}
    counts = status_counts(wid)
    with_value = sum(1 for c in cells if (c["effective_value"] or {}).get("value") is not None)
    with_evidence = sum(1 for c in cells if (c["effective_value"] or {}).get("value") is not None and c["evidence"])
    return {"workbook": wb_out, "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "summary": {**counts, "with_value": with_value, "with_value_and_evidence": with_evidence},
            "latest_run": latest, "cells": cells}


def _md(data: dict) -> str:
    wb, sm = data["workbook"], data["summary"]
    statuses = sorted({k for v in sm["by_sheet"].values() for k in v})
    lines = [f"# Evidence report: {wb['filename']}", "",
             f"Generated {data['generated_at']}. Workbook status: {wb['status']}.", "",
             (f"- Requirements: {sm['total']}; answered: {sm['answered']}; with a value: {sm['with_value']} "
             f"(with evidence: {sm['with_value_and_evidence']})"),
             "- Status mix: " + ", ".join(f"{k} {v}" for k, v in sorted(sm["by_status"].items())), "",
             "## Status per sheet", "", "| Sheet | " + " | ".join(statuses) + " |",
             "|---|" + "---|" * len(statuses)]
    for sheet, c in sorted(sm["by_sheet"].items()):
        lines.append(f"| {sheet} | " + " | ".join(str(c.get(k, 0)) for k in statuses) + " |")
    lines += ["", "## Cells", "", "| Sheet | Cell | Description | Value | Status | Basis | Conf. | Evidence |",
              "|---|---|---|---|---|---|---|---|"]
    for c in data["cells"]:
        v = c["effective_value"] or {}
        val = "—" if v.get("value") is None else f"{v.get('value')} {v.get('unit') or ''}".strip()
        links = ", ".join(
            f"[{e.get('doc_number') or 'p'}{' p.' + str(e['page_number']) if e.get('page_number') is not None else ''}]"
            f"({e.get('crop_url') or e.get('image_url')})" for e in c["evidence"]
            if e.get("crop_url") or e.get("image_url")) or "—"
        desc = (c["description"] or "").replace("|", "/").replace("\n", " ")[:80]
        lines.append(f"| {c['sheet']} | {c['cell']} | {desc} | {val} | {c['status']} | {c['basis'] or '—'} | "
                     f"{'' if c['confidence'] is None else c['confidence']} | {links} |")
    return "\n".join(lines) + "\n"


def _html(data: dict) -> str:
    wb, sm = data["workbook"], data["summary"]
    e = html.escape
    statuses = sorted({k for v in sm["by_sheet"].values() for k in v})
    rows = "".join(f"<tr><td>{e(sheet)}</td>" + "".join(f"<td>{c.get(k, 0)}</td>" for k in statuses) + "</tr>"
                   for sheet, c in sorted(sm["by_sheet"].items()))
    cells = []
    for c in data["cells"]:
        v = c["effective_value"] or {}
        val = "—" if v.get("value") is None else f"{v.get('value')} {v.get('unit') or ''}"
        links = " ".join(
            f'<a href="{e(x.get("crop_url") or x.get("image_url"))}">{e(x.get("doc_number") or "page")}'
            f'{" p." + str(x["page_number"]) if x.get("page_number") is not None else ""}</a>'
            for x in c["evidence"] if x.get("crop_url") or x.get("image_url")) or "—"
        cells.append(f"<tr><td>{e(c['sheet'])}</td><td>{e(str(c['cell']))}</td><td>{e(c['description'] or '')}</td>"
                     f"<td>{e(str(val))}</td><td class='st-{e(c['status'])}'>{e(c['status'])}</td>"
                     f"<td>{e(c['basis'] or '—')}</td><td>{'' if c['confidence'] is None else c['confidence']}</td>"
                     f"<td>{links}</td></tr>")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>Evidence report</title><style>"
            "body{font-family:system-ui,sans-serif;margin:24px;color:#222}table{border-collapse:collapse;margin:12px 0}"
            "td,th{border:1px solid #ccc;padding:4px 8px;font-size:13px;vertical-align:top}th{background:#f3f3f3}"
            ".st-approved,.st-supported{color:#176c2c}.st-conflict{color:#a4262c}.st-needs_review{color:#8a5a00}"
            "</style></head><body>"
            f"<h1>Evidence report: {e(wb['filename'])}</h1><p>Generated {e(data['generated_at'])}. "
            f"Requirements {sm['total']}, answered {sm['answered']}, with a value {sm['with_value']} "
            f"(with evidence {sm['with_value_and_evidence']}).</p>"
            "<h2>Status per sheet</h2><table><tr><th>Sheet</th>" + "".join(f"<th>{e(k)}</th>" for k in statuses)
            + f"</tr>{rows}</table><h2>Cells</h2><table><tr><th>Sheet</th><th>Cell</th><th>Description</th>"
            "<th>Value</th><th>Status</th><th>Basis</th><th>Conf.</th><th>Evidence</th></tr>"
            + "".join(cells) + "</table></body></html>")


def report_dir(workbook_id) -> Path:
    from eidos.storage import get_storage

    prefix = str(load_policy("copilot_writeback").get("export_prefix") or "copilot")
    return get_storage().local_path(f"{prefix}/{workbook_id}/reports/x").parent


def evidence_report(workbook_id, *, out_dir: Path | None = None) -> Path:
    """Write evidence_report.json / .md / .html; returns the JSON path."""
    data = report_data(workbook_id)
    d = Path(out_dir) if out_dir else report_dir(data["workbook"]["id"])
    d.mkdir(parents=True, exist_ok=True)
    p = d / "evidence_report.json"
    p.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str))
    (d / "evidence_report.md").write_text(_md(data))
    (d / "evidence_report.html").write_text(_html(data))
    return p
