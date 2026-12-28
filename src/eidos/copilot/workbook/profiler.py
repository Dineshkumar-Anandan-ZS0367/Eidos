"""Deterministic workbook profiler (ruleset `copilot_profiling`; no discipline branching anywhere).

Per sheet it finds:
- the header band: the primary header row (most header-vocabulary cells), group headers above it (two or more
  spanning cells such as BID | POST BID), rows joined to it by vertical merges, and a numbering row below it
  (1, 2, 3 ... across the columns);
- repeated header rows (printed-page headers) and page furniture (Client / Rev / Page x of y);
- column semantics with evidence: header keywords, unit-vocabulary hit rate, numeric / formula distribution,
  location runs (label columns with numeric-or-empty data), qualified quantity columns (area / revision);
- row classes: heading / item / sub_item / note / subtotal / repeated_header / blank, from numbering shapes
  (1, 1.1, 1.9.1, a/b/c, A-G), unit presence, description-only rows and bold text;
- parent chains (headings and parent items), existing values in target cells (value / formula / error) and the
  candidate target cells;
- a header signature (sha256) used to reuse an approved schema for a workbook with the same layout.

`build_profile(snapshot, ...)` is pure (no DB); `profile_workbook(workbook_id)` stores it as kind=profile.
`classify_rows(sheet, layout)` is reused by normalization with the layout of the APPROVED schema.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from openpyxl.utils import column_index_from_string, get_column_letter

from eidos.copilot import units
from eidos.copilot.workbook import copilot_settings, rule_block
from eidos.copilot.workbook.parser import Cell, SheetSnapshot, WorkbookSnapshot

ROW_TYPES = ("heading", "item", "sub_item", "note", "subtotal", "repeated_header", "blank")
STRONG_ROLES = ("serial", "description", "unit", "quantity", "rate", "amount", "total", "remarks", "contingency")
VALUE_ROLES = ("quantity", "dimension", "revision_quantity")


# ---------------------------------------------------------------------------------------------- helpers
@lru_cache(maxsize=4096)
def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.IGNORECASE)


def _clean(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()


def _any(patterns, text: str) -> re.Match | None:
    for p in patterns or []:
        m = _rx(p).search(text)
        if m:
            return m
    return None


def col_letter(c: int) -> str:
    return get_column_letter(c)


def col_index(letter: str) -> int:
    return column_index_from_string(letter)


def profiling_rules() -> dict:
    keys = ("header_detection", "column_roles", "dimension_qualifiers", "subtotal", "numbering", "items",
            "column_inference", "identifiers", "consistency", "table_types", "disciplines")
    return {k: rule_block("copilot_profiling", k) for k in keys}


def numbering_of(text: str, cell: Cell | None, rules: dict) -> tuple[str | None, int | None, str | None]:
    """(kind, depth, name) of a serial text: kind "decimal" (depth = dot groups) | "relative" | None.
    An integral number shown with decimals ("3.00") is depth 1."""
    t = serial_text(text)
    if not t:
        return None, None, None
    if cell is not None and cell.is_numeric and float(cell.value).is_integer():
        return "decimal", 1, "decimal"
    for p in (rules.get("numbering") or {}).get("patterns") or []:
        if _rx(p["regex"]).match(t) if p.get("kind") == "decimal" else re.match(p["regex"], t):
            if p.get("kind") == "decimal":
                return "decimal", len(re.findall(r"\.\d", t)) + 1, "decimal"
            return "relative", None, p.get("name") or "relative"
    return None, None, None


def serial_text(text) -> str:
    """The serial as written, with a doubled separator typo repaired ("12..51" -> "12.51")."""
    t = _clean(text)
    return re.sub(r"(?<=\d)\.{2,}(?=\d)", ".", t)


def _number_key(text: str) -> tuple:
    parts = re.findall(r"\d+", text or "")
    while len(parts) > 1 and int(parts[-1]) == 0:
        parts = parts[:-1]
    return tuple(int(p) for p in parts)


# ---------------------------------------------------------------------------------------------- layout / rows
@dataclass
class Layout:
    """What row classification needs: inferred by the profiler or taken from the approved schema."""

    header_rows: list[int]
    data_start: int
    data_end: int
    repeated_header_rows: set[int] = field(default_factory=set)
    serial_col: int | None = None
    desc_cols: list[int] = field(default_factory=list)
    unit_col: int | None = None
    value_cols: list[int] = field(default_factory=list)
    target_cols: list[int] = field(default_factory=list)
    derived_cols: list[int] = field(default_factory=list)
    include_unitless_items: bool | None = None  # None -> ruleset "auto"
    furniture_texts: set[str] = field(default_factory=set)
    include_unitless_effective: bool | None = None  # set by classify_rows
    # "sticky" (default): an unnumbered top-level label (key < 1) stays open until the next label.
    # "first_group": it covers only the first top-level numbered group it introduces (BOQs whose section labels
    # name one group, e.g. "LCS" -> item 1 only; item 6 "Cable Glands" is not under "LV POWER CABLE").
    section_label_scope: str | None = None  # None -> ruleset items.section_label_scope (default "sticky")
    # a numbered row without a unit and without deeper children that is followed by numbered items of the same
    # depth is a context heading ("12.9 HORIZONTAL BEND ... of HDG sheet" above 12.10..12.14), not a note.
    unitless_context_headings: bool | None = None


@dataclass
class RowInfo:
    row: int
    type: str
    serial: str | None = None
    level: float | None = None
    description: str = ""
    description_cells: list[str] = field(default_factory=list)
    unit_raw: str | None = None
    unit_cell: str | None = None
    bold: bool = False
    flags: list[str] = field(default_factory=list)
    parent_rows: list[int] = field(default_factory=list)
    parent_context: list[str] = field(default_factory=list)
    span_rows: list[int] = field(default_factory=list)
    has_values: bool = False

    @property
    def is_item(self) -> bool:
        return self.type in ("item", "sub_item")


def _is_furniture(texts: list[str], lay: Layout, rules: dict) -> bool:
    pats = (rules.get("header_detection") or {}).get("page_furniture_patterns") or []
    return bool(texts) and all(t.lower() in lay.furniture_texts or _any(pats, t) for t in texts)


def _looks_like_unit(text: str) -> bool:
    """Short unit-like token that is not in the registry (kept, flagged unit_unrecognized)."""
    t = _clean(text)
    return 0 < len(t) <= 6 and not re.search(r"[\d:]", t) and len(t.split()) == 1


def own_cell(sh: SheetSnapshot, row: int, col: int) -> Cell | None:
    """The cell at (row, col), or the anchor of a VERTICAL merge in the same column; None when the position is
    covered by a merge anchored in another column (it belongs to that column's field)."""
    a = sh.anchor(row, col)
    if a[1] != col:
        return None
    return sh.cells.get(a)


def classify_rows(sh: SheetSnapshot, lay: Layout, rules: dict | None = None) -> list[RowInfo]:
    """Classify every row of the data range and build parent chains. Deterministic; no discipline logic."""
    rules = rules or profiling_rules()
    item_rules = rules.get("items") or {}
    sub_pats = (rules.get("subtotal") or {}).get("patterns") or []
    skip_cols = set(lay.derived_cols)
    infos: list[RowInfo] = []
    numbered: dict[int, tuple[str, int | None, str]] = {}

    for r in range(lay.data_start, lay.data_end + 1):
        cells = [c for c in sh.row_cells(r) if c.col not in skip_cols and not c.is_empty]
        ri = RowInfo(row=r, type="blank")
        infos.append(ri)
        if r in lay.repeated_header_rows:
            ri.type = "repeated_header"
            continue
        if not cells and not any(sh.is_merge_child(r, c) and sh.anchor(r, c)[0] < r for c in lay.desc_cols):
            continue
        texts = [_clean(c.text) for c in cells if _clean(c.text)]
        if texts and _is_furniture(texts, lay, rules):
            ri.type, ri.flags = "repeated_header", ["page_furniture"]
            continue
        # description (merge-aware: a vertical merge from an earlier row makes this a continuation row)
        cont_of = None
        desc_parts: list[str] = []
        for c in lay.desc_cols:
            a = sh.anchor(r, c)
            if a != (r, c):
                if a[0] < r and sh.text(*a):
                    cont_of = a[0]
                continue
            t = sh.text(r, c)
            if t:
                desc_parts.append(t)
                ri.description_cells.append(f"{col_letter(c)}{r}")
                ri.span_rows = list(sh.merge_rows(r, c))
        ri.description = " ".join(desc_parts)
        ri.bold = any(sh.cell(r, c) is not None and sh.cell(r, c).bold for c in lay.desc_cols)
        if lay.serial_col:
            sc = sh.cell(r, lay.serial_col)
            if sc is not None and not sh.is_merge_child(r, lay.serial_col) and _clean(sc.text):
                ri.serial = _clean(sc.text)
                if serial_text(ri.serial) != ri.serial:
                    ri.flags.append("serial_typo")
                    ri.serial = serial_text(ri.serial)
                kind, depth, name = numbering_of(ri.serial, sc, rules)
                if kind:
                    numbered[r] = (kind, depth, name)
        # unit: this row, else another row of a merged (multi-row) description
        if lay.unit_col:
            for ur in ri.span_rows or [r]:
                uc = own_cell(sh, ur, lay.unit_col)
                if uc is not None and _clean(uc.text):
                    ri.unit_raw, ri.unit_cell = _clean(uc.text), uc.coord
                    break
        ri.has_values = any(sh.cell(r, c) is not None and sh.cell(r, c).is_numeric for c in lay.value_cols)
        if cont_of is not None and not ri.description and not ri.serial:
            ri.type, ri.flags = "note", ["continuation"]
            ri.parent_rows = [cont_of]
            continue
        if ri.description and _any(sub_pats, ri.description):
            ri.type = "subtotal"
            continue
        if not ri.description:
            sums = any(sh.cell(r, c) is not None and "SUM(" in (sh.cell(r, c).formula or "").upper()
                       for c in lay.value_cols)
            ri.type = "subtotal" if sums else "note"
            continue
        if len(ri.description) < int(item_rules.get("description_min_chars", 2)):
            ri.type = "note"
            continue
        unit_ok = bool(ri.unit_raw) and (units.is_unit(ri.unit_raw) or _looks_like_unit(ri.unit_raw))
        if ri.unit_raw and not units.is_unit(ri.unit_raw):
            if unit_ok:
                ri.flags.append("unit_unrecognized")
            else:
                ri.unit_raw, ri.unit_cell = None, None
        if not lay.value_cols:
            ri.type = "note"
        elif unit_ok or lay.unit_col is None and (r in numbered or ri.has_values or not ri.bold):
            ri.type = "item"
        else:
            ri.type = "cand"

    # flat numbering (one level, no a/b/c) -> numbered rows without a unit are items too ("auto")
    depths = [d for k, d, _ in numbered.values() if k == "decimal"]
    flat = bool(numbered) and all(k == "decimal" for k, _, _ in numbered.values()) and max(depths or [1]) == 1
    mode = str(item_rules.get("unitless_numbered_leaf", "auto")).lower()
    include_unitless = lay.include_unitless_items
    if include_unitless is None:
        include_unitless = mode == "always" or (mode == "auto" and (flat or lay.unit_col is None))
    lay.include_unitless_effective = bool(include_unitless)

    content = [i for i in infos if i.type not in ("blank",) and "continuation" not in i.flags]

    def next_content(idx: int) -> RowInfo | None:
        for j in range(idx + 1, len(content)):
            if content[j].type != "repeated_header":
                return content[j]
        return None

    def has_deeper_child(idx: int) -> bool:
        me = numbered.get(content[idx].row)
        if not me:
            return False
        my_key = _number_key(content[idx].serial or "")
        for j in range(idx + 1, len(content)):
            nb = numbered.get(content[j].row)
            if nb is None:
                continue
            if me[0] == "decimal":
                if nb[0] == "relative":
                    return True
                if nb[1] == me[1] and _number_key(content[j].serial or "") == my_key:
                    return True  # "3.0" restating the heading "3.00": its first child
                return (nb[1] or 0) > (me[1] or 0)
            return False  # a relative serial (a, b...) has no numbered children
        return False

    context_headings = lay.unitless_context_headings
    if context_headings is None:
        context_headings = bool(item_rules.get("unitless_context_headings", False))

    def heads_siblings(idx: int) -> bool:
        """The next content row is a numbered item of the same decimal depth (this row describes them)."""
        me = numbered.get(content[idx].row)
        nxt = next_content(idx)
        if not me or me[0] != "decimal" or nxt is None or nxt.type != "item":
            return False
        nb = numbered.get(nxt.row)
        return bool(nb) and nb[0] == "decimal" and nb[1] == me[1]

    parents = {ri.row for idx, ri in enumerate(content) if ri.row in numbered and has_deeper_child(idx)}
    for idx, ri in enumerate(content):
        if ri.is_item and ri.row in parents:
            ri.flags.append("has_children")  # an item that is also a parent (e.g. "10 Trefoil clamps" + 10.1)
        if ri.type != "cand":
            continue
        if ri.row in numbered:
            if has_deeper_child(idx):
                ri.type = "heading"
            elif context_headings and heads_siblings(idx):
                ri.type = "heading"
                ri.flags.append("numbered_context")
            elif context_headings and (nx := next_content(idx)) is not None and nx.type == "item" \
                    and nx.row not in numbered:  # "13.1 LED-3:" labelling the unnumbered item row below it
                ri.type = "heading"
                ri.flags.append("label_of_next")
            elif include_unitless:
                ri.type = "item"
                ri.flags.append("no_unit")
            else:  # a numbered row without unit introduces UNNUMBERED items (heading) or is a note
                nxt = next_content(idx)
                ri.type = "heading" if nxt is not None and nxt.type == "item" and nxt.row not in numbered else "note"
                if ri.type == "note":
                    ri.flags.append("numbered_without_unit")
        else:
            nxt = next_content(idx)
            if ri.bold or (nxt is not None and (nxt.type in ("item", "cand") or nxt.row in numbered)):
                ri.type = "heading"
            else:
                ri.type = "note"

    scope = lay.section_label_scope or str(item_rules.get("section_label_scope") or "sticky")
    _build_hierarchy(content, numbered, parents, section_label_scope=scope)
    return infos


def _short(text: str, n: int = 300) -> str:
    t = _clean(text)
    return t if len(t) <= n else t[: n - 1] + "…"


def _build_hierarchy(content: list[RowInfo], numbered: dict, parents: set[int], *,
                     section_label_scope: str = "sticky") -> None:
    """Stack of (key, row, text, numbered, is_heading); items get the stack as parent context.
    Numbered rows sit at their depth (relative a/b/c: last decimal depth + 1); unnumbered headings sit just above
    the next numbered row they introduce (key = level - 0.5). A numbered context heading (flag numbered_context)
    sits just above its same-depth siblings (key = level - 0.25).
    section_label_scope="first_group": an unnumbered top-level label (key < 1) is closed when a top-level numbered
    row of another group than the first one it introduced arrives."""
    stack: list[tuple[float, int, str, bool, bool]] = []
    label_group: dict[int, int] = {}  # label row -> first top-level number it introduced
    last_decimal_depth = 0
    rel_kinds: list[str] = []
    prev: RowInfo | None = None

    def level_of(row: int) -> float | None:
        k = numbered.get(row)
        if not k:
            return None
        if k[0] == "decimal":
            return float(k[1] or 1)
        return float(last_decimal_depth + 1 + (rel_kinds.index(k[2]) if k[2] in rel_kinds else len(rel_kinds)))

    def lookahead_level(i: int) -> float | None:
        depth, kinds = last_decimal_depth, list(rel_kinds)
        for j in range(i + 1, len(content)):
            ri = content[j]
            if ri.type == "heading" and ri.row not in numbered:
                return None
            k = numbered.get(ri.row)
            if k:
                if k[0] == "decimal":
                    return float(k[1] or 1)
                return float(depth + 1 + (kinds.index(k[2]) if k[2] in kinds else len(kinds)))
        return None

    for i, ri in enumerate(content):
        if ri.type not in ("heading", "item", "cand"):
            if ri.type in ("subtotal",):
                prev = ri
            continue
        k = numbered.get(ri.row)
        if k:
            if k[0] == "decimal":
                last_decimal_depth = int(k[1] or 1)
                rel_kinds = []
            elif k[2] not in rel_kinds:
                rel_kinds.append(k[2])
            lvl = level_of(ri.row)
            if "numbered_context" in ri.flags:
                lvl -= 0.25
            ri.level = lvl
            if section_label_scope == "first_group" and k[0] == "decimal" and int(k[1] or 1) == 1:
                top = (_number_key(ri.serial or "") or (None,))[0]
                for pos, e in enumerate(stack):
                    if e[3] or e[0] >= 1:
                        continue
                    first = label_group.setdefault(e[1], top)
                    if first != top:
                        del stack[pos:]
                        break
            same = next((e for e in stack if e[3] and e[4] and _number_key(ri.serial or "") == _number_key(
                next((c.serial or "" for c in content if c.row == e[1]), ""))), None) if k[0] == "decimal" else None
            if same is not None and ri.is_item:  # "3.0" item restating the open heading "3.00": a leaf child
                ri.parent_rows = [e[1] for e in stack]
                ri.parent_context = [e[2] for e in stack]
                prev = ri
                continue
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            ri.parent_rows = [e[1] for e in stack]
            ri.parent_context = [e[2] for e in stack]
            if ri.type == "heading" or ri.row in parents:  # a numbered item without children is a leaf
                stack.append((lvl, ri.row, _short(ri.description), True, ri.type == "heading"))
        elif ri.type == "heading":
            if prev is not None and prev.type == "heading" and prev.row in numbered and not ri.bold:
                key = (prev.level or 1) + 0.5
            else:
                la = lookahead_level(i)
                if la is not None:
                    key = la - 0.5
                elif ri.bold or not stack:
                    key = 0.5
                else:
                    key = stack[-1][0] + 0.5
            ri.level = key
            while stack and stack[-1][0] >= key:
                stack.pop()
            ri.parent_rows = [e[1] for e in stack]
            ri.parent_context = [e[2] for e in stack]
            stack.append((key, ri.row, _short(ri.description), False, True))
        else:  # unnumbered item: a leaf under the current stack
            ri.parent_rows = [e[1] for e in stack]
            ri.parent_context = [e[2] for e in stack]
        if ri.is_item and any(e[3] for e in stack if e[1] in ri.parent_rows):
            ri.type = "sub_item"
        prev = ri


# ---------------------------------------------------------------------------------------------- header band
def _header_role(parts: list[str], rules: dict) -> tuple[dict | None, str | None]:
    """First role rule matching the most specific header part, then the joined header."""
    roles = (rules.get("column_roles") or {}).get("roles") or []
    for text in [*reversed(parts), " / ".join(parts)]:
        t = _clean(text)
        if not t:
            continue
        for rr in roles:
            if _any(rr.get("patterns"), t):
                return rr, t
    return None, None


def _keyword_hits(sh: SheetSnapshot, r: int, rules: dict) -> int:
    hits = 0
    for c in sh.row_cells(r):
        if c.is_numeric or c.formula:
            continue
        t = _clean(c.text)
        if 0 < len(t) <= 60 and _header_role([t], rules)[0] is not None:
            hits += 1
    return hits


def _numbering_row(sh: SheetSnapshot, r: int, share: float) -> bool:
    cells = sh.row_cells(r)
    nums = [(c.col, c.value) for c in cells if c.is_numeric]
    if len(nums) < 3 or len(nums) < share * len(cells):
        return False
    inc = sum(1 for (c1, v1), (c2, v2) in itertools.pairwise(nums) if v2 > v1 and c2 > c1)
    return inc >= 0.8 * (len(nums) - 1) and all(float(v).is_integer() for _, v in nums)


def detect_header_band(sh: SheetSnapshot, rules: dict) -> dict:
    hd = rules.get("header_detection") or {}
    scan = min(int(hd.get("scan_rows", 60)), sh.max_row)
    best, best_hits = None, 0
    for r in range(1, scan + 1):
        h = _keyword_hits(sh, r, rules)
        if h > best_hits:
            best, best_hits = r, h
    if best is None or best_hits < int(hd.get("min_keyword_hits", 2)):
        return {"primary": None, "header_rows": [], "group_rows": [], "numbering_row": None, "data_start": 1}
    primary = best
    prim_cols = {c.col for c in sh.row_cells(primary) if _clean(c.text)}
    for (r, c), a in sh.merge_map.items():  # merged primary header cells cover their whole span
        if a[0] == primary and r == primary:
            prim_cols.add(c)
    band = {primary}
    # rows tied to the primary header by vertical merges (A5:A7 -> rows 5..7)
    for (r, c), a in sh.merge_map.items():
        if a[0] == primary and r > primary and r - primary <= 3:
            band.add(r)
    # group headers above: >= 2 horizontally merged cells, each spanning >= 2 populated primary header cells
    # (BID over "Wt in kg | Material", POST BID over the next pair); title blocks and page furniture never qualify
    prim_text = {c.col for c in sh.row_cells(primary) if _clean(c.text)}
    furn = hd.get("page_furniture_patterns") or []
    groups = []
    for r in range(primary - 1, max(0, primary - 1 - int(hd.get("group_header_max_rows_above", 3))), -1):
        cells = [c for c in sh.row_cells(r) if _clean(c.text) and not c.is_numeric]
        if not cells or any(_any(furn, _clean(c.text)) for c in cells):
            continue
        spanning = 0
        for c in cells:
            span = {cc for (rr, cc), a in sh.merge_map.items() if a == (r, c.col) and rr == r}
            if len(span) >= 2 and len(span & prim_text) >= 2:
                spanning += 1
        if spanning >= 2 and spanning == len(cells):
            groups.append(r)
            band.add(r)
    last = max(band)
    numbering = None
    share = float(hd.get("numbering_row_min_share", 0.5))
    for r in range(last + 1, min(sh.max_row, last + 3) + 1):
        if _numbering_row(sh, r, share):
            numbering = r
            break
        if sh.row_cells(r):
            break
    header_rows = sorted(band | ({numbering} if numbering else set()))
    # content rows interleaved with the band (a block title between a group header and the primary header) start
    # the data range; the header rows after them are then skipped like repeated headers
    inner = [r for r in range(min(header_rows), max(header_rows)) if r not in band and sh.row_cells(r)]
    data_start = min(inner) if inner else max(header_rows) + 1
    return {"primary": primary, "header_rows": header_rows, "group_rows": sorted(groups),
            "numbering_row": numbering, "data_start": data_start,
            "inner_header_rows": [r for r in header_rows if r >= data_start]}


def _header_parts(sh: SheetSnapshot, col: int, band: dict) -> tuple[list[str], list[str]]:
    parts, cells = [], []
    for r in band["header_rows"]:
        a = sh.anchor(r, col)
        c = sh.cells.get(a)
        if c is None or c.is_empty:
            continue
        if r == band.get("numbering_row") and (c.is_numeric or c.formula or re.search(r"\d", c.text or "")):
            continue
        t = _clean(c.text)
        if t and (not parts or parts[-1] != t):
            parts.append(t)
            if c.coord not in cells:
                cells.append(c.coord)
    return parts, cells


def _repeated_headers(sh: SheetSnapshot, band: dict, rules: dict) -> list[int]:
    hd = rules.get("header_detection") or {}
    p = band.get("primary")
    if not p:
        return []
    sig = {c.col: _clean(c.text).lower() for c in sh.row_cells(p) if _clean(c.text)}
    need = max(int(hd.get("repeated_header_min_cells", 2)),
               round(float(hd.get("repeated_header_min_match", 0.6)) * len(sig)))
    out = []
    for r in range(band["data_start"], sh.max_row + 1):
        cells = {c.col: _clean(c.text).lower() for c in sh.row_cells(r) if _clean(c.text)}
        if cells and sum(1 for k, v in sig.items() if cells.get(k) == v) >= need:
            out.append(r)
    return out


# ---------------------------------------------------------------------------------------------- columns
def _column_stats(sh: SheetSnapshot, col: int, rows: list[int]) -> dict:
    st = {"non_empty": 0, "numeric": 0, "text": 0, "formula": 0, "sum_formula": 0, "error": 0, "unit_hits": 0,
          "avg_text_len": 0.0, "merged_children": 0}
    lens = []
    for r in rows:
        if sh.is_merge_child(r, col):
            st["merged_children"] += 1
            continue
        c = sh.cell(r, col)
        if c is None or c.is_empty:
            continue
        st["non_empty"] += 1
        if c.formula:
            st["formula"] += 1
            if "SUM(" in c.formula.upper():
                st["sum_formula"] += 1
        if c.error:
            st["error"] += 1
        if c.is_numeric:
            st["numeric"] += 1
        elif isinstance(c.value, str) and c.value.strip():
            st["text"] += 1
            lens.append(len(_clean(c.value)))
            if units.is_unit(c.value):
                st["unit_hits"] += 1
    st["avg_text_len"] = round(sum(lens) / len(lens), 1) if lens else 0.0
    return st


def _qualifier(parts: list[str], rules: dict) -> tuple[str | None, str | None]:
    """(dimension_kind, label) from a quantity header's qualifiers: "QUANTITY (R-0)" -> (revision, "R-0"),
    "Quantity - COT Area" -> (area, "COT Area"), "BID / Wt in kg" -> (revision, "BID")."""
    dq = rules.get("dimension_qualifiers") or {}
    qty_words = r"\b(qty|quantity|quantities|weight|wt|in|kg|kgs|mt|nos)\b"
    for kind in ("revision", "area", "tank"):
        for part in parts:
            m = _any(dq.get(kind), part)
            if not m:
                continue
            if kind == "revision" and re.fullmatch(r"R\s*-?\s*\d+", m.group(0).strip(), re.IGNORECASE):
                return kind, m.group(0).strip().upper().replace(" ", "")
            label = _clean(re.sub(qty_words, " ", part, flags=re.IGNORECASE))
            label = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", label)).strip(" -–:/.,")
            label = re.sub(r"^\(\s*\)$", "", label).strip()
            return kind, label or _clean(part)
    return None, None


def infer_columns(sh: SheetSnapshot, band: dict, data_rows: list[int], rules: dict) -> list[dict]:
    """Column proposals with evidence. Each: {column, header, header_cells, stats, role, attribute,
    dimension_kind, dimension_label, target, reason, confidence}."""
    ci = rules.get("column_inference") or {}
    dq = rules.get("dimension_qualifiers") or {}
    cols: list[dict] = []
    for col in range(1, sh.max_col + 1):
        parts, hcells = _header_parts(sh, col, band)
        st = _column_stats(sh, col, data_rows)
        numbered_col = band.get("numbering_row") and sh.cell(band["numbering_row"], col) is not None
        if not parts and st["non_empty"] == 0 and not numbered_col:
            continue
        rr, _matched = _header_role(parts, rules)
        info = {"column": col_letter(col), "header": " / ".join(parts) or None, "header_cells": hcells,
                "stats": st, "role": None, "attribute": None, "dimension_kind": None, "dimension_label": None,
                "target": False, "reason": None, "confidence": None, "_rule": rr, "_parts": parts,
                "_numbered": bool(numbered_col), "_merged_only": st["non_empty"] == 0 and st["merged_children"] > 0}
        info["_inherited_header"] = bool(hcells) and all(
            col_index(re.match(r"[A-Z]+", hc).group(0)) != col for hc in hcells)
        cols.append(info)

    # 1. location runs: labelled columns without strong-role vocabulary, numeric-or-empty data, contiguous
    def label_candidate(x: dict) -> bool:
        st = x["stats"]
        numeric_ok = st["non_empty"] == 0 or (st["numeric"] + st["formula"]) >= float(
            ci.get("numeric_ratio_min", 0.8)) * st["non_empty"]
        strong = x["_rule"] is not None and x["_rule"].get("role") in STRONG_ROLES
        return numeric_ok and not strong and not x.get("_inherited_header") and (
            bool(x["header"]) or x["_numbered"])

    runs, cur = [], []
    for x in cols:
        if label_candidate(x) and (not cur or col_index(x["column"]) == col_index(cur[-1]["column"]) + 1):
            cur.append(x)
        else:
            if len(cur) >= int(dq.get("location_min_run", 2)):
                runs.append(cur)
            cur = [x] if label_candidate(x) else []
    if len(cur) >= int(dq.get("location_min_run", 2)):
        runs.append(cur)
    in_run = set()
    for run in runs:
        labelled = [x for x in run if x["header"]]
        if len(labelled) < int(dq.get("location_min_run", 2)) or sum(
                1 for x in labelled if x["_rule"] is None) < 0.7 * len(labelled):
            continue
        for x in run:
            in_run.add(x["column"])
            x.update(role="dimension", dimension_kind="location", dimension_label=x["header"],
                     target=bool(x["header"]),
                     reason=(f"location label column in a run of {len(run)} label columns "
                             f"({run[0]['column']}..{run[-1]['column']}); data numeric or empty"
                             if x["header"] else "inside the location run but has no header label"),
                     confidence=0.85 if x["header"] else 0.4)

    # 2. header vocabulary
    for x in cols:
        if x["column"] in in_run:
            continue
        rr = x["_rule"]
        if rr is None:
            continue
        x["role"] = rr["role"]
        x["attribute"] = rr.get("attribute")
        x["reason"] = f"header '{x['header']}' matches {rr['role']}" + (
            f" ({rr['attribute']})" if rr.get("attribute") else "") + " vocabulary"
        x["confidence"] = 0.9
        if x["role"] == "quantity":
            kind, label = _qualifier(x["_parts"], rules)
            if kind == "revision":
                x.update(role="revision_quantity", dimension_kind="revision", dimension_label=label)
                x["reason"] += f"; revision qualifier '{label}'"
            elif kind:
                x.update(role="dimension", dimension_kind=kind, dimension_label=label)
                x["reason"] += f"; {kind} qualifier '{label}'"

    # 3. data evidence for unlabelled columns
    first_text_col = None
    for x in cols:
        st = x["stats"]
        if x["role"] is not None:
            continue
        if st["text"] and st["unit_hits"] >= int(ci.get("unit_hits_min", 3)) and st["unit_hits"] >= float(
                ci.get("unit_hit_rate_min", 0.6)) * st["text"]:
            x.update(role="unit", reason=f"{st['unit_hits']}/{st['text']} values are known units", confidence=0.8)
        elif st["text"] and st["avg_text_len"] >= float(ci.get("description_min_avg_len", 12)) and (
                first_text_col is None or col_index(x["column"]) - col_index(first_text_col) <= 1):
            first_text_col = first_text_col or x["column"]
            x.update(role="description", reason=f"long text (avg {st['avg_text_len']} chars), no header",
                     confidence=0.6)
    # a serial column: leftmost column whose values are numbering shapes
    if not any(x["role"] == "serial" for x in cols):
        for x in cols[:3]:
            if x["role"] is None and x["stats"]["non_empty"]:
                x.update(role="serial", reason="leftmost column of numbering values", confidence=0.5)
                break

    # 4. units: keep the unit column with the most unit hits as the unit source
    unit_cols = [x for x in cols if x["role"] == "unit"]
    unit_src = max(unit_cols, key=lambda x: x["stats"]["unit_hits"], default=None)
    if unit_src is not None and unit_src["stats"]["unit_hits"] == 0:
        unit_src = None
    for x in unit_cols:
        if x is not unit_src and unit_src is not None:
            x["reason"] = (x["reason"] or "") + (f"; only {x['stats']['unit_hits']} unit values - "
                                                 f"{unit_src['column']} holds the units ({unit_src['stats']['unit_hits']})")
    # 5. derived columns (formulas on most rows) and plain quantity beside dimensions -> totals, not targets
    has_dims = any(x["role"] in ("dimension", "revision_quantity") for x in cols)
    ratio = float(ci.get("derived_formula_ratio_min", 0.5))
    for x in cols:
        st = x["stats"]
        if x["role"] in VALUE_ROLES and st["non_empty"] and st["formula"] >= ratio * st["non_empty"] and (
                st["sum_formula"] or x["role"] == "quantity") and st["formula"] >= 2:
            x.update(role="total", dimension_kind=None, dimension_label=None,
                     reason=(x["reason"] or "") + f"; derived: {st['formula']} formulas"
                     + (f" ({st['sum_formula']} SUM)" if st["sum_formula"] else ""))
        elif x["role"] == "quantity" and has_dims:
            x.update(role="total", reason=(x["reason"] or "") + "; row total beside the dimension columns")
        elif x["role"] in VALUE_ROLES and x["dimension_kind"] != "location":
            x["target"] = True
        if x["role"] == "total" and x["stats"]["formula"] >= 2:
            x["reason"] = (x["reason"] or "") + "; formulas are kept"
        if x["role"] is None:
            x.update(role="ignore", reason=x["reason"] or ("merged into a neighbouring column"
                                                           if x["_merged_only"] else "no header role and no data "
                                                                                     "evidence"),
                     confidence=0.5)
        if x.get("_inherited_header") and x["stats"]["non_empty"] == 0 and x["role"] not in ("dimension",):
            x.update(role="ignore", attribute=None, target=False, dimension_kind=None, dimension_label=None,
                     reason=f"header cell {x['header_cells'][0]} belongs to a neighbouring merged column; no data")
        if x["role"] == "attribute" and x["stats"]["non_empty"] == 0:
            x.update(role="ignore", attribute=None, reason=(x["reason"] or "") + "; no data in this column")
    for x in cols:
        if x["role"] in ("dimension", "revision_quantity", "quantity") and x["role"] != "total" and not x.get(
                "target") and x["dimension_label"]:
            x["target"] = True
    return cols


# ---------------------------------------------------------------------------------------------- sheet profile
def _layout_from_columns(sh: SheetSnapshot, band: dict, cols: list[dict], repeated: list[int], furniture: set,
                         data_end: int) -> Layout:
    def first(role):
        return next((col_index(x["column"]) for x in cols if x["role"] == role), None)

    unit_cols = [x for x in cols if x["role"] == "unit"]
    unit_src = max(unit_cols, key=lambda x: x["stats"]["unit_hits"], default=None)
    return Layout(
        header_rows=band["header_rows"], data_start=band["data_start"], data_end=data_end,
        repeated_header_rows=set(repeated), serial_col=first("serial"),
        desc_cols=[col_index(x["column"]) for x in cols if x["role"] == "description"],
        unit_col=col_index(unit_src["column"]) if unit_src is not None and unit_src["stats"]["unit_hits"] else None,
        value_cols=[col_index(x["column"]) for x in cols if x["role"] in VALUE_ROLES],
        target_cols=[col_index(x["column"]) for x in cols if x.get("target")],
        derived_cols=[col_index(x["column"]) for x in cols if x["role"] in ("total", "amount")
                      and x["stats"]["formula"]],
        furniture_texts=furniture)


def existing_value(sh: SheetSnapshot, row: int, col: int) -> dict | None:
    """{value, formula, kind} of a target cell, None when blank (a blank is never 0) or covered by a merge
    anchored in another column."""
    c = own_cell(sh, row, col)
    if c is None or c.is_empty:
        return None
    if c.error:
        return {"value": c.error, "formula": c.formula, "kind": "error"}
    if c.formula:
        return {"value": c.value, "formula": c.formula, "kind": "formula"}
    return {"value": c.value, "formula": None, "kind": "value"}


def _identifiers(text: str, rules: dict) -> list[str]:
    out = []
    for p in (rules.get("identifiers") or {}).get("patterns") or []:
        for m in re.finditer(p, text or ""):
            v = _clean(m.group(0))
            if v not in out:
                out.append(v)
    return out


def _discipline(texts: list[str], rules: dict) -> tuple[str | None, dict]:
    d = rules.get("disciplines") or {}
    blob = " ".join(texts).lower()
    scores = {k: sum(blob.count(w.lower()) for w in words) for k, words in (d.get("keywords") or {}).items()}
    best = max(scores, key=scores.get, default=None)
    if best is None or scores[best] < int(d.get("min_score", 3)):
        return None, scores
    return best, scores


def _sample_rows(sh: SheetSnapshot, infos: list[RowInfo], layout: Layout, n: int) -> list[dict]:
    by_type: dict[str, list[RowInfo]] = {}
    for ri in infos:
        by_type.setdefault(ri.type, []).append(ri)
    picked: list[RowInfo] = []
    quotas = [("heading", 0.2), ("subtotal", 0.08), ("repeated_header", 0.04), ("note", 0.08), ("sub_item", 0.25)]
    for t, q in quotas:
        rows = by_type.get(t, [])
        k = min(len(rows), max(1 if rows else 0, int(n * q)))
        if rows and k:
            step = max(1, len(rows) // k)
            picked += rows[::step][:k]
    with_existing = [ri for ri in by_type.get("item", []) + by_type.get("sub_item", [])
                     if any(existing_value(sh, ri.row, c) for c in layout.target_cols)]
    picked += with_existing[:2]
    rest = n - len({id(p) for p in picked})
    items = by_type.get("item", [])
    if items and rest > 0:
        step = max(1, len(items) // rest)
        picked += items[::step][:rest]
    seen, out = set(), []
    for ri in sorted(picked, key=lambda x: x.row):
        if ri.row in seen:
            continue
        seen.add(ri.row)
        vals = {}
        for c in sh.row_cells(ri.row):
            if c.col in layout.desc_cols or c.is_empty:
                continue
            vals[col_letter(c.col)] = (c.formula or _clean(c.text))[:40]
            if len(vals) >= 12:
                break
        out.append({"row": ri.row, "type": ri.type, "serial": ri.serial, "description": _short(ri.description, 120),
                    "unit": ri.unit_raw, "parent": _short(ri.parent_context[-1], 60) if ri.parent_context else None,
                    "values": vals})
        if len(out) >= n:
            break
    return out


def furniture_texts(sh: SheetSnapshot, header_rows: list[int]) -> set[str]:
    """Texts of the rows above the header band (title block); the same text later is page furniture."""
    out: set[str] = set()
    for r in range(1, min(header_rows) if header_rows else 1):
        out |= {_clean(c.text).lower() for c in sh.row_cells(r) if _clean(c.text)}
    return out


def profile_sheet(sh: SheetSnapshot, rules: dict | None = None, *, sample_rows: int = 25) -> dict:
    rules = rules or profiling_rules()
    band = detect_header_band(sh, rules)
    repeated = sorted(set(_repeated_headers(sh, band, rules)) | set(band.get("inner_header_rows") or []))
    furniture = furniture_texts(sh, band["header_rows"])
    # data rows for column statistics: after the band, not repeated headers / page furniture
    data_rows = []
    pats = (rules.get("header_detection") or {}).get("page_furniture_patterns") or []
    for r in range(band["data_start"], sh.max_row + 1):
        if r in repeated:
            continue
        texts = [_clean(c.text) for c in sh.row_cells(r) if _clean(c.text) and not c.formula]
        if texts and all(t.lower() in furniture or _any(pats, t) for t in texts):
            continue
        data_rows.append(r)
    cols = infer_columns(sh, band, data_rows, rules)
    derived = {col_index(x["column"]) for x in cols if x["role"] in ("total", "amount") and x["stats"]["formula"]}
    data_end = band["data_start"] - 1
    for r in data_rows:
        if any(c.col not in derived and not c.is_empty for c in sh.row_cells(r)):
            data_end = r
    data_end = max(data_end, band["data_start"])
    layout = _layout_from_columns(sh, band, cols, repeated, furniture, data_end)
    infos = classify_rows(sh, layout, rules)
    items = [ri for ri in infos if ri.is_item]
    # existing values / candidate targets on item rows
    existing, target_cells, covered = [], 0, 0
    for ri in items:
        for c in layout.target_cols:
            if sh.anchor(ri.row, c)[1] != c:
                covered += 1
                continue
            target_cells += 1
            ev = existing_value(sh, ri.row, c)
            if ev:
                existing.append({"cell": f"{col_letter(c)}{sh.anchor(ri.row, c)[0]}", **ev})
    counts = {t: 0 for t in ROW_TYPES}
    rows_by_type: dict[str, list[int]] = {}
    for ri in infos:
        counts[ri.type] = counts.get(ri.type, 0) + 1
        rows_by_type.setdefault(ri.type, []).append(ri.row)
    depth = max((ri.level or 0) for ri in infos if ri.level is not None) if any(
        ri.level is not None for ri in infos) else 0
    numbered_flat = all((ri.level or 1) <= 1 for ri in infos if ri.serial)
    roles = [x["role"] for x in cols]
    unit_col = col_letter(layout.unit_col) if layout.unit_col else None
    unit_from_header = None
    if unit_col is None:
        for x in cols:
            if x.get("target"):
                u = units.unit_in_text(x["header"])
                if u[0]:
                    unit_from_header = {"unit": u[0], "dimension": u[1], "column": x["column"]}
                    break
    ident_share = (sum(1 for ri in items if _identifiers(ri.description, rules)) / len(items)) if items else 0.0
    features = {
        "item_rows": len(items), "target_columns": sum(1 for x in cols if x.get("target")),
        "unit_column": unit_col, "identifier_share": round(ident_share, 2),
        "revision_columns": sum(1 for x in cols if x["role"] == "revision_quantity"),
        "existing_share": round(len(existing) / target_cells, 2) if target_cells else 0.0,
        "attribute_columns": sum(1 for x in cols if x["role"] == "attribute"),
        "location_columns": sum(1 for x in cols if x["dimension_kind"] == "location"),
        "area_columns": sum(1 for x in cols if x["dimension_kind"] == "area"),
        "tank_columns": sum(1 for x in cols if x["dimension_kind"] == "tank"),
        "max_depth": depth, "repeated_headers": len(repeated),
    }
    from eidos.registry.rules import evaluate_first

    tt = evaluate_first((rules.get("table_types") or {}).get("rules") or [], features) or {}
    table_type = tt.get("table_type", "other")
    texts = [sh.name] + [x["header"] or "" for x in cols] + [ri.description[:200] for ri in items[:300]]
    discipline, scores = _discipline(texts, rules)
    ambiguities = []
    for x in cols:
        if x["role"] == "dimension" and not x["header"]:
            ambiguities.append(f"column {x['column']} sits in the dimension run but has no header label "
                               f"(not a target until labelled)")
    if len([x for x in cols if x["role"] == "unit"]) > 1:
        ambiguities.append("several unit columns: " + ", ".join(
            f"{x['column']} ({x['stats']['unit_hits']} unit values)" for x in cols if x["role"] == "unit")
                           + f"; unit source {unit_col}")
    flagged_unitless = [ri.row for ri in infos if "numbered_without_unit" in ri.flags]
    if flagged_unitless:
        ambiguities.append(f"{len(flagged_unitless)} numbered rows without a unit are not items "
                           f"(e.g. rows {flagged_unitless[:5]}); set hierarchy.include_unitless_items to include")
    errors = sh.error_cells()
    hierarchy = {"mode": "both" if any(ri.serial for ri in infos) else "heading_rows",
                 "include_unitless_items": layout.include_unitless_effective,
                 "numbering_flat": numbered_flat, "max_depth": depth}
    # columns that only repeat a neighbour's merged header and hold nothing are omitted (counted)
    omitted = [x["column"] for x in cols if x["role"] == "ignore" and x.get("_inherited_header")
               and x["stats"]["non_empty"] == 0]
    columns_out = [{k: v for k, v in x.items() if not k.startswith("_")} for x in cols if x["column"] not in omitted]
    sig_src = [[x["column"], (x["header"] or "").lower()] for x in cols if x["header"]]
    return {
        "sheet_name": sh.name, "dims": sh.dims, "max_row": sh.max_row, "max_col": sh.max_col,
        "merged_count": len(sh.merged), "formula_count": sh.formula_count, "error_cells": errors[:50],
        "header_rows": band["header_rows"], "primary_header_row": band["primary"],
        "group_header_rows": band["group_rows"], "numbering_row": band["numbering_row"],
        "data_start_row": band["data_start"], "data_end_row": data_end, "repeated_header_rows": repeated,
        "page_furniture_rows": [ri.row for ri in infos if "page_furniture" in ri.flags],
        "header_signature": hashlib.sha256(json.dumps([sh.name.lower(), sig_src]).encode()).hexdigest(),
        "columns": columns_out, "merged_columns_omitted": omitted,
        "serial_column": col_letter(layout.serial_col) if layout.serial_col else None,
        "description_columns": [col_letter(c) for c in layout.desc_cols], "unit_source": unit_col,
        "unit_from_header": unit_from_header,
        "row_counts": counts, "rows_by_type": rows_by_type, "item_rows": len(items),
        "unit_rows": sum(1 for ri in items if ri.unit_raw),
        "hierarchy": hierarchy, "features": features, "table_type": table_type, "table_type_rule": tt.get("_rule"),
        "discipline": discipline, "discipline_scores": scores,
        "existing_values": {"count": len(existing), "cells": existing[:200]},
        "target_cells": target_cells, "covered_target_cells": covered,
        "sample_rows": _sample_rows(sh, infos, layout, sample_rows),
        "roles_summary": {r: roles.count(r) for r in sorted(set(roles))},
        "ambiguities": ambiguities,
    }


def build_profile(snap: WorkbookSnapshot, *, workbook_name: str = "", workbook_id: str | None = None,
                  sample_rows: int | None = None) -> dict:
    """Deterministic profile of a parsed workbook (pure; no DB writes)."""
    rules = profiling_rules()
    n = int(sample_rows if sample_rows is not None else copilot_settings().get("sample_rows_for_llm", 25))
    sheets = [profile_sheet(sh, rules, sample_rows=n) for sh in snap.sheets]
    sig = hashlib.sha256(json.dumps([s["header_signature"] for s in sheets]).encode()).hexdigest()
    disc = {}
    for s in sheets:
        for k, v in (s.get("discipline_scores") or {}).items():
            disc[k] = disc.get(k, 0) + v
    best = max(disc, key=disc.get, default=None)
    return {"workbook_id": workbook_id, "workbook_name": workbook_name, "header_signature": sig,
            "discipline": best if best and disc[best] >= int((rules.get("disciplines") or {}).get("min_score", 3))
            else None, "sheets": sheets}


def llm_view(profile: dict) -> dict:
    """The compact profile the schema agent sees (no row lists, no full existing-cell dumps)."""
    out = {"workbook_name": profile.get("workbook_name"), "discipline_hint": profile.get("discipline"),
           "sheets": []}
    for s in profile.get("sheets") or []:
        out["sheets"].append({
            "sheet_name": s["sheet_name"], "dims": s["dims"], "header_rows": s["header_rows"],
            "numbering_row": s["numbering_row"], "data_start_row": s["data_start_row"],
            "data_end_row": s["data_end_row"], "repeated_header_rows": s["repeated_header_rows"],
            "row_counts": s["row_counts"], "unit_source_guess": s["unit_source"],
            "unit_from_header": s.get("unit_from_header"), "table_type_guess": s["table_type"],
            "hierarchy": s["hierarchy"], "existing_values": s["existing_values"]["count"],
            "existing_examples": s["existing_values"]["cells"][:5], "error_cells": s["error_cells"][:5],
            "columns": [{"column": c["column"], "header": c["header"], "header_cells": c["header_cells"],
                         "stats": {k: v for k, v in c["stats"].items() if v},
                         "deterministic_guess": {k: c[k] for k in ("role", "attribute", "dimension_kind",
                                                                   "dimension_label", "target") if c.get(k)}}
                        for c in s["columns"]],
            "sample_rows": s["sample_rows"], "ambiguities": s["ambiguities"]})
    return out


# ---------------------------------------------------------------------------------------------- DB entry point
def profile_workbook(workbook_id, *, s=None, actor: str = "system", request=None):
    """Profile a stored workbook deterministically; writes WorkbookProfile(kind="profile") and returns it."""
    from sqlalchemy import func, select

    from eidos.audit import record
    from eidos.copilot.workbook.parser import load_snapshot
    from eidos.db.models import Workbook, WorkbookProfile
    from eidos.db.session import session_scope

    def _do(sess):
        wb = sess.get(Workbook, workbook_id)
        if wb is None:
            raise LookupError(f"workbook not found: {workbook_id}")
        body = build_profile(load_snapshot(wb), workbook_name=wb.filename, workbook_id=str(wb.id))
        ver = (sess.scalar(select(func.max(WorkbookProfile.version)).where(
            WorkbookProfile.workbook_id == wb.id, WorkbookProfile.kind == "profile")) or 0) + 1
        row = WorkbookProfile(workbook_id=wb.id, version=ver, kind="profile", status="draft", body=body,
                              header_signature=body["header_signature"])
        sess.add(row)
        if wb.status in ("uploaded", "failed", "profiled"):
            wb.status = "profiled"
        sess.flush()
        record(sess, "copilot.workbook.profile", "copilot_workbook", wb.id,
               f"Profiled workbook “{wb.filename}” ({len(body['sheets'])} sheets)",
               {"profile_id": str(row.id), "version": ver, "items": {x["sheet_name"]: x["item_rows"]
                                                                     for x in body["sheets"]}},
               request=request, actor=actor)
        return row

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def rows_as_dicts(infos: list[RowInfo]) -> list[dict]:
    return [asdict(i) for i in infos]


__all__ = [
    "ROW_TYPES",
    "Layout",
    "RowInfo",
    "build_profile",
    "classify_rows",
    "col_index",
    "col_letter",
    "detect_header_band",
    "existing_value",
    "furniture_texts",
    "infer_columns",
    "llm_view",
    "numbering_of",
    "own_cell",
    "profile_sheet",
    "profile_workbook",
    "profiling_rules",
    "rows_as_dicts",
]
