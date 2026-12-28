"""Full-fidelity workbook reader (openpyxl) and immutable original storage.

    snap = parse_workbook(path)                 # WorkbookSnapshot: every non-empty cell + merges + styles
    c = snap.sheet("General Civil").cell(63, 9) # Cell(value=430, formula="=94+75+102+82+77", text="430", ...)
    wb = store_workbook(upload_bytes, "CSA BOQ.xlsx")   # copies the bytes into storage (sha256), one DB row

The file is loaded twice: once for formulas (data_only=False) and once for the cached values Excel/LibreOffice
saved (data_only=True). Each cell keeps its raw value, formula, the text as displayed through its number format
(a serial 2.1 formatted "0.00" reads "2.10"), bold / indent hints and, inside a merged range, its anchor.
Nothing is ever written back to the original; callers write only to copies.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import re
import warnings
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

ERROR_VALUES = ("#REF!", "#DIV/0!", "#N/A", "#VALUE!", "#NAME?", "#NUM!", "#NULL!", "#SPILL!", "#CALC!")


# ---------------------------------------------------------------------------------------------- display text
def _sections(fmt: str) -> list[str]:
    parts, buf, quoted = [], "", False
    for ch in fmt:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    parts.append(buf)
    return parts


def _general(v: float) -> str:
    if isinstance(v, int) or float(v).is_integer():
        return str(int(v))
    s = f"{v:.10g}"
    return s if "e" not in s else f"{v:.6E}"


def format_display(value: Any, number_format: str | None) -> str:
    """The text a spreadsheet shows for `value` under `number_format` (the subset BOQ sheets use: General,
    fixed decimals, thousands separators, percent, fractions, scientific, text). Unknown parts are ignored."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return value
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat(sep=" ")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if not isinstance(value, (int, float)):
        return str(value)
    fmt = (number_format or "General").strip()
    if fmt in ("General", "@", ""):
        return _general(value)
    parts = _sections(fmt)
    explicit_neg = value < 0 and len(parts) > 1 and parts[1].strip() != ""
    if explicit_neg:
        sec = parts[1]
    elif value == 0 and len(parts) > 2 and parts[2].strip():
        sec = parts[2]
    else:
        sec = parts[0]
    literal = "".join(re.findall(r'"([^"]*)"', sec))
    clean = re.sub(r'"[^"]*"', "", sec)
    clean = re.sub(r"\\.", "", clean)
    clean = re.sub(r"[_*].", "", clean)
    clean = re.sub(r"\[[^\]]*\]", "", clean).strip()
    parens = explicit_neg and "(" in clean and ")" in clean
    clean = clean.replace("(", "").replace(")", "").replace("-", "").strip()
    v = abs(float(value))
    if not clean or clean.lower() == "general" or clean == "@":
        out = _general(v)
    elif "/" in clean and "?" in clean:  # fractions: "# ?/?", "# ??/??"
        den_digits = len(re.search(r"/\s*([?#0]+|\d+)", clean).group(1)) if re.search(r"/\s*([?#0]+|\d+)",
                                                                                         clean) else 1
        fixed = re.search(r"/\s*(\d+)", clean)
        fr = Fraction(v).limit_denominator(int(fixed.group(1)) if fixed else 10 ** den_digits - 1)
        whole, rem = divmod(fr.numerator, fr.denominator)
        if rem == 0:
            out = str(whole)
        else:
            out = (f"{whole} " if whole else "") + f"{rem}/{fr.denominator}"
    elif re.search(r"E[+-]", clean, re.IGNORECASE):
        m = re.search(r"\.([0#]+)E", clean, re.IGNORECASE)
        out = f"{v:.{len(m.group(1)) if m else 0}E}"
    else:
        pct = "%" in clean
        if pct:
            v *= 100
        num = re.search(r"[#0?][#0,?]*(?:\.[#0?]+)?|\.[#0?]+", clean.replace(" ", ""))
        pattern = num.group(0) if num else ""
        dec = len(pattern.split(".", 1)[1]) if "." in pattern else 0
        thousands = "," in pattern.split(".", 1)[0]
        out = f"{v:,.{dec}f}" if thousands else f"{v:.{dec}f}"
        if "." in pattern and set(pattern.split(".", 1)[1]) <= {"#"}:
            out = out.rstrip("0").rstrip(".")
        if pct:
            out += "%"
    if literal.strip() and not set(literal.strip()) <= {"-"}:
        out += literal
    if value < 0 and out.strip("0.,% ") != "":
        out = f"({out})" if parens else "-" + out
    return out


# ---------------------------------------------------------------------------------------------- cell model
@dataclass(slots=True)
class Cell:
    row: int
    col: int
    coord: str
    value: Any = None  # literal, or the cached result of a formula (None when never calculated)
    formula: str | None = None
    text: str = ""  # displayed text
    number_format: str = "General"
    bold: bool = False
    indent: int = 0
    error: str | None = None  # "#REF!" ...

    @property
    def is_empty(self) -> bool:
        return self.formula is None and (self.value is None or (isinstance(self.value, str) and not self.value.strip()))

    @property
    def is_numeric(self) -> bool:
        return isinstance(self.value, (int, float)) and not isinstance(self.value, bool)


@dataclass
class SheetSnapshot:
    name: str
    max_row: int
    max_col: int
    dims: str
    merged: list[str] = field(default_factory=list)
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)
    merge_map: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)  # covered -> anchor
    hidden_rows: list[int] = field(default_factory=list)
    hidden_cols: list[str] = field(default_factory=list)
    _rows: dict[int, list[Cell]] | None = field(default=None, repr=False)

    def cell(self, row: int, col: int) -> Cell | None:
        return self.cells.get((row, col))

    def anchor(self, row: int, col: int) -> tuple[int, int]:
        return self.merge_map.get((row, col), (row, col))

    def is_merge_child(self, row: int, col: int) -> bool:
        a = self.merge_map.get((row, col))
        return a is not None and a != (row, col)

    def resolved(self, row: int, col: int) -> Cell | None:
        """The cell itself, or the anchor of the merged range covering it."""
        return self.cells.get(self.anchor(row, col))

    def text(self, row: int, col: int, *, resolve: bool = False) -> str:
        c = self.resolved(row, col) if resolve else self.cells.get((row, col))
        return (c.text if c else "").strip()

    def row_cells(self, row: int) -> list[Cell]:
        """Non-empty cells of a row (merge anchors only), left to right."""
        if self._rows is None:
            idx: dict[int, list[Cell]] = {}
            for (r, _), c in sorted(self.cells.items()):
                idx.setdefault(r, []).append(c)
            self._rows = idx
        return self._rows.get(row, [])

    def merge_rows(self, row: int, col: int) -> range:
        """Rows spanned by the merged range covering (row, col) (just `row` when not merged)."""
        a = self.merge_map.get((row, col))
        if a is None:
            return range(row, row + 1)
        last = row
        while self.merge_map.get((last + 1, col)) == a:
            last += 1
        return range(a[0], last + 1)

    @property
    def formula_count(self) -> int:
        return sum(1 for c in self.cells.values() if c.formula)

    def error_cells(self) -> list[dict]:
        return [{"cell": c.coord, "error": c.error, "formula": c.formula}
                for c in sorted(self.cells.values(), key=lambda x: (x.row, x.col)) if c.error]

    def summary(self) -> dict:
        return {"name": self.name, "dims": self.dims, "max_row": self.max_row, "max_col": self.max_col,
                "merged": len(self.merged), "formulas": self.formula_count, "errors": len(self.error_cells()),
                "cells": len(self.cells)}


@dataclass
class WorkbookSnapshot:
    sheets: list[SheetSnapshot]

    def sheet(self, name: str) -> SheetSnapshot:
        for s in self.sheets:
            if s.name == name:
                return s
        raise KeyError(f"sheet not found: {name!r}")

    @property
    def sheet_names(self) -> list[str]:
        return [s.name for s in self.sheets]

    def summary(self) -> list[dict]:
        return [s.summary() for s in self.sheets]


def _formula_text(v: Any) -> str | None:
    if isinstance(v, str) and v.startswith("="):
        return v
    t = getattr(v, "text", None)  # ArrayFormula / DataTableFormula
    if isinstance(t, str):
        return t if t.startswith("=") else "=" + t
    return None


def _load(src, data_only: bool):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if isinstance(src, (bytes, bytearray)):
            return load_workbook(io.BytesIO(src), data_only=data_only)
        return load_workbook(str(src), data_only=data_only)


def parse_workbook(src: str | Path | bytes) -> WorkbookSnapshot:
    """Parse an .xlsx (path or bytes) into a WorkbookSnapshot. Read-only: the source is never saved."""
    if isinstance(src, (str, Path)):
        src = Path(src).read_bytes()  # one read; both loads work from memory (the original is never opened rw)
    wf = _load(src, data_only=False)
    wv = _load(src, data_only=True)
    sheets: list[SheetSnapshot] = []
    for ws in wf.worksheets:
        wsv = wv[ws.title]
        snap = SheetSnapshot(name=ws.title, max_row=ws.max_row or 0, max_col=ws.max_column or 0,
                             dims=ws.dimensions or "")
        for mr in ws.merged_cells.ranges:
            snap.merged.append(str(mr))
            for r in range(mr.min_row, mr.max_row + 1):
                for c in range(mr.min_col, mr.max_col + 1):
                    snap.merge_map[(r, c)] = (mr.min_row, mr.min_col)
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if v is None or type(c).__name__ == "MergedCell":
                    continue
                f = _formula_text(v)
                cached = wsv.cell(row=c.row, column=c.column).value if f else v
                err = None
                if isinstance(cached, str) and cached.strip() in ERROR_VALUES:
                    err = cached.strip()
                elif c.data_type == "e" and isinstance(v, str):
                    err = v
                elif f and "#REF!" in f:
                    err = "#REF!"
                fmt = c.number_format or "General"
                font, al = c.font, c.alignment
                snap.cells[(c.row, c.column)] = Cell(
                    row=c.row, col=c.column, coord=f"{get_column_letter(c.column)}{c.row}", value=cached,
                    formula=f, text=err or format_display(cached, fmt), number_format=fmt,
                    bold=bool(font and font.b), indent=int((al.indent if al else 0) or 0), error=err)
        snap.hidden_rows = sorted(r for r, d in ws.row_dimensions.items() if d.hidden)
        snap.hidden_cols = sorted(k for k, d in ws.column_dimensions.items() if d.hidden)
        sheets.append(snap)
    wf.close()
    wv.close()
    return WorkbookSnapshot(sheets)


# ---------------------------------------------------------------------------------------------- storage
def _bytes_of(path_or_bytes) -> bytes:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        return bytes(path_or_bytes)
    if hasattr(path_or_bytes, "read"):
        return path_or_bytes.read()
    return Path(path_or_bytes).read_bytes()


def store_workbook(path_or_bytes, filename: str, *, project_id=None, s=None, actor: str = "user", request=None):
    """Copy an uploaded .xlsx into storage (key by sha256, never overwritten) and record a `Workbook` row with a
    sheets summary. The same bytes uploaded again return the existing row. Raises ValueError for a file that is
    not a readable .xlsx workbook."""
    from sqlalchemy import select

    from eidos.audit import record
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope
    from eidos.storage import get_storage

    data = _bytes_of(path_or_bytes)
    name = Path(str(filename or "workbook.xlsx")).name
    if not name.lower().endswith((".xlsx", ".xlsm")):
        raise ValueError(f"not an .xlsx workbook: {name}")
    try:
        snap = parse_workbook(data)
    except Exception as e:  # noqa: BLE001 - any openpyxl failure means "not a workbook we can read"
        raise ValueError(f"cannot read workbook {name}: {type(e).__name__}: {e}") from None
    sha = hashlib.sha256(data).hexdigest()

    def _do(sess):
        row = sess.scalar(select(Workbook).where(Workbook.sha256 == sha).order_by(Workbook.created_at).limit(1))
        if row is not None:
            return row
        st = get_storage()
        key = f"copilot/workbooks/{sha}/{re.sub(r'[^A-Za-z0-9._ -]+', '_', name)}"
        if not st.exists(key):
            st.put_bytes(key, data)
        row = Workbook(filename=name, sha256=sha, storage_uri="file://" + key, size_bytes=len(data),
                       sheets=snap.summary(), status="uploaded", project_id=project_id)
        sess.add(row)
        sess.flush()
        record(sess, "copilot.workbook.upload", "copilot_workbook", row.id, f"Uploaded workbook “{name}”",
               {"sha256": sha, "size": len(data), "sheets": [x["name"] for x in row.sheets]},
               request=request, actor=actor)
        return row

    if s is not None:
        return _do(s)
    with session_scope() as sess:
        return _do(sess)


def load_snapshot(workbook) -> WorkbookSnapshot:
    """Parse the stored original of a Workbook row (or a storage URI)."""
    from eidos.storage import get_storage

    uri = workbook if isinstance(workbook, str) else workbook.storage_uri
    return parse_workbook(get_storage().get_bytes(uri))


__all__ = [
    "ERROR_VALUES",
    "Cell",
    "SheetSnapshot",
    "WorkbookSnapshot",
    "format_display",
    "load_snapshot",
    "parse_workbook",
    "store_workbook",
]
