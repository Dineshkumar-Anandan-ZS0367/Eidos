"""Docling TOC parser: slice the TOC pages, convert with Docling Serve, map table header columns with
ruleset `toc_columns`, emit RowLines (same wrapped-row assembly as the geometric parser)."""

from __future__ import annotations

import logging

from eidos.docling.client import DoclingClient
from eidos.docling.doc import bbox_to_norm, slice_pdf
from eidos.toc.config import TocConfig
from eidos.toc.entries import RowLine
from eidos.toc.parse_geometric import column_of
from eidos.toc.text import collapse_ws

log = logging.getLogger("eidos.toc")


def _rows_of_table(table: dict) -> dict[int, list[dict]]:
    rows: dict[int, list[dict]] = {}
    for c in (table.get("data") or {}).get("table_cells") or []:
        rows.setdefault(int(c.get("start_row_offset_idx", 0)), []).append(c)
    return rows


def _header_map(cells: list[dict], cfg: TocConfig) -> dict[int, str] | None:
    m: dict[int, str] = {}
    for c in cells:
        role = column_of(c.get("text") or "", cfg)
        if role and role not in m.values():
            m[int(c.get("start_col_offset_idx", 0))] = role
    roles = set(m.values())
    if len(roles) < int(cfg.p("header_min_columns", 2)):
        return None
    if not all(r in roles for r in cfg.p("header_required_columns") or []):
        return None
    return m


def rows_from_document(doc: dict, first_file_page: int, cfg: TocConfig) -> tuple[list[RowLine], dict]:
    """DoclingDocument JSON (of a slice starting at file page `first_file_page`) -> RowLines."""
    out: list[RowLine] = []
    prev_map: dict[int, str] | None = None
    prev_ncols = None
    info = {"tables": 0, "tables_with_header": 0}
    tables = sorted(doc.get("tables") or [],
                    key=lambda t: ((t.get("prov") or [{}])[0].get("page_no") or 0))
    for t in tables:
        info["tables"] += 1
        prov = (t.get("prov") or [{}])[0]
        pno = int(prov.get("page_no") or 1)
        psize = ((doc.get("pages") or {}).get(str(pno)) or {}).get("size") or {}
        pw, ph = float(psize.get("width") or 0), float(psize.get("height") or 0)
        ncols = int((t.get("data") or {}).get("num_cols") or 0)
        rows = _rows_of_table(t)
        colmap, start = None, 0
        for ri in sorted(rows)[:5]:  # header must be among the first rows
            hm = _header_map(rows[ri], cfg)
            if hm:
                colmap, start = hm, ri + 1
                info["tables_with_header"] += 1
                break
        if colmap is None:
            if prev_map is None or ncols != prev_ncols:
                continue
            colmap = prev_map
        prev_map, prev_ncols = colmap, ncols
        for ri in sorted(rows):
            if ri < start:
                continue
            cells: dict[str, list[str]] = {}
            bbox = None
            texts = []
            for c in sorted(rows[ri], key=lambda c: c.get("start_col_offset_idx", 0)):
                txt = collapse_ws(c.get("text"))
                if not txt:
                    continue
                texts.append(txt)
                role = colmap.get(int(c.get("start_col_offset_idx", 0)))
                if role:
                    cells.setdefault(role, []).append(txt)
                bb = c.get("bbox")
                nb = bbox_to_norm(doc, pno, bb) if bb else None
                if nb and pw and ph:
                    b = (nb["x0"] * pw, nb["y0"] * ph, nb["x1"] * pw, nb["y1"] * ph)
                    bbox = b if bbox is None else (min(bbox[0], b[0]), min(bbox[1], b[1]),
                                                   max(bbox[2], b[2]), max(bbox[3], b[3]))
            if not cells:
                continue
            if _header_map(rows[ri], cfg):  # repeated header row
                continue
            out.append(RowLine(first_file_page + pno - 1, {k: " ".join(v) for k, v in cells.items()}, bbox,
                               pw, ph, " ".join(texts)))
    return out, info


def run_docling(pdf_path: str, toc_pages: list[int], cfg: TocConfig, client: DoclingClient | None = None,
                do_ocr: bool = False) -> tuple[list[RowLine], dict, dict | None]:
    """Convert the TOC pages (chunked contiguous runs). Returns (rows, info, raw_json_to_persist).
    Raises on service errors - the caller falls back to the geometric parser alone."""
    client = client or DoclingClient()
    if cfg.p("docling_health_check", True):
        h = client.health()
        if not h.get("ok"):
            raise RuntimeError(f"docling unavailable: {h.get('error') or h.get('status')}")
    chunk = max(1, int(cfg.p("docling_max_pages_per_request", 20)))
    runs: list[tuple[int, int]] = []
    for p in sorted(toc_pages):
        if runs and p == runs[-1][1] + 1 and p - runs[-1][0] < chunk:
            runs[-1] = (runs[-1][0], p)
        else:
            runs.append((p, p))
    rows: list[RowLine] = []
    raw = {"chunks": []}
    info = {"chunks": [], "do_ocr": do_ocr}
    for a, b in runs:
        pdf = slice_pdf(pdf_path, a, b)
        res = client.convert(pdf, f"toc_p{a:05d}-{b:05d}.pdf", do_ocr=do_ocr)
        raw["chunks"].append({"start_page": a, "end_page": b, "status": res.status, "errors": res.errors,
                              "document": res.document})
        r, inf = rows_from_document(res.document or {}, a, cfg)
        info["chunks"].append({"start_page": a, "end_page": b, "status": res.status, "rows": len(r), **inf})
        rows += r
    return rows, info, raw
