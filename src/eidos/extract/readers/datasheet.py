"""Datasheet form reader (ruleset `datasheet`).

1. Header fields (PROJECT / CLIENT / ITEM NO / SERVICE / UNIT / JOB NO ...) via the shared label -> value
   engine with the ruleset's `field` rules.
2. Body rows: visual rows of free phrases; phrases in the same vector-grid cell are merged; per row the
   first cell is the label (after an optional line-number cell), a cell matching `unit_regex` is the unit,
   the remaining cells are the value(s). Single-cell upper-case rows are section headings.
Values are kept verbatim (original units); nothing is inferred.
"""

from __future__ import annotations

import re

from eidos.extract.readers._layout import BBox, Phrase, norm_space, of_kind, params, rows_of, rx, union
from eidos.extract.readers.base import Item, PageState, Zone, nbox
from eidos.extract.readers.title_block import find_anchors, labeled_fields


def slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:80] or "field"


def _cells(st: PageState, row: list[Phrase]) -> list[tuple[str, BBox, list[Phrase]]]:
    pi = st.pi
    groups: list[tuple[BBox | None, list[Phrase]]] = []
    for ph in row:
        cell = pi.segments.cell_of(ph.cx, ph.cy, pi.bounds, (0.9 * pi.page_w, 0.2 * pi.page_h)) if pi.segments else None
        for g in groups:
            if cell is not None and g[0] == cell:
                g[1].append(ph)
                break
        else:
            groups.append((cell, [ph]))
    out = []
    for cell, phs in groups:
        phs.sort(key=lambda p: (round(p.bbox[1]), p.bbox[0]))
        out.append((norm_space(" ".join(p.text for p in phs)), union(p.bbox for p in phs), phs))
    out.sort(key=lambda c: c[1][0])
    return out


def read_datasheet(st: PageState) -> Item | None:
    rules = st.ruleset("datasheet")
    p = params(rules)
    pi = st.pi
    conf = p.get("confidence", {})
    header: dict[str, dict] = {}
    anchors = find_anchors(st, of_kind(rules, "field", default_kind="field"), int(p.get("max_label_words", 5)))
    empty = {e.upper() for e in p.get("empty_value_tokens", [])}
    for a in labeled_fields(st, anchors, p):
        if (a.value or "").strip().upper() in empty:
            continue
        if a.field not in header or a.confidence > header[a.field]["confidence"]:
            header[a.field] = {"value": a.value, "label": norm_space(a.phrase.text) if not a.inline_value
                               else a.rule.get("label"), "bbox": a.value_bbox, "label_bbox": a.phrase.bbox,
                               "confidence": round(a.confidence, 3), "method": a.method, "_phr": [a.phrase] + a.value_phrases}
    for h in header.values():
        st.claim(h.pop("_phr"))
    line_rx = rx(p["line_no_regex"]) if p.get("line_no_regex") else None
    unit_rx = rx(p["unit_regex"], p.get("unit_flags", "i")) if p.get("unit_regex") else None
    fields: list[dict] = []
    section = None
    for row in rows_of(st.free(), p.get("row_overlap", 0.5)):
        if any(st.is_boilerplate(ph.text) for ph in row):
            continue
        cells = _cells(st, row)
        if cells and line_rx and line_rx.match(cells[0][0]) and len(cells) > 1:
            line_no = cells[0][0]
            cells = cells[1:]
        else:
            line_no = None
        if not cells:
            continue
        if len(cells) == 1:
            txt = cells[0][0]
            if ":" in txt and p.get("split_colon", True):
                lab, _, val = txt.partition(":")
                if lab.strip() and val.strip():
                    cells = [(lab.strip(), cells[0][1], cells[0][2]), (val.strip(), cells[0][1], cells[0][2])]
            if len(cells) == 1:
                if txt.isupper() and len(txt) <= p.get("section_max_chars", 60) and len(txt) >= 3:
                    section = txt.rstrip(":")
                continue
        label = cells[0][0].rstrip(" :")
        if len(label) < int(p.get("min_label_chars", 2)):
            continue
        unit = None
        vals = []
        for txt, box, _ in cells[1:]:
            if unit is None and unit_rx and unit_rx.match(txt):
                unit = txt
            elif txt.strip() and txt.strip().upper() not in empty:
                vals.append((txt, box))
        value = vals[0][0] if len(vals) == 1 else (" | ".join(v[0] for v in vals) if vals else None)
        fields.append({"label": label, "key": slug(label), "value": value,
                       "values": [v[0] for v in vals] if len(vals) > 1 else None, "unit": unit,
                       "section": section, "line_no": line_no,
                       "bbox": union([c[1] for c in cells]), "label_bbox": cells[0][1],
                       "value_bbox": union(v[1] for v in vals) if vals else None,
                       "confidence": conf.get("row_grid" if pi.segments else "row", 0.7) * (1.0 if value else 0.6),
                       "_phr": [ph for c in cells for ph in c[2]]})
        if len(fields) >= int(p.get("max_fields", 400)):
            break
    fields = [f for f in fields if f["value"] or p.get("keep_empty_fields", False)]
    if not header and not fields:
        return None
    seen: dict[str, int] = {}
    for f in fields:
        st.claim(f.pop("_phr"))
        k = f["key"]
        if k in seen:
            seen[k] += 1
            f["key"] = f"{slug(f['section'] or '')}__{k}" if f["section"] else f"{k}_{seen[k]}"
        else:
            seen[k] = 1
    box = union([h["bbox"] for h in header.values()] + [h["label_bbox"] for h in header.values()]
                + [f["bbox"] for f in fields])
    st.zones.append(Zone("datasheet", "datasheet_form", box, label="Datasheet", confidence=0.7,
                         detector="rules:datasheet", meta={"n_fields": len(fields), "n_header": len(header)}))
    st.fields.update({k: v["value"] for k, v in header.items()})
    children = []
    for k, h in header.items():
        children.append(Item("datasheet_field", subtype="header", title=h.get("label") or k,
                             text=f"{h.get('label') or k}: {h['value']}",
                             structured={"key": k, "label": h.get("label"), "value": h["value"], "unit": None,
                                         "section": "header", "bbox": nbox(h["bbox"], pi)},
                             bbox=union([h["bbox"], h["label_bbox"]]), confidence=h["confidence"], zone="datasheet",
                             evidence=[(h["bbox"], f"{h.get('label') or k}: {h['value']}")]))
    for f in fields:
        unit = f" {f['unit']}" if f["unit"] else ""
        children.append(Item("datasheet_field", subtype="field", title=f["label"],
                             text=f"{f['label']}: {f['value'] or ''}{unit}".strip(),
                             structured={k: (nbox(v, pi) if k.endswith("bbox") else v) for k, v in f.items()},
                             bbox=f["bbox"], confidence=round(f["confidence"], 3), zone="datasheet",
                             evidence=[(f["bbox"], f"{f['label']}: {f['value'] or ''}{unit}".strip())]))
    hdr_vals = {k: h["value"] for k, h in header.items()}
    item = Item("datasheet", title=hdr_vals.get("service") or hdr_vals.get("item_no") or "Datasheet",
                text="\n".join(c.text for c in children),
                structured={"header": hdr_vals,
                            "fields": {f["key"]: {"label": f["label"], "value": f["value"], "unit": f["unit"],
                                                  "section": f["section"], "bbox": nbox(f["bbox"], pi)}
                                       for f in fields},
                            "field_bboxes": {k: nbox(h["bbox"], pi) for k, h in header.items()},
                            "item_tag": hdr_vals.get("item_no")},
                bbox=box, confidence=0.7, zone="datasheet",
                evidence=[(h["bbox"], f"{k}: {h['value']}") for k, h in header.items() if h["bbox"]][:10],
                children=children)
    st.items.append(item)
    return item
