"""Workbook viewer data (package P): sheet list and cell windows of the ORIGINAL workbook with the Copilot overlay.
Contract: docs/COPILOT_VIEWER_CONTRACTS.md (GET /workbooks/{id}/sheets, GET .../sheets/{sheet}/cells).

The stored original is loaded with openpyxl once per sha256 (formulas + cached values, LRU of
`workbook_cache_size` workbooks); per sheet the layout (column widths / row heights in px, hidden rows and
columns, merges, freeze pane) is prepared once and cell windows are cut from it on demand. Styles are translated
to CSS-ready values and cached per style id:

- widths: Excel character units -> px with the Calibri-11 maximum digit width (7 px):
  px = trunc(((256 * width + trunc(128 / 7)) / 256) * 7); the default column is 64 px;
- heights: points -> px (x 96 / 72); the default row is the sheet's default height (15 pt = 20 px);
- colours: ARGB, the indexed palette (the workbook's own when it has one) and theme colours (the workbook's theme
  part, Office defaults otherwise) with the tint applied in HLS like Excel; anything else is null;
- display text: the cached value formatted with the cell's number format (W's `parser.format_display`);
  a Copilot cell shows its current value (the engineer's edit wins) formatted the same way.
"""

from __future__ import annotations

import colorsys
import datetime as dt
import hashlib
import io
import logging
import math
import threading
import uuid
import warnings
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string

from eidos.copilot.answers import AnswerInvalid, AnswerNotFound
from eidos.copilot.workbook.parser import ERROR_VALUES, format_display

log = logging.getLogger("eidos.copilot.viewer")

MDW = 7  # maximum digit width of the default font (Calibri 11) in px
DEFAULT_COL_PX = 64
DEFAULT_ROW_PT = 15.0
OFFICE_THEME = ["FFFFFF", "000000", "E7E6E6", "44546A", "4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5",
                "70AD47", "0563C1", "954F72"]  # Excel theme index order (lt1, dk1, lt2, dk2, accent1..6, hlink, fol)
_BORDER_CSS = {"thin": "1px solid", "hair": "1px solid", "medium": "2px solid", "thick": "3px solid",
               "dashed": "1px dashed", "mediumDashed": "2px dashed", "dotted": "1px dotted", "double": "3px double",
               "dashDot": "1px dashed", "mediumDashDot": "2px dashed", "dashDotDot": "1px dotted",
               "mediumDashDotDot": "2px dotted", "slantDashDot": "2px dashed"}
_HALIGN = {"left": "left", "center": "center", "centerContinuous": "center", "distributed": "center",
           "right": "right", "justify": "left", "fill": "left"}
_VALIGN = {"top": "top", "center": "center", "bottom": "bottom", "justify": "top", "distributed": "center"}


def width_px(width: float | None) -> int:
    if width is None or width <= 0:
        return DEFAULT_COL_PX
    return int(((256 * width + int(128 / MDW)) / 256) * MDW)


def height_px(points: float | None) -> int:
    return round((points if points and points > 0 else DEFAULT_ROW_PT) * 96 / 72)


# ---------------------------------------------------------------------------------------------- colours
def _theme_colors(theme_xml: bytes | None) -> list[str]:
    if not theme_xml:
        return list(OFFICE_THEME)
    try:
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        root = ET.fromstring(theme_xml)
        scheme = root.find("a:themeElements/a:clrScheme", ns)
        if scheme is None:
            return list(OFFICE_THEME)
        order = ["dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
                 "hlink", "folHlink"]
        vals = []
        for i, name in enumerate(order):
            el = scheme.find(f"a:{name}", ns)
            val = None
            if el is not None:
                srgb = el.find("a:srgbClr", ns)
                sysc = el.find("a:sysClr", ns)
                if srgb is not None:
                    val = srgb.get("val")
                elif sysc is not None:
                    val = sysc.get("lastClr")
            vals.append((val or OFFICE_THEME[[1, 0, 3, 2, 4, 5, 6, 7, 8, 9, 10, 11][i]]).upper())
        vals[0], vals[1], vals[2], vals[3] = vals[1], vals[0], vals[3], vals[2]  # Excel index: lt1, dk1, lt2, dk2
        return vals
    except ET.ParseError:
        return list(OFFICE_THEME)


def _tint(hex6: str, tint: float) -> str:
    if not tint:
        return hex6
    r, g, b = (int(hex6[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    lum = lum * (1 + tint) if tint < 0 else lum * (1 - tint) + tint
    r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, lum)), s)
    return "".join(f"{round(x * 255):02X}" for x in (r, g, b))


# ---------------------------------------------------------------------------------------------- loaded workbook
@dataclass
class SheetLayout:
    name: str
    index: int
    max_row: int
    max_col: int
    hidden: bool
    freeze: str | None
    col_px: dict[int, int] = field(default_factory=dict)
    col_hidden: set[int] = field(default_factory=set)
    default_col_px: int = DEFAULT_COL_PX
    row_px: dict[int, int] = field(default_factory=dict)
    row_hidden: set[int] = field(default_factory=set)
    default_row_px: int = 20
    merges: list[tuple[int, int, int, int, str]] = field(default_factory=list)


@dataclass
class LoadedWorkbook:
    sha: str
    wf: Any  # openpyxl, formulas
    wv: Any  # openpyxl, cached values
    theme: list[str]
    palette: list[str]
    styles: dict = field(default_factory=dict)
    layouts: dict[str, SheetLayout] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    # -------------------------------------------------------------------- colours / styles
    def color(self, c, *, auto_none: bool = True) -> str | None:
        if c is None:
            return None
        try:
            t = getattr(c, "type", None)
            if t == "rgb":
                v = str(c.rgb or "")
                if len(v) == 8:
                    return "#" + v[2:].upper()
                if len(v) == 6:
                    return "#" + v.upper()
                return None
            if t == "indexed":
                i = int(c.indexed)
                if i in (64, 65) and auto_none:  # system foreground / background = automatic
                    return None
                if 0 <= i < len(self.palette):
                    v = str(self.palette[i])
                    return "#" + (v[2:] if len(v) == 8 else v).upper()
                return None
            if t == "theme":
                i = int(c.theme)
                if 0 <= i < len(self.theme):
                    return "#" + _tint(self.theme[i], float(c.tint or 0.0))
        except (TypeError, ValueError, AttributeError):
            return None
        return None

    def style(self, cell) -> dict:
        key = tuple(cell._style) if getattr(cell, "_style", None) is not None else None
        if key is not None and key in self.styles:
            return self.styles[key]
        st: dict[str, Any] = {}
        f = cell.font
        if f is not None:
            if f.b:
                st["b"] = True
            if f.i:
                st["i"] = True
            if f.u and f.u != "none":
                st["u"] = True
            if f.strike:
                st["s"] = True
            fg = self.color(f.color)
            if fg and fg != "#000000":
                st["fg"] = fg
            if f.sz and float(f.sz) != 11.0:
                st["sz"] = float(f.sz)
        fill = cell.fill
        if fill is not None:
            if getattr(fill, "fill_type", None) not in (None, "none"):
                bg = self.color(fill.fgColor) or (self.color(fill.bgColor) if fill.fill_type != "solid" else None)
                if bg:
                    st["bg"] = bg
            elif getattr(fill, "stop", None):  # gradient: first stop
                bg = self.color(fill.stop[0].color)
                if bg:
                    st["bg"] = bg
        al = cell.alignment
        if al is not None:
            if al.horizontal in _HALIGN:
                st["ha"] = _HALIGN[al.horizontal]
            if al.vertical in _VALIGN and al.vertical != "bottom":
                st["va"] = _VALIGN[al.vertical]
            if al.wrap_text:
                st["wrap"] = True
            if al.indent:
                st["indent"] = int(al.indent)
            if al.text_rotation:
                st["rot"] = int(al.text_rotation)
        bd = cell.border
        if bd is not None:
            out = {}
            for k, side in (("t", bd.top), ("r", bd.right), ("b", bd.bottom), ("l", bd.left)):
                if side is not None and side.style:
                    css = _BORDER_CSS.get(side.style, "1px solid")
                    out[k] = f"{css} {self.color(side.color, auto_none=True) or '#000000'}"
            if out:
                st["bd"] = out
        if key is not None:
            self.styles[key] = st
        return st

    # -------------------------------------------------------------------- layout
    def layout(self, sheet: str) -> SheetLayout:
        lay = self.layouts.get(sheet)
        if lay is not None:
            return lay
        if sheet not in self.wf.sheetnames:
            raise AnswerNotFound(f"sheet not found: {sheet!r}")
        ws = self.wf[sheet]
        fmt = ws.sheet_format
        lay = SheetLayout(name=sheet, index=self.wf.sheetnames.index(sheet), max_row=ws.max_row or 0,
                          max_col=ws.max_column or 0, hidden=(ws.sheet_state or "visible") != "visible",
                          freeze=ws.freeze_panes if isinstance(ws.freeze_panes, str) else None)
        if fmt is not None and fmt.defaultColWidth:
            lay.default_col_px = width_px(float(fmt.defaultColWidth))
        if fmt is not None and fmt.defaultRowHeight:
            lay.default_row_px = height_px(float(fmt.defaultRowHeight))
        for key, d in ws.column_dimensions.items():
            lo = d.min or column_index_from_string(key)
            hi = d.max or lo
            hi = min(hi, max(lo, lay.max_col + 64, 256))  # a dimension spanning to XFD is not expanded
            for c in range(lo, hi + 1):
                if d.width:
                    lay.col_px[c] = width_px(float(d.width))
                if d.hidden:
                    lay.col_hidden.add(c)
        for r, d in ws.row_dimensions.items():
            if d.ht:
                lay.row_px[r] = height_px(float(d.ht))
            if d.hidden:
                lay.row_hidden.add(r)
        for mr in ws.merged_cells.ranges:
            lay.merges.append((mr.min_row, mr.min_col, mr.max_row, mr.max_col, str(mr)))
            lay.max_row = max(lay.max_row, mr.max_row)
            lay.max_col = max(lay.max_col, mr.max_col)
        self.layouts[sheet] = lay
        return lay


_CACHE: OrderedDict[str, LoadedWorkbook] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_LOAD_LOCKS: dict[str, threading.Lock] = {}


def cache_size() -> int:
    try:
        from eidos.copilot.provenance import viewer_config

        return max(1, int(viewer_config().get("workbook_cache_size") or 3))
    except Exception:  # noqa: BLE001
        return 3


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _workbook_row(ref):
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    try:
        wid = ref if isinstance(ref, uuid.UUID) else uuid.UUID(str(ref))
    except (ValueError, TypeError):
        raise AnswerInvalid(f"invalid workbook id: {ref!r}") from None
    with session_scope() as s:
        wb = s.get(Workbook, wid)
        if wb is None:
            raise AnswerNotFound("workbook not found")
        s.expunge(wb)
        return wb


def source(workbook) -> tuple[str, Any]:
    """(sha256, loader) for a Workbook row, a workbook id, a path or bytes. The loader returns the bytes."""
    if isinstance(workbook, (bytes, bytearray)):
        data = bytes(workbook)
        return hashlib.sha256(data).hexdigest(), lambda: data
    if isinstance(workbook, Path):
        data = workbook.read_bytes()
        return hashlib.sha256(data).hexdigest(), lambda: data
    if isinstance(workbook, (str, uuid.UUID)):
        workbook = _workbook_row(workbook)
    uri = workbook.storage_uri

    def read() -> bytes:
        try:
            from eidos.storage import get_storage

            return get_storage().get_bytes(uri)
        except Exception:  # noqa: BLE001 - a plain path
            from eidos.copilot.writeback import original_path

            return Path(original_path(workbook)).read_bytes()

    if workbook.sha256:
        return workbook.sha256, read
    data = read()
    return hashlib.sha256(data).hexdigest(), lambda: data


def _load(data: bytes, data_only: bool):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_workbook(io.BytesIO(data), data_only=data_only, keep_links=False)


def loaded(workbook) -> LoadedWorkbook:
    """The parsed original (formulas + cached values), cached per sha256."""
    sha, read = source(workbook)
    with _CACHE_LOCK:
        hit = _CACHE.get(sha)
        if hit is not None:
            _CACHE.move_to_end(sha)
            return hit
        lock = _LOAD_LOCKS.setdefault(sha, threading.Lock())
    with lock:
        with _CACHE_LOCK:
            hit = _CACHE.get(sha)
            if hit is not None:
                return hit
        data = read()
        wf = _load(data, False)
        wv = _load(data, True)
        theme = _theme_colors(getattr(wf, "loaded_theme", None))
        from openpyxl.styles.colors import COLOR_INDEX

        palette = list(getattr(wf, "_colors", None) or COLOR_INDEX)
        lw = LoadedWorkbook(sha=sha, wf=wf, wv=wv, theme=theme, palette=palette)
        with _CACHE_LOCK:
            _CACHE[sha] = lw
            while len(_CACHE) > cache_size():
                _CACHE.popitem(last=False)
            _LOAD_LOCKS.pop(sha, None)
        return lw


# ---------------------------------------------------------------------------------------------- cells
def _formula(v) -> str | None:
    if isinstance(v, str) and v.startswith("="):
        return v
    t = getattr(v, "text", None)
    if isinstance(t, str):
        return t if t.startswith("=") else "=" + t
    return None


def _json_value(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _kind(v, formula: str | None) -> str:
    if v is None:
        return "f" if formula else "s"
    if isinstance(v, bool):
        return "b"
    if isinstance(v, (int, float, dt.datetime, dt.date, dt.time)):
        return "n"
    if isinstance(v, str) and v.strip() in ERROR_VALUES:
        return "e"
    return "s"


def cell_payload(lw: LoadedWorkbook, sheet: str, r: int, c: int) -> dict | None:
    """One display cell (None for an empty unstyled or merge-covered cell)."""
    ws = lw.wf[sheet]
    cell = ws._cells.get((r, c))
    if cell is None or type(cell).__name__ == "MergedCell":
        return None
    raw = cell.value
    f = _formula(raw)
    v = lw.wv[sheet]._cells.get((r, c)).value if f and (r, c) in lw.wv[sheet]._cells else (None if f else raw)
    st = lw.style(cell)
    if v is None and not f and not (st.get("bg") or st.get("bd")):
        return None
    k = _kind(v, f)
    out: dict[str, Any] = {"r": r, "c": c, "a": f"{get_column_letter(c)}{r}",
                           "t": v.strip() if k == "e" else format_display(v, cell.number_format),
                           "v": _json_value(v), "k": k}
    if f:
        out["f"] = f
    if st:
        out["st"] = st
    return out


def original_cell(workbook, sheet: str, address: str) -> dict | None:
    """{value (cached), formula, text} of one cell of the original; None when the sheet does not exist."""
    lw = loaded(workbook)
    if sheet not in lw.wf.sheetnames:
        return None
    try:
        col, row = coordinate_from_string(str(address).replace("$", "").upper())
    except ValueError:
        return None
    p = cell_payload(lw, sheet, row, column_index_from_string(col))
    if p is None:
        return {"value": None, "formula": None, "text": ""}
    return {"value": p.get("v"), "formula": p.get("f"), "text": p.get("t") or ""}


def _wb_id(workbook_id) -> uuid.UUID:
    try:
        return workbook_id if isinstance(workbook_id, uuid.UUID) else uuid.UUID(str(workbook_id))
    except (ValueError, TypeError):
        raise AnswerInvalid(f"invalid workbook id: {workbook_id!r}") from None


def sheets(workbook_id) -> list[dict]:
    """GET /workbooks/{id}/sheets."""
    from eidos.copilot import provenance

    wb = _workbook_row(_wb_id(workbook_id))
    lw = loaded(wb)
    stats = provenance.sheet_stats(wb.id)
    spec_stats = spec_status_stats(wb.id)
    out = []
    for name in lw.wf.sheetnames:
        lay = lw.layout(name)
        st = stats.get(name) or {"filled_cells": 0, "needs_review": 0, "by_status": {}}
        st = {**st, "by_spec_status": spec_stats.get(name) or {}}
        out.append({"name": name, "index": lay.index, "max_row": lay.max_row, "max_col": lay.max_col,
                    "hidden": lay.hidden, "freeze": lay.freeze, **st})
    return out


def spec_status_stats(workbook_id) -> dict[str, dict]:
    """{sheet: {SPEC_STATUS: n}} over the Copilot cells (spec status computed live from each cell's answer and
    requirement, eidos.copilot.status)."""
    from eidos.copilot import provenance
    from eidos.db.session import session_scope

    out: dict[str, dict] = {}
    try:
        with session_scope() as s:
            for key, st in provenance.spec_statuses(s, provenance.rows_for(s, workbook_id)).items():
                d = out.setdefault(key.split("!", 1)[0], {})
                d[st] = d.get(st, 0) + 1
    except Exception:  # the sheet list never fails because of it
        log.debug("spec status stats unavailable", exc_info=True)
    return out


def cells(workbook_id, sheet: str, r0: int = 1, r1: int | None = None, c0: int = 1, c1: int | None = None) -> dict:
    """GET /workbooks/{id}/sheets/{sheet}/cells: one clamped window of display cells + layout + overlay."""
    from eidos.copilot import provenance
    from eidos.db.session import session_scope

    cfg = provenance.viewer_config()
    page = cfg.get("page_size") or {}
    max_cells = max(1, int(cfg.get("max_window_cells") or 20000))
    wb = _workbook_row(_wb_id(workbook_id))
    lw = loaded(wb)
    with lw.lock:
        lay = lw.layout(sheet)
    with session_scope() as s:
        prov = provenance.rows_for(s, wb.id, sheet)
        overlay_rows = [(r, provenance.overlay_entry(r)) for r in prov]
        spec_by_addr = {k.split("!", 1)[1]: v for k, v in provenance.spec_statuses(s, prov).items()}
        recheck_cells = _recheck_cells(provenance.rows_for(s, wb.id), sheet)
    prov_rc = {}
    for _row, ov in overlay_rows:
        col, rn = coordinate_from_string(ov["a"])
        prov_rc[(rn, column_index_from_string(col))] = ov
    max_row = max([lay.max_row, *(rc[0] for rc in prov_rc)])
    max_col = max([lay.max_col, *(rc[1] for rc in prov_rc)])
    r0 = max(1, int(r0 or 1))
    c0 = max(1, int(c0 or 1))
    r1 = int(r1) if r1 else r0 + int(page.get("rows") or 200) - 1
    c1 = int(c1) if c1 else c0 + int(page.get("cols") or 80) - 1
    r1 = max(r0, min(r1, max_row))
    c1 = max(c0, min(c1, max_col))
    # cells: limited by CELL count (narrow full-height / full-width layout probes pass); rows / columns below
    # always cover the whole requested (sheet-clamped) range
    cr1, cc1 = r1, c1
    ncols = c1 - c0 + 1
    if (r1 - r0 + 1) * ncols > max_cells:
        if ncols > max_cells:
            cc1, cr1 = c0 + max_cells - 1, r0
        else:
            cr1 = r0 + max_cells // ncols - 1
    columns = [{"col": c, "letter": get_column_letter(c), "width_px": lay.col_px.get(c, lay.default_col_px),
                "hidden": c in lay.col_hidden} for c in range(c0, c1 + 1)]
    rows = [{"row": r, "height_px": lay.row_px.get(r, lay.default_row_px), "hidden": r in lay.row_hidden}
            for r in range(r0, r1 + 1)]
    merges = [{"ref": ref, "r0": a, "c0": b, "r1": c, "c1": d} for a, b, c, d, ref in lay.merges
              if a <= r1 and c >= r0 and b <= c1 and d >= c0]
    ws_cells = lw.wf[sheet]._cells
    with lw.lock:
        if (cr1 - r0 + 1) * (cc1 - c0 + 1) > len(ws_cells):  # sparse sheet: walk the stored cells
            coords = sorted(rc for rc in ws_cells if r0 <= rc[0] <= cr1 and c0 <= rc[1] <= cc1)
        else:
            coords = [(r, c) for r in range(r0, cr1 + 1) for c in range(c0, cc1 + 1) if (r, c) in ws_cells]
        by_rc = {}
        for r, c in coords:
            p = cell_payload(lw, sheet, r, c)
            if p is not None:
                by_rc[(r, c)] = p
        overlay = []
        spec_status = {}
        for (r, c), ov in sorted(prov_rc.items()):
            if not (r0 <= r <= cr1 and c0 <= c <= cc1):
                continue
            overlay.append(ov)
            if spec_by_addr.get(ov["a"]):
                spec_status[ov["a"]] = spec_by_addr[ov["a"]]
            val = (ov.get("value") or {}).get("value") if isinstance(ov.get("value"), dict) else None
            if val is None:
                continue
            cell = ws_cells.get((r, c))
            fmt = cell.number_format if cell is not None and type(cell).__name__ != "MergedCell" else "General"
            p = by_rc.get((r, c)) or {"r": r, "c": c, "a": ov["a"]}
            if cell is not None and type(cell).__name__ != "MergedCell" and "st" not in p:
                st = lw.style(cell)
                if st:
                    p["st"] = st
            p.update({"t": format_display(val, fmt), "v": _json_value(val), "k": _kind(val, None)})
            p.pop("f", None)
            by_rc[(r, c)] = p
    recheck = sorted((a for a, (r, c) in recheck_cells.items() if r0 <= r <= cr1 and c0 <= c <= cc1),
                     key=lambda a: recheck_cells[a])
    out_cells = [by_rc[k] for k in sorted(by_rc)]
    from eidos.copilot import spec_check

    try:  # the specification check's verdict per workbook row (row gutter markers in the viewer)
        spec_rows = spec_check.row_overlay(wb.id, sheet, r0, cr1)
    except Exception:  # the viewer never fails because of the spec check
        log.debug("spec check overlay unavailable", exc_info=True)
        spec_rows = []
    return {"sheet": sheet, "max_row": max_row, "max_col": max_col, "freeze": lay.freeze,
            "window": {"r0": r0, "r1": cr1, "c0": c0, "c1": cc1, "truncated": (cr1, cc1) != (r1, c1)},
            "columns": columns, "rows": rows, "merges": merges, "cells": out_cells, "overlay": overlay,
            "recheck": recheck, "spec_rows": spec_rows,
            # spec answer status (Part 10.3, ruleset copilot_status) per overlaid cell: {address: STATUS}
            "spec_status": spec_status}


def _recheck_cells(all_rows, sheet: str) -> dict[str, tuple[int, int]]:
    """Formula cells of `sheet` without their own provenance whose precedent was edited (from the stored
    dependents of edited Copilot cells)."""
    out: dict[str, tuple[int, int]] = {}
    for r in all_rows:
        for d in r.dependents or []:
            if d.get("sheet") != sheet or d.get("provenance_id") or not d.get("needs_recheck"):
                continue
            try:
                col, rn = coordinate_from_string(d["cell"])
                out[d["cell"]] = (rn, column_index_from_string(col))
            except (KeyError, ValueError):
                continue
    return out
