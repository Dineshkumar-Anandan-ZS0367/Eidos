"""Column semantics (Phase 2 of docs/Accuracy-Enrich/copilot-evidence.md): what each column of a sheet means and
what answering it needs, computed from the sheet's own rows - never from column names or positions.

    sems = sheet_semantics(sheet_schema, sheet_snapshot)        # {column letter: ColumnSemantics}
    proposal = enrich_proposal(proposal, workbook_snapshot)      # every ColumnRole gets .semantics (kept if engineer-set)
    roles = attribute_roles_for(sheet_schema, sheet_snapshot)    # {attribute name: role} for requirements / planner

Attribute roles (see contracts.ColumnSemantics):
- identity: a greedy, deterministic choice. Rows are grouped by their description; an attribute column joins the
  identity when it tells apart at least `min_separated` rows that are still identical (e.g. class, size, and a
  rating where 150# and 300# rows share everything else). When no column alone makes rows unique (class and size
  identify an item only together), the column that splits the identical groups most joins. Stops when no column
  adds enough.
- consistency: a column whose value is (almost always) determined by one other attribute column (size in mm by size
  in inch); its disagreements are flags, never filters.
- context: one value for every row (nothing to tell apart).
- specification: every other attribute column (material, schedule, face, standard): verified against a
  specification, never required next to a quantity.
Remarks columns are `scope`; target columns `target`; total / amount columns `derived`.
Thresholds live in the ruleset copilot_semantics (seeded; editable)."""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict

from eidos.copilot import caches
from eidos.copilot.contracts import ColumnRole, ColumnSemantics, SheetSchema, WorkbookSchemaProposal

log = logging.getLogger("eidos.copilot.semantics")
RULESET_KEY = "copilot_semantics"

# Identical to config/seed/copilot/semantics.yaml (ruleset copilot_semantics).
DEFAULTS: dict = {
    "min_separated_rows": 2,          # an attribute joins the identity when it separates at least this many rows ...
    "min_separated_share": 0.005,     # ... and at least this share of the item rows
    "consistency_share": 0.80,        # X re-encodes Y when each fixes the other on this share of rows (data errors allowed)
    "consistency_min_rows": 5,
    "computed_dimensions": ["length", "area", "volume", "weight"],  # target units usually computed, not read
    "target_roles": ["dimension", "quantity", "revision_quantity"],
    "derived_roles": ["total", "amount", "contingency"],
}


def settings(s=None) -> dict:
    cfg, _rules, version = caches.ruleset_config(RULESET_KEY, DEFAULTS, s)
    cfg["_version"] = version
    return cfg


def _norm(v) -> str:
    return " ".join(str(v if v is not None else "").split()).upper()


def _value_type(values: list[str]) -> str | None:
    vals = [v for v in values if v]
    if not vals:
        return None
    num = sum(1 for v in vals if re.fullmatch(r"-?\d+(?:[.,]\d+)?", v))
    size = sum(1 for v in vals if re.fullmatch(r"\d+(?:\s+\d+/\d+|/\d+)?(?:\s*\"?\s*[xX]\s*\d+.*)?|\d+\s*[xX]\s*\d+.*", v))
    code = sum(1 for v in vals if re.fullmatch(r"[A-Z]{1,4}\d{0,3}[A-Z]{0,3}", v))
    n = len(vals)
    for kind, k in (("number", num), ("size", size), ("code", code)):
        if k >= 0.8 * n:
            return kind
    return "text" if num + size + code < 0.2 * n else "mixed"


# ---------------------------------------------------------------------------------------------- pure analysis
def _determined(pairs: list[tuple[str, str]], share: float) -> bool:
    """The second value is fixed by the first on at least `share` of the pairs."""
    by_first: dict[str, Counter] = defaultdict(Counter)
    for x, y in pairs:
        by_first[x][y] += 1
    return sum(c.most_common(1)[0][1] for c in by_first.values()) >= share * len(pairs)


def attribute_roles(rows: list[dict], descriptions: list[str], cfg: dict | None = None) -> dict[str, dict]:
    """rows: [{attribute: raw value}] aligned with descriptions (one per item row).
    -> {attribute: {role, derived_from, separates_rows, distinct_values, value_type, order}}."""
    cfg = {**DEFAULTS, **(cfg or {})}
    names = sorted({k for r in rows for k, v in r.items() if v not in (None, "")})
    n = len(rows)
    vals = {a: [_norm(r.get(a)) for r in rows] for a in names}
    out: dict[str, dict] = {a: {"distinct_values": len({v for v in vals[a] if v}), "value_type": _value_type(vals[a]),
                                "derived_from": [], "separates_rows": 0} for a in names}
    # context: one value (or none) everywhere
    for a in names:
        if out[a]["distinct_values"] <= 1:
            out[a]["role"] = "context"
    # consistency: a determined by b (functional dependency on the rows where both are filled)
    share, min_rows = float(cfg["consistency_share"]), int(cfg["consistency_min_rows"])
    for a in names:
        if out[a].get("role"):
            continue
        for b in names:
            # the primary of a re-encoded pair is the more detailed column (ties: the earlier one); only the other
            # is "consistency"
            if b == a or out[b].get("role") in ("context", "consistency") or \
                    (out[b]["distinct_values"], -names.index(b)) < (out[a]["distinct_values"], -names.index(a)):
                continue
            pairs = [(vb, va) for vb, va in zip(vals[b], vals[a], strict=True) if vb and va]
            if len(pairs) < min_rows:
                continue
            # a re-encodes b (size in mm vs size in inch) when each determines the other on almost every row; a
            # column that merely correlates (face finish by rating, standard by material) is a specification
            if _determined(pairs, share) and _determined([(va, vb) for vb, va in pairs], share):
                out[a]["role"] = "consistency"
                out[a]["derived_from"] = [b]
                break
    # identity: greedy, starting from the description
    min_sep = max(int(cfg["min_separated_rows"]), round(float(cfg["min_separated_share"]) * n))
    keys = [_norm(d) for d in descriptions]
    candidates = [a for a in names if not out[a].get("role")]
    order = 0

    def collisions(k: list[str]) -> int:
        c = Counter(k)
        return sum(v for v in c.values() if v > 1)

    # gain of an attribute = (rows it makes unique, new distinct keys it creates): the first decides; the second only
    # when no attribute alone makes rows unique (class and size that identify an item only together)
    current = collisions(keys)
    while candidates and current:
        best, best_gain, best_keys = None, (0, 0), None
        n_keys = len(set(keys))
        for a in candidates:
            k2 = [f"{k}|{v}" for k, v in zip(keys, vals[a], strict=True)]
            gain = (current - collisions(k2), len(set(k2)) - n_keys)
            if gain > best_gain or (gain == best_gain and best is not None and out[a]["distinct_values"] < out[best]["distinct_values"]):
                best, best_gain, best_keys = a, gain, k2
        if best is None or max(best_gain) < min_sep:
            break
        order += 1
        out[best].update(role="identity", separates_rows=best_gain[0] or best_gain[1], order=order)
        keys, current = best_keys, collisions(best_keys)
        candidates.remove(best)
    for a in candidates:
        out[a]["role"] = "specification"
    out["_remaining_identical_rows"] = {"role": "_meta", "rows": current}
    return out


def item_rows(sheet: SheetSchema, sh) -> tuple[list[dict], list[str], list[dict]]:
    """(attribute rows, descriptions, row infos) of the sheet's item rows, as normalisation sees them."""
    from eidos.copilot.requirements import _row_text, layout_from_schema
    from eidos.copilot.workbook.profiler import classify_rows, col_index, profiling_rules

    lay = layout_from_schema(sheet, sh)
    infos = [ri for ri in classify_rows(sh, lay, profiling_rules()) if ri.is_item]
    attr_cols = [c for c in sheet.columns if c.role == "attribute" and c.attribute]
    rows, descs, meta = [], [], []
    for ri in infos:
        rr = ri.span_rows or [ri.row]
        rows.append({c.attribute: _row_text(sh, rr, col_index(c.column)) for c in attr_cols})
        descs.append(ri.description)
        meta.append({"row": ri.row, "unit": ri.unit_raw})
    return rows, descs, meta


def sheet_semantics(sheet: SheetSchema, sh, cfg: dict | None = None) -> dict[str, ColumnSemantics]:
    """{column letter: ColumnSemantics} for every column of the approved / proposed sheet schema."""
    cfg = {**settings(), **(cfg or {})}
    rows, descs, meta = item_rows(sheet, sh)
    roles = attribute_roles(rows, descs, cfg) if rows else {}
    by_attr = {c.attribute: c.column for c in sheet.columns if c.role == "attribute" and c.attribute}
    unit_col = sheet.unit_source or next((c.column for c in sheet.columns if c.role == "unit"), None)
    kinds = Counter(unit_kind(m.get("unit")) for m in meta if m.get("unit"))
    computed_share = sum(v for k, v in kinds.items() if k in computed_kinds(cfg)) / max(1, sum(kinds.values()))
    out: dict[str, ColumnSemantics] = {}
    for c in sheet.columns:
        header = c.header or c.column
        if c.role == "attribute" and c.attribute in roles:
            r = roles[c.attribute]
            role = r["role"]
            meaning = {"identity": f"identifies the item: {header}",
                       "specification": f"item specification: {header} (verified against the specification)",
                       "consistency": f"{header} (must agree with {', '.join(r['derived_from'])})",
                       "context": f"{header} (same for every row)"}.get(role, header)
            out[c.column] = ColumnSemantics(
                meaning=meaning, value_type=r["value_type"], attribute_role=role,
                derived_from=[by_attr.get(x, x) for x in r["derived_from"]], applies_to="item rows",
                evidence_required=role == "specification", distinct_values=r["distinct_values"],
                separates_rows=r["separates_rows"] or None,
                validation=(["agree with " + ", ".join(by_attr.get(x, x) for x in r["derived_from"])] if role == "consistency"
                            else ["check against the specification (PMS / data sheet)"] if role == "specification" else []))
        elif c.role in (cfg.get("target_roles") or []):
            where = f" at {c.dimension_label}" if c.dimension_label else ""
            kind = f" ({c.dimension_kind})" if c.dimension_kind else ""
            out[c.column] = ColumnSemantics(
                meaning=f"quantity of the row's item{where}{kind}", value_type="number", attribute_role="target",
                unit_source=unit_col or ("header" if c.header else None), evidence_required=True,
                calculation_required=computed_share >= 0.5, applies_to="item rows",
                validation=["unit of the row", "never zero for missing evidence", "keep existing values"])
        elif c.role in (cfg.get("derived_roles") or []):
            out[c.column] = ColumnSemantics(meaning=f"{header} (derived from other cells)", attribute_role="derived",
                                            value_type="number", applies_to="item rows")
        elif c.role == "remarks":
            out[c.column] = ColumnSemantics(meaning=f"{header}: scope notes that narrow what is counted",
                                            attribute_role="scope", value_type="text", applies_to="item rows")
        elif c.role == "description":
            out[c.column] = ColumnSemantics(meaning=f"item description ({header})", attribute_role="identity",
                                            value_type="text", applies_to="item rows")
        elif c.role == "unit":
            out[c.column] = ColumnSemantics(meaning=f"unit of measure of the row's quantity ({header})",
                                            value_type="code", applies_to="item rows",
                                            validation=["known unit (unit registry)"])
        elif c.role == "serial":
            out[c.column] = ColumnSemantics(meaning="row number / item code", value_type="code",
                                            applies_to="item rows")
        else:
            out[c.column] = ColumnSemantics(meaning=header, applies_to="item rows")
    return out


_KIND_ALIASES = {"weight": "mass"}  # configuration says "weight"; the unit registry's kind is "mass"


def unit_kind(unit) -> str | None:
    """Kind of a unit by the unit registry (length / area / volume / mass / count / lump_sum ...); None = unknown."""
    from eidos.copilot import units

    if not unit:
        return None
    try:
        return units.normalize_unit(str(unit))[1]
    except Exception:  # noqa: BLE001 - an unknown unit only means "not known to be computed"
        return None


def computed_kinds(cfg: dict | None = None) -> set[str]:
    """Unit kinds whose quantities are usually computed (ruleset computed_dimensions)."""
    dims = (cfg or DEFAULTS).get("computed_dimensions") or []
    return {_KIND_ALIASES.get(str(d), str(d)) for d in dims}


def is_computed_unit(unit, cfg: dict | None = None) -> bool:
    return unit_kind(unit) in computed_kinds(cfg)


def _merge(computed: ColumnSemantics, given: ColumnSemantics | None) -> ColumnSemantics:
    """An engineer's semantics win; a model's free-text meaning / validation are kept, the computed roles win."""
    if given is None:
        return computed
    if given.source == "engineer":
        return given
    upd = {}
    if given.meaning:
        upd["meaning"] = given.meaning
    if given.validation:
        upd["validation"] = list(dict.fromkeys([*given.validation, *computed.validation]))
    if given.applies_to:
        upd["applies_to"] = given.applies_to
    return computed.model_copy(update=upd)


def enrich_sheet(sheet: SheetSchema, sh, cfg: dict | None = None) -> SheetSchema:
    sems = sheet_semantics(sheet, sh, cfg)
    cols = [c.model_copy(update={"semantics": _merge(sems[c.column], c.semantics)}) if c.column in sems else c
            for c in sheet.columns]
    return sheet.model_copy(update={"columns": cols})


def enrich_proposal(proposal: WorkbookSchemaProposal, snap, cfg: dict | None = None) -> WorkbookSchemaProposal:
    """Every column of every analysable sheet gets its semantics; sheets that fail analysis are kept unchanged."""
    names = set(snap.sheet_names)
    sheets = []
    for sh_schema in proposal.sheets:
        if sh_schema.table_type in ("notes", "ignore") or sh_schema.sheet_name not in names:
            sheets.append(sh_schema)
            continue
        try:
            sheets.append(enrich_sheet(sh_schema, snap.sheet(sh_schema.sheet_name), cfg))
        except Exception as e:  # noqa: BLE001 - semantics are an addition; a sheet without them still works
            log.warning("semantics for sheet %s failed: %s", sh_schema.sheet_name, e)
            sheets.append(sh_schema)
    return proposal.model_copy(update={"sheets": sheets})


def attribute_roles_for(sheet: SheetSchema, sh=None, cfg: dict | None = None) -> dict[str, str]:
    """{attribute name: role} - from the schema's own semantics when present, else computed from the sheet."""
    given = {c.attribute: c.semantics.attribute_role for c in sheet.columns
             if c.role == "attribute" and c.attribute and c.semantics and c.semantics.attribute_role}
    attrs = {c.attribute for c in sheet.columns if c.role == "attribute" and c.attribute}
    if attrs and attrs <= set(given):
        return given
    if sh is None:
        return given
    rows, descs, _meta = item_rows(sheet, sh)
    computed = attribute_roles(rows, descs, {**settings(), **(cfg or {})}) if rows else {}
    return {a: given.get(a) or (computed.get(a) or {}).get("role") or "specification" for a in attrs}


def column_role_of(col: ColumnRole) -> str | None:
    return col.semantics.attribute_role if col.semantics else None


__all__ = ["DEFAULTS", "attribute_roles", "attribute_roles_for", "computed_kinds", "enrich_proposal", "enrich_sheet",
           "is_computed_unit", "item_rows", "settings", "sheet_semantics", "unit_kind"]
