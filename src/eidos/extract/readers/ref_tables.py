"""REF. DWG. NO. table and revision table readers (ruleset `ref_tables`; identifiers via `reference_patterns`).

Reference table: heading phrase -> rows below in the heading's column; each row = identifier + title
(rows without an identifier continue the previous title). Revision table: a row of header labels
(REV / DATE / DESCRIPTION / BY / CHKD / APPD) -> column bands -> data rows adjacent above or below.
"""

from __future__ import annotations

import itertools

from eidos.extract.readers._layout import (
    BBox,
    Phrase,
    center,
    contains_point,
    norm_space,
    of_kind,
    params,
    rows_of,
    rx,
    union,
)
from eidos.extract.readers.base import Item, PageState, Zone, nbox
from eidos.registry.rules import evaluate_first


def identifier_spans(text: str, ref_rules: list[dict]) -> list[dict]:
    """All identifier matches in `text` using the `reference_patterns` ruleset (kind: pattern). Earlier
    (priority) rules claim spans first; overlapping later matches are dropped."""
    spans: list[dict] = []
    pats = sorted([r for r in ref_rules if r.get("kind", "pattern") == "pattern" and r.get("pattern")],
                  key=lambda r: r.get("priority", 100))
    for r in pats:
        for m in rx(r["pattern"], r.get("flags", "")).finditer(text):
            g = m.groupdict()
            key = "id" if g.get("id") else None
            s, e = (m.start("id"), m.end("id")) if key else (m.start(), m.end())
            if any(s < o["end"] and o["start"] < e for o in spans):
                continue
            spans.append({"start": s, "end": e, "text": text[s:e], "rule": r.get("id"),
                          **(r.get("then") or {})})
    spans.sort(key=lambda d: d["start"])
    return spans


def _column_right(st: PageState, h: Phrase, width_frac: float) -> float:
    pi = st.pi
    default = min(pi.page_w, h.bbox[0] + width_frac * pi.page_w)
    if pi.segments:  # a heading drawn in its own (wide) cell bounds the column
        cell = pi.segments.cell_of(h.cx, h.cy, pi.bounds)
        if cell and cell[2] - h.bbox[0] > 0.04 * pi.page_w:
            return min(cell[2], default + 0.02 * pi.page_w)
    return default


def column_rows(st: PageState, h: Phrase, p: dict, stop_rx: list) -> tuple[list[list[Phrase]], float]:
    """Rows of free phrases under heading `h` inside its column; stops at a big gap or another heading."""
    x_tol = p.get("x_tol_pt", 4)
    x1 = _column_right(st, h, p.get("column_width_frac", 0.25))
    x0 = h.bbox[0] - x_tol
    cands = [ph for ph in st.pi.phrases if ph.pid != h.pid and ph.bbox[1] >= h.bbox[3] - 1
             and x0 <= ph.bbox[0] and ph.cx <= x1]
    rows = rows_of(cands, p.get("row_overlap", 0.5))
    out: list[list[Phrase]] = []
    last_bottom = h.bbox[3]
    line_h = h.h
    max_rows = int(p.get("max_rows", 80))
    for row in rows:
        top = min(ph.bbox[1] for ph in row)
        if top - last_bottom > p.get("row_gap_lines", 2.0) * line_h:
            break
        text = norm_space(" ".join(ph.text for ph in row))
        if any(ph.pid in st.claimed for ph in row) or any(r.search(text) for r in stop_rx):
            break
        if any(contains_point(z.bbox, ph.cx, ph.cy) for z in st.zones for ph in row):
            break
        out.append(row)
        last_bottom = max(ph.bbox[3] for ph in row)
        line_h = max(1.0, sum(ph.h for ph in row) / len(row))
        if len(out) >= max_rows:
            break
    return out, x1


def read_reference_tables(st: PageState) -> list[Item]:
    rules = st.ruleset("ref_tables")
    p = params(rules)
    headings = of_kind(rules, "heading")
    header_rx = [rx(r["pattern"], r.get("flags", "i")) for r in of_kind(rules, "column_header") if r.get("pattern")]
    ref_rules = st.ruleset("reference_patterns")
    items: list[Item] = []
    for h in list(st.free()):
        if h.pid in st.claimed:
            continue
        res = evaluate_first(headings, {"text": norm_space(h.text)})
        if not res:
            continue
        rows, _x1 = column_rows(st, h, p, st.stop_heading_rx)
        table_rows: list[dict] = []
        refs: list[dict] = []
        header_cols: list[str] = []
        used: list[Phrase] = [h]
        for row in rows:
            text = norm_space(" ".join(ph.text for ph in row))
            row_box = union(ph.bbox for ph in row)
            if not table_rows and not refs and header_rx and all(
                    any(r.search(norm_space(ph.text)) for r in header_rx) for ph in row):
                header_cols = [norm_space(ph.text) for ph in row]
                used.extend(row)
                continue
            spans = identifier_spans(text, ref_rules)
            if spans:
                sp = spans[0]
                title = norm_space((text[:sp["start"]] + " " + text[sp["end"]:]).strip(" -:|"))
                ref = {"identifier": sp["text"], "title": title or None, "reference_type": sp.get("reference_type"),
                       "rule": sp.get("rule"), "bbox": row_box}
                refs.append(ref)
                table_rows.append({"type": "body", "bbox": row_box,
                                   "cells": [{"text": sp["text"], "bbox": _span_box(row, sp)},
                                             {"text": title, "bbox": row_box}]})
            elif refs:  # wrapped title of the previous entry
                refs[-1]["title"] = norm_space(f"{refs[-1]['title'] or ''} {text}")
                refs[-1]["bbox"] = union([refs[-1]["bbox"], row_box])
                table_rows[-1]["cells"][1]["text"] = refs[-1]["title"]
                table_rows[-1]["bbox"] = refs[-1]["bbox"]
            else:
                continue
            used.extend(row)
        if not refs:
            continue
        st.claim(used)
        box = union(ph.bbox for ph in used)
        zkey = f"ref_table:{len(st.zones_of('ref_table'))}"
        st.zones.append(Zone(zkey, "ref_table", box, label=norm_space(h.text), confidence=0.8,
                             detector="rules:ref_tables", meta={"rule": res.get("_rule")}))
        children = [Item("reference_entry", subtype=r.get("reference_type") or "drawing",
                         title=r["identifier"], text=f"{r['identifier']} {r['title'] or ''}".strip(),
                         structured={"identifier": r["identifier"], "title": r["title"],
                                     "reference_type": r.get("reference_type") or res.get("reference_type"),
                                     "bbox": nbox(r["bbox"], st.pi)},
                         bbox=r["bbox"], confidence=0.8, zone=zkey,
                         evidence=[(r["bbox"], f"{r['identifier']} {r['title'] or ''}".strip())])
                    for r in refs]
        cols = header_cols or p.get("default_columns", ["identifier", "title"])
        item = Item("table", subtype=res.get("table", "reference_drawings"), title=res.get("title") or norm_space(h.text),
                    text="\n".join(c.text for c in children),
                    structured={"references": [{k: (nbox(v, st.pi) if k == "bbox" else v) for k, v in r.items()}
                                               for r in refs], "columns": cols},
                    bbox=box, confidence=0.8, zone=zkey, evidence=[(h.bbox, norm_space(h.text))],
                    children=children,
                    table={"title": res.get("title") or norm_space(h.text), "columns": cols[:2], "rows": table_rows})
        items.append(item)
        st.items.append(item)
    return items


def _span_box(row: list[Phrase], sp: dict) -> BBox | None:
    toks = sp["text"].split()
    words = [w for ph in row for w in ph.words]
    hit = [w for w in words if w.text in toks or any(t in w.text for t in toks)]
    return union(w.bbox for w in hit) if hit else union(ph.bbox for ph in row)


# ---------------------------------------------------------------------------------------------- revisions
def read_revision_table(st: PageState) -> Item | None:
    rules = st.ruleset("ref_tables")
    p = params(rules)
    hdr = {k: rx(v, "i") for k, v in (p.get("revision_header") or {}).items()}
    if not hdr:
        return None
    pi = st.pi
    min_hits = int(p.get("revision_min_header_hits", 3))
    required = p.get("revision_required_column")
    # header detection works on words (header labels are often one merged phrase)
    word_rows: list[list] = []
    for w in sorted(pi.words, key=lambda w: ((w.y0 + w.y1) / 2, w.x0)):
        cy = (w.y0 + w.y1) / 2
        for r in word_rows:
            if abs(r[0][0] - cy) <= 0.5 * (w.y1 - w.y0):
                r[1].append(w)
                break
        else:
            word_rows.append([(cy,), [w]])
    best = None
    for (cy,), ws in word_rows:
        ws.sort(key=lambda w: w.x0)
        cols: list[tuple[str, object]] = []
        for w in ws:
            t = w.text.strip(" :")
            for k, r in hdr.items():
                if r.fullmatch(t) and k not in [c[0] for c in cols]:
                    cols.append((k, w))
                    break
        if len(cols) >= min_hits and (not required or required in [c[0] for c in cols]):
            cols = _compact(cols, pi.page_w * p.get("revision_max_header_span_frac", 0.45))
            if len(cols) >= min_hits and (best is None or len(cols) > len(best[1])):
                best = (cy, cols)
    if not best:
        return None
    cy, cols = best
    cols.sort(key=lambda c: c[1].x0)
    hb = union(c[1].bbox for c in cols)
    # column boundaries: vertical cell lines between header labels, else midpoints between label edges
    bounds = [hb[0] - 0.5 * (cols[1][1].x0 - cols[0][1].x1 if len(cols) > 1 else 10)]
    for (_, a), (_, b) in itertools.pairwise(cols):
        vx = [s[0] for s in pi.segments.v if a.x1 <= s[0] <= b.x0 and s[1] - 1 <= cy <= s[3] + 1] if pi.segments else []
        bounds.append(vx[0] if vx else (a.x1 + b.x0) / 2)
    bounds.append(hb[2] + 0.5 * (cols[-1][1].x0 - cols[-2][1].x1 if len(cols) > 1 else 10))
    left, right = bounds[0], bounds[-1]
    line_h = max(1.0, hb[3] - hb[1])
    gap = p.get("row_gap_lines", 2.0) * line_h
    header_words = {id(c[1]) for c in cols}
    cand = [w for w in pi.words if id(w) not in header_words and left <= (w.x0 + w.x1) / 2 <= right
            and not (abs((w.y0 + w.y1) / 2 - cy) <= 0.5 * line_h)]
    claimed_words = {id(w) for ph in pi.phrases if ph.pid in st.claimed for w in ph.words}
    cand = [w for w in cand if id(w) not in claimed_words]

    def grow(direction: int) -> list[list]:
        rows, edge = [], (hb[1] if direction < 0 else hb[3])
        pool = sorted([w for w in cand if (w.y1 <= hb[1] + 1 if direction < 0 else w.y0 >= hb[3] - 1)],
                      key=lambda w: -w.y1 if direction < 0 else w.y0)
        while pool:
            w0 = pool[0]
            dist = (edge - w0.y1) if direction < 0 else (w0.y0 - edge)
            if dist > gap:
                break
            wcy = (w0.y0 + w0.y1) / 2
            row = [w for w in pool if abs((w.y0 + w.y1) / 2 - wcy) <= 0.5 * (w0.y1 - w0.y0)]
            pool = [w for w in pool if w not in row]
            rows.append(row)
            edge = min(w.y0 for w in row) if direction < 0 else max(w.y1 for w in row)
            if len(rows) >= int(p.get("revision_max_rows", 15)):
                break
        return rows

    up, down = grow(-1), grow(1)
    data_rows = up if len(up) >= len(down) else down
    direction = "up" if data_rows is up else "down"
    keys = [c[0] for c in cols]
    revs: list[dict] = []
    for row in data_rows:
        cells: dict[str, list] = {k: [] for k in keys}
        for w in sorted(row, key=lambda w: w.x0):
            xc = (w.x0 + w.x1) / 2
            for i, k in enumerate(keys):
                if bounds[i] <= xc <= bounds[i + 1]:
                    cells[k].append(w)
                    break
        rec = {k: norm_space(" ".join(w.text for w in ws)) or None for k, ws in cells.items()}
        if not rec.get("rev") and not rec.get("description"):
            continue
        rec["bbox"] = union(w.bbox for w in row)
        rec["_cells"] = {k: union(w.bbox for w in ws) for k, ws in cells.items()}
        revs.append(rec)
    if not revs:
        return None
    # rows are collected nearest-to-header first; revision tables grow away from their header (upwards in
    # title blocks, downwards in free-standing tables), so this is chronological and the last row is latest
    ordered = revs
    tb_rev = (st.fields.get("revision") or "").strip()
    latest = next((r for r in ordered if tb_rev and (r.get("rev") or "").strip() == tb_rev), ordered[-1])
    box = union([hb] + [r["bbox"] for r in revs])
    st.zones.append(Zone("revision_table", "revision_table", box, label="Revision table", confidence=0.8,
                         detector="rules:ref_tables", meta={"direction": direction}))
    used_words = {id(w) for row in data_rows for w in row} | header_words
    st.claim([ph for ph in pi.phrases if any(id(w) in used_words for w in ph.words)])
    children = []
    for r in ordered:
        desc = r.get("description")
        children.append(Item("revision", subtype="revision_entry", title=f"REV {r.get('rev') or '?'}",
                             text=" | ".join(f"{k}: {r[k]}" for k in keys if r.get(k)),
                             structured={**{k: r.get(k) for k in keys}, "bbox": nbox(r["bbox"], pi),
                                         "is_latest": r is latest},
                             bbox=r["bbox"], confidence=0.75, zone="revision_table",
                             evidence=[(r["bbox"], " ".join(str(r.get(k) or "") for k in keys).strip())],
                             meta={"description": desc}))
    st.fields.setdefault("_latest_revision", {k: latest.get(k) for k in keys})
    item = Item("table", subtype="revision_table", title="Revision table",
                text="\n".join(c.text for c in children),
                structured={"columns": keys, "revisions": [{k: r.get(k) for k in keys} for r in ordered],
                            "latest": {k: latest.get(k) for k in keys}, "direction": direction},
                bbox=box, confidence=0.8, zone="revision_table", evidence=[(hb, " ".join(keys).upper())],
                children=children,
                table={"title": "Revision table", "columns": keys,
                       "rows": [{"type": "header", "bbox": hb,
                                 "cells": [{"text": c[1].text, "bbox": c[1].bbox} for c in cols]}]
                       + [{"type": "body", "bbox": r["bbox"],
                           "cells": [{"text": r.get(k) or "", "bbox": r["_cells"].get(k)} for k in keys]}
                          for r in ordered]})
    st.items.append(item)
    return item


def _compact(cols: list, max_span: float) -> list:
    """Keep header labels that sit together (drop stray matches far from the median label)."""
    if len(cols) < 2:
        return cols
    xs = sorted(center(c[1].bbox)[0] for c in cols)
    med = xs[len(xs) // 2]
    return [c for c in cols if abs(center(c[1].bbox)[0] - med) <= max_span / 2]
