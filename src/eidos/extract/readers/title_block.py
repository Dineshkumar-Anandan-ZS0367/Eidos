"""Title block reader: anchor labels (ruleset `title_block`) -> label/value fields by cell or proximity.

The label -> value engine (`labeled_fields`) is shared with the datasheet header reader.
Ruleset shape (see config/seed/extract/drawing.yaml):
  - kind: params  -> search_region, min_anchors, gaps, confidences
  - kind: field   -> when: {field: text, regex: '^LABEL ... (?P<value>.*)$'}, then: {field, inline_value: '{value}',
                     value_check, multiline, label}
"""

from __future__ import annotations

from dataclasses import dataclass, field

from eidos.extract.readers._layout import (
    BBox,
    Phrase,
    contains_point,
    frac_box,
    norm_space,
    of_kind,
    params,
    rx,
    union,
    x_overlap,
    y_overlap,
)
from eidos.extract.readers.base import Item, PageState, Zone, nbox
from eidos.registry.rules import evaluate_first


@dataclass
class Anchor:
    phrase: Phrase
    field: str
    inline_value: str
    rule: dict
    value_phrases: list[Phrase] = field(default_factory=list)
    value: str | None = None
    value_bbox: BBox | None = None
    method: str | None = None
    confidence: float = 0.0
    cell: BBox | None = None


def find_anchors(st: PageState, field_rules: list[dict], max_label_words: int,
                 phrases: list[Phrase] | None = None) -> list[Anchor]:
    out = []
    for ph in phrases if phrases is not None else st.free():
        res = evaluate_first(field_rules, {"text": norm_space(ph.text)})
        if not res or not res.get("field"):
            continue
        inline = norm_space(res.get("inline_value") or "")
        if inline.startswith("{") and inline.endswith("}"):  # group absent in this rule
            inline = ""
        n_label = len(ph.words) - (len(inline.split()) if inline else 0)
        if n_label > max_label_words:
            continue
        out.append(Anchor(ph, res["field"], inline, res))
    return out


def _cluster(anchors: list[Anchor], radius: float) -> list[list[Anchor]]:
    clusters: list[list[Anchor]] = []
    for a in anchors:
        ax, ay = a.phrase.cx, a.phrase.cy
        for c in clusters:
            if any(abs(ax - b.phrase.cx) <= radius and abs(ay - b.phrase.cy) <= radius for b in c):
                c.append(a)
                break
        else:
            clusters.append([a])
    return clusters


def labeled_fields(st: PageState, anchors: list[Anchor], p: dict, region: BBox | None = None) -> list[Anchor]:
    """Resolve each anchor's value: inline -> same cell -> adjacent cell -> right -> below."""
    pi = st.pi
    conf = p.get("confidence", {})
    anchor_ids = {a.phrase.pid for a in anchors}
    used: set[int] = set()
    max_cell = p.get("max_cell_frac", {"w": 0.5, "h": 0.25})
    span = (max_cell.get("w", 0.5) * pi.page_w, max_cell.get("h", 0.25) * pi.page_h)
    gap_right = p.get("value_gap_right_frac", 0.12) * pi.page_w
    gap_below = p.get("value_gap_below_lines", 2.5)
    pool = [ph for ph in st.free() if ph.pid not in anchor_ids
            and (region is None or contains_point(region, ph.cx, ph.cy, tol=2.0))]

    def avail(cands):
        return [c for c in cands if c.pid not in used]

    for a in anchors:
        b = a.phrase.bbox
        if pi.segments:
            a.cell = pi.segments.cell_of(a.phrase.cx, a.phrase.cy, pi.bounds, span)
        if a.inline_value:
            a.value = a.inline_value
            a.value_bbox = a.phrase.tail_bbox(len(a.inline_value.split()))
            a.method, a.confidence = "inline", conf.get("inline", 0.85)
        else:
            chosen: list[Phrase] = []
            if a.cell:
                in_cell = avail([c for c in pool if contains_point(a.cell, c.cx, c.cy)
                                 and (c.bbox[0] >= b[2] - 1 or c.bbox[1] >= b[3] - 1)])
                if in_cell:
                    chosen, a.method, a.confidence = in_cell, "cell", conf.get("cell", 0.9)
                else:  # walk right across (possibly empty) cells, then try the cell below
                    nxt, steps = a.cell, int(p.get("max_adjacent_cells", 2))
                    for _ in range(steps):
                        nxt = pi.segments.cell_of(nxt[2] + 1.5, a.phrase.cy, pi.bounds, span)
                        if not nxt:
                            break
                        adj = avail([c for c in pool if contains_point(nxt, c.cx, c.cy)])
                        if any(c.pid in anchor_ids for c in st.pi.phrases if contains_point(nxt, c.cx, c.cy)):
                            break  # the next cell holds another label
                        if adj:
                            chosen, a.method, a.confidence = adj, "adjacent_cell", conf.get("adjacent_cell", 0.85)
                            break
                    if not chosen and p.get("allow_below_cell", False):
                        below_cell = pi.segments.cell_of(a.phrase.cx, a.cell[3] + 1.5, pi.bounds, span)
                        if below_cell:
                            adj = avail([c for c in pool if contains_point(below_cell, c.cx, c.cy)])
                            if adj and not any(c.pid in anchor_ids for c in adj):
                                chosen, a.method, a.confidence = adj, "below_cell", conf.get("below", 0.7)
            if not chosen and not a.cell:
                right = avail([c for c in pool if y_overlap(c.bbox, b) >= 0.5 and c.bbox[0] >= b[2] - 1
                               and c.bbox[0] - b[2] <= gap_right])
                if right:
                    right.sort(key=lambda c: c.bbox[0])
                    chosen, a.method, a.confidence = [right[0]], "right", conf.get("right", 0.75)
            if not chosen and not a.cell:
                below = avail([c for c in pool if c.bbox[1] >= b[3] - 1 and c.bbox[1] - b[3] <= gap_below * a.phrase.h
                               and (x_overlap(c.bbox, b) > 0 or abs(c.bbox[0] - b[0]) <= a.phrase.h)])
                if below:
                    below.sort(key=lambda c: c.bbox[1])
                    chosen, a.method, a.confidence = [below[0]], "below", conf.get("below", 0.7)
            if chosen and a.rule.get("multiline") and a.method in ("right", "below"):
                last = chosen[-1]
                while True:
                    nxt_line = avail([c for c in pool if c not in chosen and c.bbox[1] >= last.bbox[3] - 1
                                      and c.bbox[1] - last.bbox[3] <= 0.8 * last.h and x_overlap(c.bbox, last.bbox) > 0])
                    if not nxt_line:
                        break
                    last = min(nxt_line, key=lambda c: c.bbox[1])
                    chosen.append(last)
            if chosen:
                chosen.sort(key=lambda c: (round(c.bbox[1]), c.bbox[0]))
                if not a.rule.get("multiline") and a.method in ("cell", "adjacent_cell"):
                    first_row = [c for c in chosen if y_overlap(c.bbox, chosen[0].bbox) >= 0.5]
                    chosen = first_row
                a.value_phrases = chosen
                a.value = norm_space(" ".join(c.text for c in chosen))
                a.value_bbox = union(c.bbox for c in chosen)
                used.update(c.pid for c in chosen)
        if a.value and a.rule.get("value_check") and not rx(a.rule["value_check"], "i").search(a.value):
            a.confidence *= conf.get("check_failed_factor", 0.5)
            a.rule = {**a.rule, "_check_failed": True}
    return [a for a in anchors if a.value]


def read_title_block(st: PageState) -> Item | None:
    rules = st.ruleset("title_block")
    p = params(rules)
    pi = st.pi
    field_rules = of_kind(rules, "field", default_kind="field")
    anchors = find_anchors(st, field_rules, int(p.get("max_label_words", 4)))
    if not anchors:
        return None
    region = frac_box(p.get("search_region", {"x0": 0.45, "y0": 0.5, "x1": 1, "y1": 1}), pi.page_w, pi.page_h)
    min_anchors = int(p.get("min_anchors", 2))
    preferred = [a for a in anchors if contains_point(region, a.phrase.cx, a.phrase.cy)]
    if len({a.field for a in preferred}) >= min_anchors:
        chosen = preferred
        located = "preferred_region"
    else:
        radius = p.get("cluster_radius_frac", 0.25) * max(pi.page_w, pi.page_h)
        clusters = sorted(_cluster(anchors, radius), key=lambda c: -len({a.field for a in c}))
        chosen = clusters[0] if clusters else []
        located = "densest_cluster"
        if len({a.field for a in chosen}) < min_anchors:
            return None
    chosen.sort(key=lambda a: (a.phrase.bbox[1], a.phrase.bbox[0]))
    resolved = labeled_fields(st, chosen, p)
    # one value per field: best confidence, then the first (top-most)
    best: dict[str, Anchor] = {}
    for a in resolved:
        if a.field not in best or a.confidence > best[a.field].confidence:
            best[a.field] = a
    if not best:
        return None
    boxes = [a.phrase.bbox for a in chosen] + [a.value_bbox for a in best.values()] + \
            [a.cell for a in chosen if a.cell]
    tb_box = union(boxes)
    zone = Zone("title_block", "title_block", tb_box, label="Title block",
                confidence=round(min(1.0, 0.5 + 0.1 * len(best)), 2),
                detector="rules:title_block", meta={"located": located, "n_fields": len(best)})
    st.zones.append(zone)
    st.claim([a.phrase for a in chosen])
    for a in best.values():
        st.claim(a.value_phrases)
    fields = {}
    for f, a in best.items():
        fields[f] = {"value": a.value, "label": norm_space(a.phrase.text) if not a.inline_value else a.rule.get("label"),
                     "bbox": a.value_bbox, "label_bbox": a.phrase.bbox, "confidence": round(a.confidence, 3),
                     "method": a.method, "rule": a.rule.get("_rule"),
                     **({"check_failed": True} if a.rule.get("_check_failed") else {})}
    st.fields.update({f: v["value"] for f, v in fields.items()})
    text = "\n".join(f"{f}: {v['value']}" for f, v in fields.items())
    item = Item("title_block", title=fields.get("title", {}).get("value") or "Title block", text=text,
                structured={**{f: v["value"] for f, v in fields.items()},
                            "fields": {f: {**{k: v[k] for k in v if k not in ("bbox", "label_bbox")},
                                           "bbox": nbox(v["bbox"], pi)} for f, v in fields.items()}},
                bbox=tb_box, confidence=zone.confidence, zone="title_block",
                evidence=[(v["bbox"], f"{v.get('label') or f}: {v['value']}") for v in fields.values() if v["bbox"]],
                meta={"field_bboxes": {f: v["bbox"] for f, v in fields.items()}})
    st.items.append(item)
    return item
