"""Turn a workbook schema proposal into a row-level BOQ agent schema (`eidos copilot-approve WB --workflow boq_agent`).

    apply_workflow(proposal, acfg=None, sheets=None) -> (proposal', changes)

For each selected sheet: workflow = "boq_agent"; every non-identity column whose header matches a configured BOQ
field (copilot_boq_agent.fields, first match wins: "UNIT RATE IN WORDS" is unit_rate_words, not unit_rate) gets that
field's role / attribute / field and becomes a target; the hierarchy flags of the agent settings are written into
sheet.hierarchy (profiler.Layout reads them). Serial / description / unit columns are never changed.
"""

from __future__ import annotations

import re

from eidos.copilot.contracts import WorkbookSchemaProposal

KEEP_ROLES = {"serial", "description", "unit"}


def _header_text(c) -> str:
    return " ".join(x for x in [c.header or "", *(c.header_cells or [])] if x)


def match_field(header: str, fields: list[dict]) -> dict | None:
    h = " ".join(str(header or "").split())
    if not h:
        return None
    for f in fields:
        for pat in f.get("header") or []:
            if re.search(pat, h, re.IGNORECASE):
                return f
    return None


def apply_workflow(proposal: WorkbookSchemaProposal, acfg: dict | None = None,
                   sheets: list[str] | None = None) -> tuple[WorkbookSchemaProposal, list[dict]]:
    from eidos.copilot.boq_agent import config

    acfg = acfg or config.agent_settings()[0]
    fields = list(acfg.get("fields") or [])
    changes: list[dict] = []
    out_sheets = []
    for sh in proposal.sheets:
        if sheets and sh.sheet_name not in sheets:
            out_sheets.append(sh)
            continue
        if sh.table_type in ("ignore", "notes"):
            out_sheets.append(sh)
            continue
        cols = []
        used: set[str] = set()
        for c in sh.columns:
            if c.role in KEEP_ROLES:
                cols.append(c)
                continue
            f = match_field(_header_text(c), [x for x in fields if x["field"] not in used])
            if f is None:
                cols.append(c)
                continue
            used.add(f["field"])
            upd = {"role": f["role"], "field": f["field"], "target": True,
                   "attribute": f.get("attribute") if f["role"] == "attribute" else c.attribute,
                   "reason": f"boq_agent field {f['field']} (header {_header_text(c)[:60]!r})"}
            if f["role"] == "quantity":
                upd.update(dimension_kind=None)
            changes.append({"sheet": sh.sheet_name, "column": c.column, "from": c.role, "to": f["role"],
                            "field": f["field"]})
            cols.append(c.model_copy(update=upd))
        hier = {**(sh.hierarchy or {}), **(acfg.get("hierarchy") or {})}
        out_sheets.append(sh.model_copy(update={"columns": cols, "workflow": "boq_agent", "hierarchy": hier}))
    return proposal.model_copy(update={"sheets": out_sheets}), changes


__all__ = ["apply_workflow", "match_field"]
