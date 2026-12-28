"""Surgical .xlsx cell patching: write values into a byte-for-byte copy of the original workbook.

openpyxl re-serialises the whole package on save and drops images, drawings and some extensions (the HRRL
workbooks carry logos, drawings and 210 external links). The approved export therefore copies every zip entry
unchanged and edits only the target cells inside the affected worksheet XML parts - as text, so namespace prefixes,
`mc:Ignorable` lists and everything else stay exactly as Excel wrote them. Formulas that depend on the new values
(SUM totals, Amount = Qty x Rate) are recalculated by Excel on open (workbook `calcPr fullCalcOnLoad="1"`).

    patch_cells(src, dst, {("General Civil", "J63"): 430.0, ("Sheet1", "D11"): "12 (see note)"})
    add_sheet(src, dst, "Traceability", [["Sheet", "Cell", ...], [...]])   # a new worksheet part, same rules
"""

from __future__ import annotations

import math
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class PatchError(Exception):
    pass


def _col_num(col: str) -> int:
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def _split(coord: str) -> tuple[str, int]:
    m = re.fullmatch(r"([A-Z]+)(\d+)", coord.upper())
    if not m:
        raise PatchError(f"bad cell reference {coord!r}")
    return m.group(1), int(m.group(2))


def sheet_parts(z: zipfile.ZipFile) -> dict[str, str]:
    """sheet name -> zip part path (xl/worksheets/sheetN.xml)."""
    from xml.etree import ElementTree as ET

    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rmap = {r.get("Id"): r.get("Target") for r in rels}
    out = {}
    sheets = wb.find(f"{{{_NS_MAIN}}}sheets")
    for sh in sheets if sheets is not None else []:
        tgt = rmap.get(sh.get(f"{{{_NS_REL}}}id")) or ""
        if tgt.startswith("/"):
            path = tgt.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join("xl", tgt))
        out[sh.get("name")] = path
    return out


def _value_xml(v: Any) -> tuple[str, str]:
    """(type attribute or '', inner xml) for a written value."""
    if isinstance(v, bool):
        return ' t="b"', f"<v>{int(v)}</v>"
    if isinstance(v, int | float):
        if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
            v = int(v)
        return "", f"<v>{v!r}</v>" if isinstance(v, float) else f"<v>{v}</v>"
    s = escape(str(v))
    space = ' xml:space="preserve"' if s != s.strip() else ""
    return ' t="inlineStr"', f"<is><t{space}>{s}</t></is>"


_ROW_RE = re.compile(r'<row\b[^>]*\br="(\d+)"[^>]*?(?:/>|>.*?</row>)', re.DOTALL)


def _cell_re(coord: str) -> re.Pattern:
    return re.compile(r'<c\b[^>]*\br="' + re.escape(coord) + r'"[^>]*?(?:/>|>.*?</c>)', re.DOTALL)


def _set_cell(row_xml: str, coord: str, value: Any) -> str:
    t_attr, inner = _value_xml(value)
    m = _cell_re(coord).search(row_xml)
    if m:
        cell = m.group(0)
        head = re.match(r"<c\b[^>]*?(?=/?>)", cell).group(0)
        if "<f" in cell:
            raise PatchError(f"{coord} holds a formula; refusing to overwrite")
        if re.search(r"<v>|<is>", cell):
            raise PatchError(f"{coord} already has a value; refusing to overwrite")
        head = re.sub(r'\s+t="[^"]*"', "", head)
        new = f"{head}{t_attr}>{inner}</c>"
        return row_xml[: m.start()] + new + row_xml[m.end():]
    # insert a new <c> in column order
    col = _split(coord)[0]
    new = f'<c r="{coord}"{t_attr}>{inner}</c>'
    if row_xml.endswith("/>"):  # empty self-closing row
        return row_xml[:-2] + ">" + new + "</row>"
    cells = list(re.finditer(r'<c\b[^>]*\br="([A-Z]+)\d+"', row_xml))
    for c in cells:
        if _col_num(c.group(1)) > _col_num(col):
            return row_xml[: c.start()] + new + row_xml[c.start():]
    end = row_xml.rfind("</row>")
    return row_xml[:end] + new + row_xml[end:]


def _patch_sheet(xml: str, writes: dict[str, Any]) -> str:
    by_row: dict[int, dict[str, Any]] = {}
    for coord, v in writes.items():
        by_row.setdefault(_split(coord)[1], {})[coord.upper()] = v
    out, pos = [], 0
    rows = {int(m.group(1)): m for m in _ROW_RE.finditer(xml)}
    for rnum in sorted(by_row):
        m = rows.get(rnum)
        if m is None:
            continue
        row_xml = m.group(0)
        for coord in sorted(by_row[rnum], key=lambda c: _col_num(_split(c)[0])):
            row_xml = _set_cell(row_xml, coord, by_row[rnum][coord])
        out.append(xml[pos: m.start()])
        out.append(row_xml)
        pos = m.end()
    out.append(xml[pos:])
    xml = "".join(out)
    missing = [r for r in sorted(by_row) if r not in rows]
    if missing:  # rows absent from sheetData: insert in row order
        sd_open = re.search(r"<sheetData\b[^>]*?(/?)>", xml)
        if sd_open is None:
            raise PatchError("worksheet has no sheetData")
        if sd_open.group(1) == "/":
            xml = xml[: sd_open.start()] + "<sheetData></sheetData>" + xml[sd_open.end():]
        for rnum in missing:
            cells = "".join(f'<c r="{c}"{_value_xml(v)[0]}>{_value_xml(v)[1]}</c>' for c, v in
                            sorted(by_row[rnum].items(), key=lambda kv: _col_num(_split(kv[0])[0])))
            new_row = f'<row r="{rnum}">{cells}</row>'
            after = [m for m in _ROW_RE.finditer(xml) if int(m.group(1)) > rnum]
            if after:
                i = after[0].start()
            else:
                i = xml.index("</sheetData>")
            xml = xml[:i] + new_row + xml[i:]
    return xml


def _full_calc_on_load(xml: str) -> str:
    m = re.search(r"<calcPr\b[^>]*?/?>", xml)
    if m:
        tag = m.group(0)
        if "fullCalcOnLoad=" in tag:
            tag2 = re.sub(r'fullCalcOnLoad="[^"]*"', 'fullCalcOnLoad="1"', tag)
        else:
            tag2 = tag.replace("<calcPr", '<calcPr fullCalcOnLoad="1"', 1)
        return xml[: m.start()] + tag2 + xml[m.end():]
    for anchor in ("</definedNames>", "</externalReferences>", "</sheets>"):
        i = xml.find(anchor)
        if i >= 0:
            i += len(anchor)
            return xml[:i] + '<calcPr fullCalcOnLoad="1"/>' + xml[i:]
    return xml


def patch_cells(src: Path, dst: Path, writes: dict[tuple[str, str], Any],
                add_sheets: list[tuple[str, list[list]]] | None = None) -> dict:
    """Copy `src` to `dst` changing only the given cells (must be empty, non-formula), and appending the
    `add_sheets` [(name, rows)] as new worksheets (see `add_sheet_parts`). Returns {patched_parts, added_parts,
    added_sheets, cells}. Every other zip entry is copied byte for byte with its original compression."""
    src, dst = Path(src), Path(dst)
    added_sheets: list[str] = []
    with zipfile.ZipFile(src) as zin:
        parts = sheet_parts(zin)
        per_part: dict[str, dict[str, Any]] = {}
        for (sheet, coord), v in writes.items():
            part = parts.get(sheet)
            if part is None:
                raise PatchError(f"sheet {sheet!r} not found")
            per_part.setdefault(part, {})[coord.upper()] = v
        patched = {}
        for part, w in per_part.items():
            patched[part] = _patch_sheet(zin.read(part).decode("utf-8"), w).encode("utf-8")
        if per_part:
            patched["xl/workbook.xml"] = _full_calc_on_load(zin.read("xl/workbook.xml").decode("utf-8")).encode("utf-8")
        existing = set(zin.namelist())
        for name, rows in add_sheets or []:
            patched, actual = add_sheet_parts(zin, patched, name, rows)
            added_sheets.append(actual)
        with zipfile.ZipFile(dst, "w") as zout:
            for info in zin.infolist():
                data = patched.get(info.filename)
                if data is None:
                    zout.writestr(info, zin.read(info.filename), compress_type=info.compress_type)
                else:
                    zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    zi.compress_type, zi.external_attr = info.compress_type, info.external_attr
                    zout.writestr(zi, data)
            for part in sorted(set(patched) - existing):  # new parts (added worksheets)
                zi = zipfile.ZipInfo(part, date_time=(2024, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi, patched[part])
    return {"patched_parts": sorted(patched), "added_parts": sorted(set(patched) - existing),
            "added_sheets": added_sheets, "cells": len(writes)}


# ---------------------------------------------------------------------------------------------- add a worksheet
_WS_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
_REL_WS = "/worksheet"
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _attr_unescape(s: str) -> str:
    return (s.replace("&quot;", '"').replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">")
            .replace("&amp;", "&"))


def _attr(s: str) -> str:
    return escape(s, {'"': "&quot;"})


def _unique_sheet_name(wanted: str, existing: list[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "_", str(wanted or "Sheet")).strip("'") or "Sheet"
    low = {n.lower() for n in existing}
    name, k = base[:31], 2
    while name.lower() in low:
        suffix = f" ({k})"
        name = base[:31 - len(suffix)] + suffix
        k += 1
    return name


def _bold_xf(styles_xml: bytes | None) -> int | None:
    """Index of an existing cellXfs entry that is bold with no fill, border or number format (None if absent)."""
    if not styles_xml:
        return None
    from xml.etree import ElementTree as ET

    try:
        root = ET.fromstring(styles_xml)
    except ET.ParseError:
        return None
    ns = root.tag[: root.tag.index("}") + 1] if root.tag.startswith("{") else ""
    fonts = root.find(f"{ns}fonts")
    bold = set()
    for i, f in enumerate(list(fonts) if fonts is not None else []):
        b = f.find(f"{ns}b")
        if b is not None and b.get("val", "1") not in ("0", "false"):
            bold.add(i)
    xfs = root.find(f"{ns}cellXfs")
    for i, xf in enumerate(list(xfs) if xfs is not None else []):
        if int(xf.get("fontId", "0") or 0) in bold and xf.get("numFmtId", "0") == "0" and \
                xf.get("fillId", "0") == "0" and xf.get("borderId", "0") == "0":
            return i
    return None


def _cell_xml(ref: str, v: Any, style: int | None) -> str:
    s_attr = f' s="{style}"' if style is not None else ""
    if isinstance(v, bool):
        return f'<c r="{ref}"{s_attr} t="b"><v>{int(v)}</v></c>'
    if isinstance(v, int | float) and not (isinstance(v, float) and not math.isfinite(v)):
        if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
            v = int(v)
        return f'<c r="{ref}"{s_attr}><v>{v!r}</v></c>' if isinstance(v, float) else f'<c r="{ref}"{s_attr}><v>{v}</v></c>'
    text = _BAD_XML.sub("", str(v))[:32767]
    t = escape(text)
    space = ' xml:space="preserve"' if text != text.strip() or "\n" in text else ""
    return f'<c r="{ref}"{s_attr} t="inlineStr"><is><t{space}>{t}</t></is></c>'


def sheet_xml(rows: list[list], *, main_ns: str = _NS_MAIN, header_style: int | None = None,
              freeze_header: bool = True) -> bytes:
    """A minimal worksheet part: inline strings (no sharedStrings change), first row as the header."""
    from openpyxl.utils import get_column_letter

    ncols = max((len(r) for r in rows), default=0)
    widths = []
    for c in range(ncols):
        longest = max((len(str(r[c])) for r in rows if c < len(r) and r[c] is not None), default=8)
        widths.append(min(60, max(8, longest + 2)))
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
           f'<worksheet xmlns="{main_ns}">']
    if freeze_header and rows:
        out.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                   'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
    out.append('<sheetFormatPr defaultRowHeight="15"/>')
    if widths:
        out.append("<cols>" + "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
                                      for i, w in enumerate(widths)) + "</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows, start=1):
        cells = "".join(_cell_xml(f"{get_column_letter(c + 1)}{r}", v, header_style if r == 1 else None)
                        for c, v in enumerate(row) if v is not None and v != "")
        out.append(f'<row r="{r}">{cells}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out).encode("utf-8")


def _app_xml(xml: str, title: str) -> str:
    """docProps/app.xml: one more worksheet title (HeadingPairs count + TitlesOfParts). Unchanged when the
    structure is not the usual one."""
    m = re.search(r'xmlns:(\w+)="http://schemas\.openxmlformats\.org/officeDocument/2006/docPropsVTypes"', xml)
    vt = (m.group(1) + ":") if m else "vt:"
    hp = re.search(r"<HeadingPairs>(.*?)</HeadingPairs>", xml, re.DOTALL)
    tp = re.search(r"<TitlesOfParts>(.*?)</TitlesOfParts>", xml, re.DOTALL)
    if not hp or not tp:
        return xml
    pairs = list(re.finditer(rf"<{vt}variant><{vt}lpstr>([^<]*)</{vt}lpstr></{vt}variant>\s*"
                             rf"<{vt}variant><{vt}i4>(\d+)</{vt}i4></{vt}variant>", hp.group(1)))
    if not pairs:
        return xml
    pick = next((i for i, p in enumerate(pairs) if p.group(1).strip().lower() in ("worksheets", "sheets")), 0)
    offset = sum(int(p.group(2)) for p in pairs[:pick])
    count = int(pairs[pick].group(2))
    p = pairs[pick]
    i4_start = hp.start(1) + p.start(2)
    i4_end = hp.start(1) + p.end(2)
    titles = tp.group(1)
    items = list(re.finditer(rf"<{vt}lpstr>[^<]*</{vt}lpstr>|<{vt}lpstr/>", titles))
    at = offset + count
    if at > len(items):
        return xml
    ins = (tp.start(1) + items[at - 1].end()) if at > 0 else (tp.start(1) + titles.index(">") + 1)
    new_item = f"<{vt}lpstr>{escape(title)}</{vt}lpstr>"
    size = re.search(r'size="(\d+)"', titles)
    # apply edits back to front so earlier offsets stay valid
    out = xml[:ins] + new_item + xml[ins:]
    if size:
        s0 = tp.start(1) + size.start(1)
        s1 = tp.start(1) + size.end(1)
        out = out[:s0] + str(int(size.group(1)) + 1) + out[s1:]
    out = out[:i4_start] + str(count + 1) + out[i4_end:]
    return out


def add_sheet_parts(zin: zipfile.ZipFile, patched: dict[str, bytes], name: str,
                    rows: list[list]) -> tuple[dict[str, bytes], str]:
    """Append a worksheet built from `rows` to the package, editing only text: a new worksheet part, the
    <sheet> entry in workbook.xml (new unique sheetId and r:id), its relationship in workbook.xml.rels, the
    [Content_Types].xml Override and docProps/app.xml titles (when present). Returns (patched parts incl. the
    new one, the sheet name actually used)."""
    out = dict(patched)
    names = set(zin.namelist()) | set(out)

    def read(part: str) -> str | None:
        if part in out:
            return out[part].decode("utf-8")
        return zin.read(part).decode("utf-8") if part in names else None

    wb_xml = read("xl/workbook.xml")
    rels_xml = read("xl/_rels/workbook.xml.rels")
    ct_xml = read("[Content_Types].xml")
    if wb_xml is None or rels_xml is None or ct_xml is None:
        raise PatchError("not a spreadsheet package (workbook.xml / rels / content types missing)")
    existing = [_attr_unescape(x) for x in re.findall(r'<(?:\w+:)?sheet\b[^>]*?\bname="([^"]*)"', wb_xml)]
    title = _unique_sheet_name(name, existing)
    ids = [int(x) for x in re.findall(r'<(?:\w+:)?sheet\b[^>]*?\bsheetId="(\d+)"', wb_xml)]
    sheet_id = max(ids, default=0) + 1
    rids = set(re.findall(r'\bId="([^"]+)"', rels_xml))
    n = 1 + max([int(x[3:]) for x in rids if re.fullmatch(r"rId\d+", x)] or [0])
    while f"rId{n}" in rids:
        n += 1
    rid = f"rId{n}"
    k = 1
    while f"xl/worksheets/sheet{k}.xml" in names:
        k += 1
    part = f"xl/worksheets/sheet{k}.xml"
    # workbook.xml: <sheet> at the end of <sheets> (definedNames' localSheetId indexes stay valid)
    root_tag = re.search(r"<(?:\w+:)?workbook\b[^>]*>", wb_xml)  # only a prefix declared on the root is in scope
    rel_ns = re.search(r'xmlns:(\w+)="(http://schemas\.openxmlformats\.org/officeDocument/2006/relationships|'
                       r'http://purl\.oclc\.org/ooxml/officeDocument/relationships)"',
                       root_tag.group(0) if root_tag else "")
    close = re.search(r"</(\w+:)?sheets>", wb_xml)
    if close is None:
        raise PatchError("workbook.xml has no <sheets>")
    prefix = close.group(1) or ""
    if rel_ns:
        rattr = f'{rel_ns.group(1)}:id="{rid}"'
    else:
        rattr = f'xmlns:r="{_NS_REL}" r:id="{rid}"'
    sheet_el = f'<{prefix}sheet name="{_attr(title)}" sheetId="{sheet_id}" {rattr}/>'
    wb_xml = wb_xml[: close.start()] + sheet_el + wb_xml[close.start():]
    main_ns = re.search(r'<(?:\w+:)?workbook\b[^>]*?\bxmlns(?::\w+)?="([^"]*spreadsheetml[^"]*|'
                        r'http://purl\.oclc\.org/ooxml/spreadsheetml/main)"', wb_xml)
    # rels
    rel_type_base = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    if "purl.oclc.org/ooxml/officeDocument/relationships/worksheet" in rels_xml:
        rel_type_base = "http://purl.oclc.org/ooxml/officeDocument/relationships"
    rel_el = (f'<Relationship Id="{rid}" Type="{rel_type_base}{_REL_WS}" '
              f'Target="worksheets/sheet{k}.xml"/>')
    i = rels_xml.rindex("</Relationships>")
    rels_xml = rels_xml[:i] + rel_el + rels_xml[i:]
    # content types
    i = ct_xml.rindex("</Types>")
    ct_xml = ct_xml[:i] + f'<Override PartName="/{part}" ContentType="{_WS_CT}"/>' + ct_xml[i:]
    out["xl/workbook.xml"] = wb_xml.encode("utf-8")
    out["xl/_rels/workbook.xml.rels"] = rels_xml.encode("utf-8")
    out["[Content_Types].xml"] = ct_xml.encode("utf-8")
    app = read("docProps/app.xml")
    if app is not None:
        new_app = _app_xml(app, title)
        if new_app != app:
            out["docProps/app.xml"] = new_app.encode("utf-8")
    styles = out.get("xl/styles.xml") or (zin.read("xl/styles.xml") if "xl/styles.xml" in names else None)
    out[part] = sheet_xml(rows, main_ns=main_ns.group(1) if main_ns else _NS_MAIN, header_style=_bold_xf(styles))
    return out, title


def add_sheet(src: Path, dst: Path, name: str, rows: list[list]) -> dict:
    """Copy `src` to `dst` with one worksheet appended (every other part byte-identical)."""
    return patch_cells(src, dst, {}, add_sheets=[(name, rows)])


def unchanged_entries(src: Path, dst: Path, allowed: set[str]) -> list[str]:
    """Zip entries that differ (or are missing/added) outside `allowed` parts - must be empty."""
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
        na, nb = set(a.namelist()), set(b.namelist())
        bad = sorted((na ^ nb) - allowed)
        bad += [n for n in sorted(na & nb) if n not in allowed and a.read(n) != b.read(n)]
    return bad
