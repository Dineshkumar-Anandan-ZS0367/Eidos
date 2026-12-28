"""Section and description resolver: the per-cell requirements of one workbook row -> one BOQ item (BoqRow).

Normalization (eidos.copilot.requirements) creates one requirement per item row x target column; with the
`boq_agent` workflow the targets are the BOQ fields (qty, scope_of_supply, unit_rate, unit_rate_words,
total_amount, contingency, remarks) and every requirement carries `attributes._row` (row flags, parent rows, level,
field). This module groups them back into rows and resolves the row's hierarchy:

    parent_section      the outermost heading (a section label such as "LCS", "Earthing")
    parent_description  the nearest parent description that is not the item's own label
    item_label          a short parent that labels the item below it ("LED-3:" above the fixture description)
    row_kind            item | parent_item (an item that is also the parent of numbered rows, e.g. "10 Trefoil
                        clamps" above 10.1)

Parent text is context only: it never becomes the item's specification, quantity or price (the answer agent and
the validators check that evidence names the row's own item).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from eidos.copilot.contracts import EngineeringRequirementModel
from eidos.ids import stable_id


def _clean(t: Any) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()


@dataclass
class BoqRow:
    workbook_id: str
    sheet_name: str
    row: int
    boq_item_id: str
    serial: str | None
    description: str
    unit_raw: str | None
    unit_normalized: str | None
    discipline: str | None
    parent_context: list[str]
    parent_section: str | None
    parent_description: str | None
    item_label: str | None
    row_kind: str
    flags: list[str]
    fields: dict[str, dict] = field(default_factory=dict)  # field -> requirement (model_dump)

    def requirement(self, field_name: str) -> EngineeringRequirementModel | None:
        d = self.fields.get(field_name)
        return EngineeringRequirementModel(**d) if d else None

    @property
    def target_fields(self) -> list[str]:
        return list(self.fields)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> BoqRow:
        return cls(**d)


def field_of(req: EngineeringRequirementModel) -> str:
    """The BOQ field a requirement answers (attributes._row.field, else target.field; quantity -> qty)."""
    f = ((req.attributes or {}).get("_row") or {}).get("field") or (req.target or {}).get("field") or "qty"
    return "qty" if f in ("quantity", None) else str(f)


def boq_item_id(workbook_id: str, sheet: str, row: int) -> str:
    return str(stable_id("boq_item", str(workbook_id), sheet, int(row)))


def resolve(reqs: list[EngineeringRequirementModel], *, label_max_chars: int = 30) -> BoqRow:
    """One row's requirements (same workbook, sheet, source_row) -> BoqRow."""
    if not reqs:
        raise ValueError("resolve needs at least one requirement")
    first = reqs[0]
    parents = [_clean(p) for p in first.parent_context or [] if _clean(p)]
    meta = (first.attributes or {}).get("_row") or {}
    flags = list(meta.get("flags") or [])
    label = None
    rest = list(parents)
    if not first.item_code and rest and len(rest[-1]) <= label_max_chars:
        label = rest[-1].rstrip(":").strip() or None  # an unnumbered item below a short label row ("LED-3:")
        rest = rest[:-1]
    return BoqRow(
        workbook_id=str(first.workbook_id), sheet_name=first.sheet_name, row=int(first.source_row),
        boq_item_id=boq_item_id(first.workbook_id, first.sheet_name, first.source_row),
        serial=first.item_code, description=_clean(first.description_raw), unit_raw=first.unit_raw,
        unit_normalized=first.unit_normalized, discipline=first.discipline, parent_context=parents,
        parent_section=parents[0] if parents else None, parent_description=rest[-1] if rest else None,
        item_label=label, row_kind="parent_item" if "has_children" in flags else "item", flags=flags,
        fields={field_of(r): r.model_dump(mode="json") for r in reqs})


def group(reqs: list[EngineeringRequirementModel], *, label_max_chars: int = 30) -> list[BoqRow]:
    """Requirements -> rows in sheet / row order (a row keeps only the requirements given)."""
    by: dict[tuple, list[EngineeringRequirementModel]] = {}
    for r in reqs:
        by.setdefault((str(r.workbook_id), r.sheet_name, int(r.source_row)), []).append(r)
    return [resolve(v, label_max_chars=label_max_chars) for _k, v in sorted(by.items(), key=lambda kv: kv[0])]


def load_rows(workbook_id: str, *, requirement_ids: list[str] | None = None, sheets: list[str] | None = None,
              rows: list[int] | None = None) -> list[BoqRow]:
    """The workbook's rows from copilot_requirements (all requirements of the selected rows)."""
    import uuid

    from sqlalchemy import select

    from eidos.copilot import answers
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    with session_scope() as s:
        q = select(EngineeringRequirement).where(EngineeringRequirement.workbook_id == uuid.UUID(str(workbook_id)))
        if sheets:
            q = q.where(EngineeringRequirement.sheet_name.in_(sheets))
        if rows:
            q = q.where(EngineeringRequirement.source_row.in_([int(x) for x in rows]))
        models = [answers.requirement_model(r) for r in s.scalars(q)]
    if requirement_ids:
        want = {(m.sheet_name, m.source_row) for m in models if str(m.id) in {str(x) for x in requirement_ids}}
        models = [m for m in models if (m.sheet_name, m.source_row) in want]
    return group(models)


__all__ = ["BoqRow", "boq_item_id", "field_of", "group", "load_rows", "resolve"]
