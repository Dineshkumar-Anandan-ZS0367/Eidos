"""Formula dependents of a workbook cell (package P): which formula cells reference it, directly or through other
formulas, on the same or other sheets. Parsed from the formulas of the ORIGINAL workbook (never the export).

    dependents_of(workbook, "General Civil", "D5")            # transitive by default
    -> [{"sheet": "General Civil", "cell": "G5", "formula": "=SUM(D5:F5)", "depth": 1, "via": "General Civil!D5"},
        {"sheet": "Summary", "cell": "B2", "formula": "='General Civil'!G5*2", "depth": 2, ...}]

References understood (regex over the formula text with string literals removed):
- single cells `A1`, absolute / mixed `$A$1`, `A$1`, `$A1`;
- ranges `A1:B9` (any of their corners absolute);
- sheet-qualified references `Sheet2!A1`, `'Bill of Qty'!A1:B9` (quotes and doubled '' inside the name).

Out of scope (documented, ignored): whole columns / rows (`A:A`, `1:1`), defined names, structured table
references, INDIRECT / OFFSET built from text, R1C1 notation and references into external workbooks
(`[1]Sheet!A1`). Function names that look like cells (LOG10, ATAN2) are not references (followed by "(").

The reverse index is built once per workbook (cached by sha256, LRU sized by `workbook_cache_size` of the
`copilot_viewer` ruleset). Ranges up to `_EXPAND_MAX` cells are expanded into the direct index; larger ranges are
kept as rectangles and tested per lookup.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from openpyxl.utils.cell import column_index_from_string, get_column_letter

log = logging.getLogger("eidos.copilot.dependents")

_EXPAND_MAX = 512
_MAX_COL = 16384
_MAX_ROW = 1048576
_STRING = re.compile(r'"(?:[^"]|"")*"')
_REF = re.compile(r"""
    (?<![A-Za-z0-9_.\]!$'"])                                   # not inside a name / number / external / string
    (?:(?P<sheet>'(?:[^']|'')+'|[A-Za-z_\\][A-Za-z0-9_.]*)!)?   # optional sheet ('quoted name' or Name)
    (?P<a>\$?[A-Za-z]{1,3}\$?[0-9]{1,7})                        # first cell
    (?::\$?(?P<b>[A-Za-z]{1,3}\$?[0-9]{1,7}))?                  # optional range end
    (?![A-Za-z0-9_(!.\[])                                       # not a function name / longer token
""", re.VERBOSE)
_CELL = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$")


def _rc(ref: str) -> tuple[int, int] | None:
    m = _CELL.match(ref)
    if not m:
        return None
    try:
        c = column_index_from_string(m.group(1).upper())
    except ValueError:
        return None
    r = int(m.group(2))
    if not (1 <= c <= _MAX_COL and 1 <= r <= _MAX_ROW):
        return None
    return r, c


def parse_refs(formula: str, own_sheet: str, sheet_names: list[str] | None = None) -> list[tuple[str, int, int, int, int]]:
    """References of one formula -> [(sheet, r0, c0, r1, c1)] (a single cell has r0 == r1, c0 == c1).
    Sheet names are matched case-insensitively against `sheet_names` (unknown / external sheets are dropped)."""
    if not formula:
        return []
    text = _STRING.sub('""', str(formula))
    lookup = {n.lower(): n for n in sheet_names} if sheet_names else None
    out = []
    for m in _REF.finditer(text):
        sheet = own_sheet
        raw = m.group("sheet")
        if raw:
            if raw.startswith("'"):
                raw = raw[1:-1].replace("''", "'")
            if "[" in raw or "]" in raw:  # external workbook
                continue
            if lookup is not None:
                if raw.lower() not in lookup:
                    continue
                sheet = lookup[raw.lower()]
            else:
                sheet = raw
        a = _rc(m.group("a"))
        if a is None:
            continue
        b = _rc(m.group("b")) if m.group("b") else a
        if b is None:
            continue
        r0, r1 = sorted((a[0], b[0]))
        c0, c1 = sorted((a[1], b[1]))
        out.append((sheet, r0, c0, r1, c1))
    return out


@dataclass
class DepIndex:
    direct: dict[tuple[str, int, int], set[tuple[str, str]]] = field(default_factory=dict)
    ranges: dict[str, list[tuple[int, int, int, int, tuple[str, str]]]] = field(default_factory=dict)
    formulas: dict[tuple[str, str], str] = field(default_factory=dict)

    def add(self, sheet: str, r0: int, c0: int, r1: int, c1: int, dep: tuple[str, str]) -> None:
        if (r1 - r0 + 1) * (c1 - c0 + 1) <= _EXPAND_MAX:
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    self.direct.setdefault((sheet, r, c), set()).add(dep)
        else:
            self.ranges.setdefault(sheet, []).append((r0, c0, r1, c1, dep))

    def users(self, sheet: str, r: int, c: int) -> set[tuple[str, str]]:
        out = set(self.direct.get((sheet, r, c), ()))
        for r0, c0, r1, c1, dep in self.ranges.get(sheet, ()):
            if r0 <= r <= r1 and c0 <= c <= c1:
                out.add(dep)
        return out


def _formula_of(cell) -> str | None:
    v = cell.value
    if isinstance(v, str) and v.startswith("="):
        return v
    t = getattr(v, "text", None)  # ArrayFormula
    if isinstance(t, str):
        return t if t.startswith("=") else "=" + t
    return None


def build_index(wb) -> DepIndex:
    """Reverse dependency index of an openpyxl workbook loaded with formulas (data_only=False)."""
    idx = DepIndex()
    names = list(wb.sheetnames)
    for ws in wb.worksheets:
        for (r, c), cell in ws._cells.items():
            f = _formula_of(cell)
            if not f:
                continue
            dep = (ws.title, f"{get_column_letter(c)}{r}")
            idx.formulas[dep] = f
            for sheet, r0, c0, r1, c1 in parse_refs(f, ws.title, names):
                idx.add(sheet, r0, c0, r1, c1, dep)
    return idx


_CACHE: OrderedDict[str, DepIndex] = OrderedDict()
_LOCK = threading.Lock()


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def index_for(workbook) -> DepIndex:
    """Cached reverse index of a workbook (Workbook row, id, path or bytes) by sha256."""
    from eidos.copilot import viewer

    lw = viewer.loaded(workbook)
    with _LOCK:
        hit = _CACHE.get(lw.sha)
        if hit is not None:
            _CACHE.move_to_end(lw.sha)
            return hit
    idx = build_index(lw.wf)
    with _LOCK:
        _CACHE[lw.sha] = idx
        while len(_CACHE) > viewer.cache_size():
            _CACHE.popitem(last=False)
    return idx


def dependents_of(workbook, sheet: str, cell: str, transitive: bool = True) -> list[dict]:
    """Formula cells that use `sheet!cell` (directly, or - transitive - through other formula cells)."""
    rc = _rc(str(cell).replace("$", "").upper())
    if rc is None:
        return []
    idx = index_for(workbook)
    start = (sheet, f"{get_column_letter(rc[1])}{rc[0]}")
    seen = {start}
    out: list[dict] = []
    queue = deque([(start, 0)])
    while queue:
        (s_name, coord), depth = queue.popleft()
        r, c = _rc(coord)
        for dep in sorted(idx.users(s_name, r, c)):
            if dep in seen:
                continue
            seen.add(dep)
            out.append({"sheet": dep[0], "cell": dep[1], "formula": idx.formulas.get(dep), "depth": depth + 1,
                        "via": f"{s_name}!{coord}"})
            if transitive:
                queue.append((dep, depth + 1))
    return out
