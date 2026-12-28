"""Normalization: approved schema + original workbook -> one EngineeringRequirement per item row x target column.

    reqs = normalize(workbook_id)          # idempotent upsert; returns the current requirements
    total, page = list_requirements(workbook_id, sheet="General Civil", status="pending", limit=50)

- Rows are classified again with the APPROVED layout (the engineer may have changed the unit column, the
  description columns or the item rule), using the same deterministic classifier as the profiler.
- One requirement per item row x target column: location / area / revision / tank dimension, or the single
  quantity column. id = stable_id("requirement", workbook_id, sheet, target_cell), so re-running reproduces it.
- parent_context = headings and parent items (outermost first); attributes = the attribute columns (raw text) plus
  `_typed` (the same columns as typed values {value, unit, kind, raw} by ruleset copilot_attribute_types, the inputs
  of computed rows), `_roles` (identity / specification / consistency / context of each attribute, from the column
  semantics), `_applicability` (what to do with the cell: extract / calculate / validate_existing / keep /
  not_applicable / review, with reason and source - eidos.copilot.applicability), the approved sheet notes (`notes`: context for the planner / adjudicator / calculator, never a
  constraint or an identifier source), document identifiers found in the description and consistency flags;
  remarks = remarks columns.
- unit_raw -> unit_normalized through the unit registry; a sheet without a unit column uses the unit named in the
  target header (hierarchy.unit_from_header).
- A target cell that already holds a value, formula or error is never overwritten: status="skipped_existing" and
  `existing` describes it. A blank target is pending (a blank is never 0).
- Requirements no longer produced by the approved schema are kept with status "not_applicable" (answers stay).
- Re-normalisation keeps an engineer's applicability decision, and an agent's while the cell's basis is unchanged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from eidos.copilot import units
from eidos.copilot.contracts import (
    EngineeringRequirementModel,
    ExistingValue,
    SheetSchema,
    WorkbookSchemaProposal,
    target_roles,
)
from eidos.copilot.workbook.parser import SheetSnapshot
from eidos.copilot.workbook.profiler import (
    Layout,
    RowInfo,
    classify_rows,
    col_index,
    col_letter,
    existing_value,
    furniture_texts,
    own_cell,
    profiling_rules,
)
from eidos.ids import stable_id

log = logging.getLogger("eidos.copilot.requirements")
TARGET_ROLES = ("dimension", "quantity", "revision_quantity")
RESETTABLE = ("pending", "skipped_existing", "not_applicable")


def _clean(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()


def normalize_description(text: str) -> str:
    t = _clean(text)
    t = re.sub(r"\s*[-–:]+\s*$", "", t)
    return t


def layout_from_schema(sheet: SheetSchema, sh: SheetSnapshot) -> Layout:
    cols = sheet.columns
    unit_col = sheet.unit_source or next((c.column for c in cols if c.role == "unit"), None)
    header_rows = list(sheet.header_rows)
    return Layout(
        header_rows=header_rows, data_start=sheet.data_start_row,
        data_end=min(sheet.data_end_row or sh.max_row, sh.max_row) if sh.max_row else (sheet.data_end_row or 0),
        repeated_header_rows=set(sheet.repeated_header_rows),
        serial_col=next((col_index(c.column) for c in cols if c.role == "serial"), None),
        desc_cols=[col_index(c.column) for c in cols if c.role == "description"],
        unit_col=col_index(unit_col) if unit_col else None,
        value_cols=[col_index(c.column) for c in cols if c.role in TARGET_ROLES],
        target_cols=[col_index(c.column) for c in cols if c.target and c.role in target_roles(sheet)],
        derived_cols=[col_index(c.column) for c in cols if c.role in ("total", "amount")],
        include_unitless_items=(sheet.hierarchy or {}).get("include_unitless_items"),
        section_label_scope=(sheet.hierarchy or {}).get("section_label_scope"),
        unitless_context_headings=(sheet.hierarchy or {}).get("unitless_context_headings"),
        furniture_texts=furniture_texts(sh, header_rows))


def _identifiers(text: str, rules: dict) -> list[str]:
    out: list[str] = []
    for p in (rules.get("identifiers") or {}).get("patterns") or []:
        for m in re.finditer(p, text or ""):
            v = _clean(m.group(0))
            if v not in out:
                out.append(v)
    return out


def _num(text) -> float | None:
    m = re.match(r"^\s*(\d+)(?:\s+(\d+)/(\d+)|/(\d+)|\.(\d+))?", str(text or ""))
    if not m:
        return None
    whole = float(m.group(1))
    if m.group(2):
        return whole + float(m.group(2)) / float(m.group(3))
    if m.group(4):
        return whole / float(m.group(4))
    if m.group(5):
        return float(f"{m.group(1)}.{m.group(5)}")
    return whole


def consistency_flags(attrs: dict, rules: dict) -> list[str]:
    """Inch / mm size pairs that disagree (NPS -> DN table of the ruleset), e.g. 20" next to 450 mm."""
    cfg = rules.get("consistency") or {}
    table = {float(k): float(v) for k, v in (cfg.get("nps_to_dn") or {}).items()}
    flags = []
    for pair in cfg.get("size_pairs") or []:
        i_raw, m_raw = attrs.get(pair.get("inch")), attrs.get(pair.get("mm"))
        if i_raw in (None, "") or m_raw in (None, ""):
            continue
        if re.search(r"\bx\b|LG", f"{i_raw} {m_raw}", re.IGNORECASE):  # bolt sizes "5/8\" x 90 LG": not a size pair
            continue
        inch, mm = _num(i_raw), _num(m_raw)
        if inch is None or mm is None:
            continue
        dn = table.get(inch)
        if dn is not None and abs(dn - mm) > 0.5:
            flags.append(f"size_mismatch: {_clean(i_raw)} in vs {_clean(m_raw)} mm (NPS {inch:g} = DN {dn:g})")
    return flags


def _row_text(sh: SheetSnapshot, rows: list[int], col: int) -> str:
    parts = []
    for r in rows:
        c = own_cell(sh, r, col)
        if c is not None and _clean(c.text) and _clean(c.text) not in parts:
            parts.append(_clean(c.text))
    return " ".join(parts)


def _field(c) -> str:
    if getattr(c, "field", None):
        return c.field
    if c.role == "revision_quantity":
        return "revision_quantity"
    if c.role == "dimension":
        return f"{c.dimension_kind or 'dimension'}_quantity"
    return "quantity"


def _sheet_semantics(sheet: SheetSchema, sh: SheetSnapshot, sem_cfg: dict | None) -> SheetSchema:
    """The sheet with every column's semantics (approved / engineer semantics kept, the rest computed)."""
    try:
        from eidos.copilot.semantics import enrich_sheet

        return enrich_sheet(sheet, sh, sem_cfg)
    except Exception as e:  # noqa: BLE001 - without semantics: legacy roles (all strict) and unit-only applicability
        log.warning("column semantics for sheet %s unavailable: %s", sheet.sheet_name, e)
        return sheet


def build_requirements(workbook_id: str, proposal: WorkbookSchemaProposal, snap, *, rules: dict | None = None,
                       app_cfg: dict | None = None, sem_cfg: dict | None = None) -> list[EngineeringRequirementModel]:
    """Pure apart from reading the rulesets: the requirements an approved schema produces from a parsed workbook,
    each with its deterministic applicability (attributes["_applicability"])."""
    from eidos.copilot import applicability, semantics

    rules = rules or profiling_rules()
    if app_cfg is None:
        app_cfg = applicability.settings()
    if sem_cfg is None:
        sem_cfg = semantics.settings()
    out: list[EngineeringRequirementModel] = []
    names = set(snap.sheet_names)
    for sheet in proposal.sheets:
        if sheet.table_type in ("notes", "ignore") or sheet.sheet_name not in names:
            continue
        targets = [c for c in sheet.columns if c.target and c.role in target_roles(sheet)]
        if not targets:
            continue
        sh = snap.sheet(sheet.sheet_name)
        sheet = _sheet_semantics(sheet, sh, sem_cfg)
        col_sem = {c.column: c.semantics for c in sheet.columns}
        lay = layout_from_schema(sheet, sh)
        infos: list[RowInfo] = classify_rows(sh, lay, rules)
        attr_cols = [c for c in sheet.columns if c.role == "attribute" and c.attribute]
        remark_cols = [c for c in sheet.columns if c.role == "remarks"]
        serial_letter = col_letter(lay.serial_col) if lay.serial_col else None
        default_unit = (sheet.hierarchy or {}).get("unit_from_header")
        discipline = sheet.discipline or proposal.discipline
        boq_agent = sheet.workflow == "boq_agent"
        roles: dict[str, str] = {}
        if attr_cols:  # identity / specification / consistency of each attribute (approved semantics or computed)
            try:
                roles = semantics.attribute_roles_for(sheet, sh, sem_cfg)
            except Exception as e:  # noqa: BLE001 - without roles every attribute stays strict, as before
                log.warning("attribute roles for sheet %s unavailable: %s", sheet.sheet_name, e)
        for ri in infos:
            if not ri.is_item:
                continue
            rows = ri.span_rows or [ri.row]
            attrs: dict = {}
            for c in attr_cols:
                v = _row_text(sh, rows, col_index(c.column))
                if v:
                    attrs[c.attribute] = v
            if roles and attrs:
                attrs["_roles"] = {k: roles[k] for k in attrs if k in roles}
            typed = units.typed_attributes(attrs)  # {name: {value, unit?, kind, raw}} for computed rows
            if typed:
                attrs["_typed"] = typed
            if sheet.notes:  # the engineer-approved sheet notes ("weight per ONE tank"): context, never a constraint
                attrs["notes"] = [str(n) for n in sheet.notes if str(n).strip()]
            ids = _identifiers(ri.description, rules)
            if ids:
                attrs["identifiers"] = ids
            flags = consistency_flags(attrs, rules)
            if flags:
                attrs["flags"] = flags
            if "unit_unrecognized" in ri.flags or "no_unit" in ri.flags:
                attrs.setdefault("flags", []).extend(f for f in ri.flags if f in ("unit_unrecognized", "no_unit"))
            remarks = " | ".join(t for t in (_row_text(sh, rows, col_index(c.column)) for c in remark_cols) if t)
            unit_raw = ri.unit_raw or default_unit
            unit_norm = units.normalize_unit(unit_raw)[0] if unit_raw else None
            row_models: list[EngineeringRequirementModel] = []
            for c in targets:
                ci = col_index(c.column)
                t_unit_raw, t_unit_norm, t_attrs = unit_raw, unit_norm, attrs
                if not t_unit_raw and c.header:  # no unit column: "WEIGHT(kg)" -> kg, from the target's own header
                    hu_code, _hu_dim = units.unit_in_text(c.header)
                    if hu_code:
                        t_unit_raw, t_unit_norm = hu_code, hu_code
                        fl = [f for f in (attrs.get("flags") or []) if f != "no_unit"]
                        t_attrs = {**attrs, "flags": fl} if fl else {k: v for k, v in attrs.items() if k != "flags"}
                anchor = sh.anchor(ri.row, ci)
                if anchor[1] != ci:  # covered by a merge of another column: no cell of its own
                    continue
                target_cell = f"{c.column}{anchor[0]}"
                ev = existing_value(sh, ri.row, ci)
                src = {"description": ri.description_cells[0] if ri.description_cells else None,
                       "unit": ri.unit_cell, "serial": f"{serial_letter}{ri.row}" if serial_letter and ri.serial
                       else None, "dimension_header": c.header_cells[-1] if c.header_cells else None,
                       "target": target_cell}
                if remarks and remark_cols:
                    src["remarks"] = f"{remark_cols[0].column}{ri.row}"
                basis = applicability.basis_of(normalize_description(ri.description), ri.parent_context,
                                               t_unit_norm or t_unit_raw, c.dimension_label or c.header)
                if boq_agent and c.field and c.field != "qty":
                    # row-level BOQ agent fields (scope / commercial / remarks): the agent decides per row whether
                    # the field applies (with a reason); an existing value is kept, never overwritten
                    app = (applicability._app("keep", "the cell already holds a value", f"existing_{ev['kind']}",
                                              basis=basis) if ev else
                           applicability._app("extract", f"BOQ agent field {c.field}", "boq_agent_field",
                                              basis=basis))
                else:
                    app = applicability.decide(
                        existing_kind=(ev or {}).get("kind"), remarks=remarks, unit=t_unit_raw or t_unit_norm,
                        column=col_sem.get(c.column), cfg=app_cfg, sem_cfg=sem_cfg, basis=basis)
                t_attrs = {**t_attrs, "_applicability": app}
                if boq_agent:  # row facts the row-level agent needs (kept out of other workflows' cache keys)
                    t_attrs["_row"] = {"flags": list(ri.flags), "parent_rows": list(ri.parent_rows),
                                       "level": ri.level, "field": c.field or "qty"}
                row_models.append(EngineeringRequirementModel(
                    id=str(stable_id("requirement", workbook_id, sheet.sheet_name, target_cell)),
                    workbook_id=workbook_id, sheet_name=sheet.sheet_name, source_row=ri.row,
                    source_cells={k: v for k, v in src.items() if v}, discipline=discipline, item_code=ri.serial,
                    description_raw=ri.description, description_normalized=normalize_description(ri.description),
                    unit_raw=t_unit_raw, unit_normalized=t_unit_norm,
                    dimension={"kind": c.dimension_kind or ("none" if c.role == "quantity" else c.role),
                               "label": c.dimension_label, "column": c.column},
                    parent_context=list(ri.parent_context), attributes=t_attrs, remarks=remarks or None,
                    existing=ExistingValue(**ev) if ev else None,
                    target={"field": _field(c), "cell": target_cell, "writable": ev is None,
                            "header": c.header},
                    status="skipped_existing" if ev else "pending"))
            applicability.mark_ambiguous(row_models, app_cfg)
            out += row_models
    return out


def _content_hash(m: EngineeringRequirementModel) -> str:
    d = m.model_dump(mode="json", exclude={"status", "id"})
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


def to_model(row) -> EngineeringRequirementModel:
    return EngineeringRequirementModel(
        id=str(row.id), workbook_id=str(row.workbook_id), sheet_name=row.sheet_name, source_row=row.source_row,
        source_cells=row.source_cells or {}, discipline=row.discipline, item_code=row.item_code,
        description_raw=row.description_raw, description_normalized=row.description_normalized,
        unit_raw=row.unit_raw, unit_normalized=row.unit_normalized, dimension=row.dimension or {},
        parent_context=row.parent_context or [], attributes=row.attributes or {}, remarks=row.remarks,
        existing=ExistingValue(**row.existing) if row.existing else None, target=row.target or {},
        status=row.status)


def normalize(workbook_id, *, s=None, actor: str = "system", request=None) -> list[EngineeringRequirementModel]:
    """Normalize the approved schema into copilot_requirements (idempotent upsert). Raises LookupError when the
    workbook or its approved schema is missing."""
    import uuid

    from sqlalchemy import select

    from eidos.audit import record
    from eidos.copilot.workbook.parser import load_snapshot
    from eidos.copilot.workbook.schema_agent import approved_schema
    from eidos.db.models import EngineeringRequirement, Workbook
    from eidos.db.session import session_scope

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        prof_row, proposal = approved_schema(wb.id, s=sess)
        if proposal is None:
            raise LookupError(f"workbook {wb.id} has no approved schema")
        from eidos.copilot.applicability import merge_previous

        models = build_requirements(str(wb.id), proposal, load_snapshot(wb))
        existing = {str(r.id): r for r in sess.scalars(select(EngineeringRequirement).where(
            EngineeringRequirement.workbook_id == wb.id))}
        created = updated = 0
        for m in models:
            h = _content_hash(m)
            fields = {"workbook_profile_id": prof_row.id, "sheet_name": m.sheet_name, "source_row": m.source_row,
                          "source_cells": m.source_cells, "discipline": m.discipline, "item_code": m.item_code,
                          "description_raw": m.description_raw, "description_normalized": m.description_normalized,
                          "unit_raw": m.unit_raw, "unit_normalized": m.unit_normalized, "dimension": m.dimension,
                          "parent_context": m.parent_context, "attributes": m.attributes, "remarks": m.remarks,
                          "existing": m.existing.model_dump(mode="json") if m.existing else None, "target": m.target,
                          "content_hash": h}
            row = existing.pop(m.id, None)
            if row is not None:  # an engineer's / agent's applicability decision survives re-normalisation
                kept = merge_previous(m.attributes.get("_applicability"), (row.attributes or {}).get("_applicability"))
                if kept is not m.attributes.get("_applicability"):
                    m.attributes = {**m.attributes, "_applicability": kept}
                    fields["attributes"] = m.attributes
            if row is None:
                sess.add(EngineeringRequirement(id=uuid.UUID(m.id), workbook_id=wb.id, status=m.status, **fields))
                created += 1
                continue
            changed = row.content_hash != h
            for k, v in fields.items():
                setattr(row, k, v)
            if m.status == "skipped_existing":
                row.status = "skipped_existing"
            elif row.status in RESETTABLE:
                row.status = m.status
            else:
                m.status = row.status  # progressed (answered, ...) keeps its status
            updated += int(changed)
        stale = 0
        for row in existing.values():
            if row.status != "not_applicable":
                row.status = "not_applicable"
                stale += 1
        wb.status = "normalized" if wb.status in ("approved", "normalized") else wb.status
        sess.flush()
        by_status: dict[str, int] = {}
        for m in models:
            by_status[m.status] = by_status.get(m.status, 0) + 1
        record(sess, "copilot.requirements.normalize", "copilot_workbook", wb.id,
               f"Normalized “{wb.filename}”: {len(models)} requirements",
               {"created": created, "updated": updated, "not_applicable": stale, "by_status": by_status,
                "profile_id": str(prof_row.id)}, request=request, actor=actor)
        return models

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def list_requirements(workbook_id, *, sheet: str | None = None, status: str | None = None, offset: int = 0,
                      limit: int = 100, s=None) -> tuple[int, list[EngineeringRequirementModel]]:
    from sqlalchemy import func, select

    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    def _do(sess):
        q = select(EngineeringRequirement).where(EngineeringRequirement.workbook_id == workbook_id)
        if sheet:
            q = q.where(EngineeringRequirement.sheet_name == sheet)
        if status:
            q = q.where(EngineeringRequirement.status.in_([x.strip() for x in status.split(",") if x.strip()]))
        total = sess.scalar(select(func.count()).select_from(q.subquery())) or 0
        rows = sess.scalars(q.order_by(EngineeringRequirement.sheet_name, EngineeringRequirement.source_row,
                                       EngineeringRequirement.id).offset(max(0, offset))
                            .limit(max(1, min(limit, 1000)))).all()
        return total, [to_model(r) for r in rows]

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def requirement_counts(workbook_id, *, s=None) -> dict:
    """{"total", "by_status": {...}, "by_sheet": {...}}."""
    from sqlalchemy import func, select

    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    def _do(sess):
        rows = sess.execute(select(EngineeringRequirement.sheet_name, EngineeringRequirement.status, func.count())
                            .where(EngineeringRequirement.workbook_id == workbook_id)
                            .group_by(EngineeringRequirement.sheet_name, EngineeringRequirement.status)).all()
        by_status: dict[str, int] = {}
        by_sheet: dict[str, int] = {}
        for sheet, st, n in rows:
            by_status[st] = by_status.get(st, 0) + n
            by_sheet[sheet] = by_sheet.get(sheet, 0) + n
        return {"total": sum(by_status.values()), "by_status": by_status, "by_sheet": by_sheet}

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


__all__ = ["build_requirements", "consistency_flags", "layout_from_schema", "list_requirements", "normalize",
           "normalize_description", "requirement_counts", "to_model"]
