"""Multi-drawing sheet segmentation: split one engineering sheet into its views / panels and bind them.

    sheet = segment_sheet(st, drawing_area_zone, drawing_type)   # after title block / tables / notes claimed
    edges = bind.sheet_bindings(st.zones, st.items, params)
    acc   = account_page(st, sheet)                              # every word / ink blob -> one leaf zone

Signals (signals.py, raster.py): vector frames, ink clusters on a ~100 dpi render (the only signal on scans),
label anchors (labels.py), Docling picture boxes and an optional VLM layout pass (PageInput.extra_candidates).
Fusion (fuse.py) scores, merges, suppresses and nests candidates, attaches labels and classifies the content.
Each panel becomes a `view` zone (parent: the drawing area or the enclosing view) + a `drawing_view` item;
callouts (callouts.py) become `callout` items. Every threshold / pattern lives in the rulesets
`sheet_segmentation`, `view_labels` and `callout_patterns`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from eidos.extract.readers._layout import (
    BBox,
    area,
    contains_point,
    norm_space,
    of_kind,
    params,
    rows_of,
    rx,
    union,
)
from eidos.extract.readers.base import Item, PageState, Zone, nbox
from eidos.extract.segment.callouts import Callout, find_callouts, norm_doc
from eidos.extract.segment.fuse import Panel, fuse
from eidos.extract.segment.labels import Label, find_labels
from eidos.extract.segment.signals import Candidate, needs_vlm_layout, vector_frames
from eidos.registry.rules import evaluate_first

log = logging.getLogger(__name__)

__all__ = ["SheetResult", "account_page", "seg_params", "segment_sheet"]


@dataclass
class SheetResult:
    panels: list[Panel]
    labels: list[Label]
    callouts: list[Callout]
    stats: dict = field(default_factory=dict)
    body: object = None  # raster ink without long rules (numpy) - for accounting
    lines: object = None  # long rules (sheet border)
    raster: object = None
    border: BBox | None = None


def seg_params(st: PageState) -> dict:
    return {**params(st.ruleset("view_labels")), **params(st.ruleset("sheet_segmentation"))}


def _zone_boxes(z: Zone) -> list[BBox]:
    return [tuple(b) for b in z.meta.get("boxes") or []] or [z.bbox]  # type: ignore[misc]


def _features(st: PageState, pn: Panel, ink, raster, drawing_type: str | None, item_rx) -> dict:
    b = pn.bbox
    phs = [ph for ph in st.pi.phrases if contains_point(b, ph.cx, ph.cy)]
    words = [w for ph in phs for w in ph.words]
    text_area = sum((w.x1 - w.x0) * (w.y1 - w.y0) for w in words)
    w_, h_ = b[2] - b[0], b[3] - b[1]
    hs = {round(s[1]) for s in st.pi.segments.h if b[0] - 2 <= s[0] and s[2] <= b[2] + 2 and b[1] <= s[1] <= b[3]
          and s[2] - s[0] >= 0.5 * w_}
    vs = {round(s[0]) for s in st.pi.segments.v if b[1] - 2 <= s[1] and s[3] <= b[3] + 2 and b[0] <= s[0] <= b[2]
          and s[3] - s[1] >= 0.5 * h_}
    grid_h, grid_v = len(hs), len(vs)
    if not (grid_h or grid_v) and raster is not None and ink is not None:
        from eidos.extract.segment.raster import line_counts

        grid_h, grid_v = line_counts(ink, raster, b)
    numbered = 0
    if item_rx is not None:
        for row in rows_of(phs):
            if item_rx.match(norm_space(" ".join(ph.text for ph in row))):
                numbered += 1
    return {"label_type": pn.label.view_type if pn.label else None, "drawing_type": drawing_type,
            "grid_h": grid_h, "grid_v": grid_v, "numbered_rows": numbered, "n_words": len(words),
            "text_share": round(text_area / area(b), 4) if area(b) else 0.0, "framed": pn.framed}


def segment_sheet(st: PageState, area_zone: Zone, drawing_type: str | None = None) -> SheetResult:
    p = seg_params(st)
    pi = st.pi
    W, H = pi.page_w, pi.page_h
    m = float(p.get("margin_frac", 0.008))
    inner: BBox = (m * W, m * H, (1 - m) * W, (1 - m) * H)
    claimed = [z for z in st.zones if z.kind in (p.get("claimed_zone_kinds") or [])]

    # ---- 1. vector frames (+ frames that belong to claimed zones: the zone grows to its frame)
    frames, borders, zone_frames = vector_frames(pi.rects, W, H, claimed, p)
    for key, fr in zone_frames.items():
        z = st.zone(key)
        if z is not None:
            z.meta["frame_bbox"] = nbox(fr, pi)
            z.bbox = union([z.bbox, fr])  # type: ignore[assignment]

    # ---- 2. label anchors
    labels = find_labels(st, st.ruleset("view_labels"), inner)

    # ---- 3. ink clusters
    clusters, body, lines, ink = [], None, None, None
    r = pi.raster
    if r is not None:
        from eidos.extract.segment.raster import binarize, ink_clusters, split_long_lines

        ink = binarize(r, int(p.get("binarize_threshold", 200)))
        body, lines = split_long_lines(ink, float(p.get("long_line_frac", 0.9)))
        masks = [b for z in claimed for b in _zone_boxes(z)]
        clusters = ink_clusters(r, body, masks, p, within=inner)

    cands = list(frames) + [Candidate(c.bbox, {"ink": 1.0}, list(c.members), meta={"ink": c.ink})
                            for c in clusters] + list(pi.extra_candidates)
    panels = fuse(cands, labels, p, W, H, area_zone.bbox)

    # ---- 4. content classification
    item_rx = None
    note_p = params(st.ruleset("notes"))
    if note_p.get("item_regex"):
        item_rx = rx(note_p["item_regex"], note_p.get("item_flags", ""))
    cls_rules = of_kind(st.ruleset("sheet_segmentation"), "classify")
    for pn in panels:
        pn.features = _features(st, pn, ink, r, drawing_type, item_rx)
        res = evaluate_first(cls_rules, pn.features) or {}
        pn.subtype = res.get("subtype") or "panel"
        pn.classify_rule = res.get("_rule")

    # ---- 5. zones + drawing_view items; the drawing area holds every view
    if panels:
        area_zone.bbox = union([area_zone.bbox] + [pn.bbox for pn in panels if pn.parent is None])  # type: ignore
    for pn in panels:
        lab = pn.label
        meta = {"view_id": pn.view_id, "cut_id": pn.cut_id, "scale": pn.scale, "signals": pn.signals,
                "score": pn.score, "status": pn.status, "attach": pn.attach, "framed": pn.framed,
                "parent_view": pn.parent, "depth": pn.depth, "classify_rule": pn.classify_rule,
                "label_rule": lab.rule if lab else None, "underline": lab.underline if lab else False,
                "label_bbox": nbox(lab.full_bbox, pi) if lab else None, "features": pn.features}
        st.zones.append(Zone(pn.key, "view", pn.bbox, label=pn.name, subtype=pn.subtype,
                             confidence=pn.score, detector="segment:" + "+".join(sorted(pn.signals)),
                             meta=meta, parent=pn.parent or area_zone.key))
        if lab is not None:
            st.claim(lab.phrases)
        ev = [(lab.bbox, lab.text)] if lab else [(pn.bbox, pn.name)]
        if lab and lab.scale:
            ev.append((lab.full_bbox, f"SCALE {lab.scale}"))
        st.items.append(Item(
            "drawing_view", subtype=pn.subtype, title=pn.name,
            text=pn.name + (f" (SCALE {pn.scale})" if pn.scale else ""),
            structured={"view_id": pn.view_id, "label": lab.text if lab else None, "name": pn.name,
                        "scale": pn.scale, "signals": pn.signals, "score": pn.score, "status": pn.status,
                        "view_type": pn.subtype, "cut_id": pn.cut_id, "parent_view": pn.parent,
                        "bbox": nbox(pn.bbox, pi), "label_bbox": nbox(lab.full_bbox, pi) if lab else None},
            bbox=pn.bbox, confidence=pn.score, zone=pn.key, evidence=ev,
            meta={"status": "candidate" if pn.status == "candidate" else "observed"}))

    # ---- 6. callouts
    views = [z for z in st.zones if z.kind == "view"]
    cut_ids = {pn.cut_id for pn in panels if pn.subtype == "section" and pn.cut_id}
    view_ids = {pn.view_id for pn in panels if pn.view_id}
    cp = params(st.ruleset("callout_patterns"))
    callouts = find_callouts(st, views, pi.circles, st.ruleset("callout_patterns"), cut_ids, view_ids)
    for c in callouts:
        doc_n = norm_doc(c.target_doc, cp.get("doc_normalize"))
        st.items.append(Item(
            "callout", subtype=c.kind, title=c.text, text=c.text,
            structured={"kind": c.kind, "rule": c.rule, "view_key": c.view_key, "target_view_id": c.target_view_id,
                        "target_doc": c.target_doc, "target_doc_normalized": doc_n, "note_number": c.note_number,
                        "continuation": c.continuation, "markers": c.meta.get("markers"),
                        "direction": c.meta.get("direction"), "bbox": nbox(c.bbox, pi),
                        "marker_bboxes": [nbox(b, pi) for b in c.boxes] if len(c.boxes) > 1 else None},
            bbox=c.bbox, confidence=0.8 if c.kind != "section_cut" else 0.7, zone=c.view_key,
            evidence=[(b, c.text) for b in c.boxes], meta={"boxes": c.boxes}))

    stats = {"n_frames": len(frames), "n_ink_clusters": len(clusters), "n_labels": len(labels),
             "n_panels": len(panels), "n_unlabelled": sum(1 for pn in panels if pn.label is None),
             "n_callouts": len(callouts), "borders": len(borders),
             "raster": bool(r is not None), "extra_candidates": len(pi.extra_candidates)}
    if r is not None and body is not None:
        tot = int((body > 0).sum())
        inside = 0
        if tot:
            import numpy as np

            covered = np.zeros(body.shape, dtype=bool)
            for pn in panels:
                x0, y0, x1, y1 = r.to_px(pn.bbox)
                covered[y0:y1, x0:x1] = True
            for z in claimed:
                for b in _zone_boxes(z):
                    x0, y0, x1, y1 = r.to_px(b)
                    covered[y0:y1, x0:x1] = True
            inside = int(((body > 0) & covered).sum())
        stats["panel_ink_coverage"] = round(inside / tot, 4) if tot else 1.0
        stats["needs_vlm_layout"] = needs_vlm_layout(len(frames), len(clusters), stats["panel_ink_coverage"], p)
    return SheetResult(panels, labels, callouts, stats, body, lines, r, borders[0] if borders else None)


# ---------------------------------------------------------------------------------------------- accounting
def account_page(st: PageState, sheet: SheetResult | None) -> dict:
    """Assign every word and ink blob to exactly one leaf zone; the rest becomes a `residual` zone (+ a
    `residual_text` item with the residual words). Returns the coverage record for upsert_coverage."""
    p = {**params(st.ruleset("sheet_segmentation"))}
    pi = st.pi
    kinds = set(p.get("accounting_zone_kinds") or [])
    leaves = [z for z in st.zones if z.kind in kinds and z.kind != "border"]
    W, H = pi.page_w, pi.page_h

    def owner(x: float, y: float) -> Zone | None:
        best = None
        for z in leaves:
            for b in _zone_boxes(z):
                if contains_point(b, x, y, tol=0.5) and (best is None or area(b) < best[0]):
                    best = (area(b), z)
        return best[1] if best else None

    # ---- words
    by_zone: dict[str, int] = {}
    residual_phrases = []
    word_owner: dict[int, str] = {}
    for ph in pi.phrases:
        z = owner(ph.cx, ph.cy)
        if z is None:
            residual_phrases.append(ph)
            continue
        by_zone[z.key] = by_zone.get(z.key, 0) + len(ph.words)
        word_owner[ph.pid] = z.key
    n_words = sum(len(ph.words) for ph in pi.phrases)
    n_res_words = sum(len(ph.words) for ph in residual_phrases)

    # ---- ink
    ink_acc = None
    if sheet is not None and sheet.raster is not None and sheet.body is not None:
        from eidos.extract.segment.raster import account_ink

        ink_acc = account_ink(sheet.raster, sheet.body, sheet.lines, [(z.key, _zone_boxes(z)) for z in leaves])
        if ink_acc.border:
            bb = sheet.border or (0.0, 0.0, W, H)
            st.zones.append(Zone("border", "border", bb, label="Sheet border", confidence=0.9,
                                 detector="segment:long_lines", meta={"ink_px": ink_acc.border}))

    # ---- residual zone + residual text
    res_boxes = [ph.bbox for ph in residual_phrases]
    max_boxes = int(p.get("max_residual_boxes", 60))
    ink_boxes = ink_acc.residual_boxes[:max_boxes] if ink_acc and ink_acc.residual else []
    gaps: list[dict] = []
    if res_boxes or ink_boxes:
        rb = union(res_boxes + ink_boxes)
        st.zones.append(Zone("residual", "residual", rb, label="Residual", confidence=None,
                             detector="segment:accounting",
                             meta={"words": n_res_words, "ink_px": ink_acc.residual if ink_acc else 0,
                                   "boxes": [[round(v, 2) for v in b] for b in (res_boxes + ink_boxes)[:max_boxes]]}))
    if residual_phrases and n_res_words >= int(p.get("residual_min_words", 1)):
        rows = rows_of(residual_phrases)
        text = "\n".join(" ".join(ph.text for ph in row) for row in rows)
        st.items.append(Item("residual_text", title="Residual text", text=text,
                             structured={"n_words": n_res_words, "n_phrases": len(residual_phrases),
                                         "bboxes": [nbox(b, pi) for b in res_boxes[:max_boxes]]},
                             bbox=union(res_boxes), confidence=1.0, zone="residual",
                             evidence=[(ph.bbox, ph.text) for ph in residual_phrases[:max_boxes]]))
        gaps.append({"kind": "residual_words", "detail": f"{n_res_words} words outside every zone",
                     "count": n_res_words, "sample": [ph.text for ph in residual_phrases[:10]]})
    views = [z for z in st.zones if z.kind == "view"]
    unl = [z for z in views if (z.meta or {}).get("status") == "candidate"]
    assigned = sum(by_zone.values()) + n_res_words  # every word: one leaf zone or the residual
    metrics = {"word_coverage": round(assigned / n_words, 4) if n_words else 1.0,
               "word_zone_coverage": round((n_words - n_res_words) / n_words, 4) if n_words else 1.0,
               "n_words": n_words, "residual_words": n_res_words, "n_views": len(views),
               "n_unlabelled_views": len(unl)}
    if ink_acc is not None:
        metrics.update({"ink_coverage": ink_acc.ink_coverage, "residual_ink_share": ink_acc.residual_share,
                        "ink_px": ink_acc.total, "border_ink_share": round(ink_acc.border / ink_acc.total, 4)
                        if ink_acc.total else 0.0})
        thr = float(p.get("residual_ink_review_share", 0.08))
        if ink_acc.residual_share > thr:
            gaps.append({"kind": "residual_ink", "detail": f"{ink_acc.residual_share:.1%} of the ink is outside "
                         f"every zone", "share": ink_acc.residual_share,
                         "bbox": nbox(union(ink_boxes), pi) if ink_boxes else None})
    else:
        metrics.update({"ink_coverage": None, "residual_ink_share": None})
    if unl:
        gaps.append({"kind": "unlabelled_views", "detail": f"{len(unl)} panels without a label",
                     "count": len(unl), "views": [z.label for z in unl]})
    per_view_words = {z.key: by_zone.get(z.key, 0) for z in views}
    return {"metrics": metrics, "gaps": gaps, "by_zone_words": by_zone, "per_view_words": per_view_words,
            "by_zone_ink": ink_acc.by_zone if ink_acc else {}, "stats": sheet.stats if sheet else {},
            "review": bool(ink_acc and ink_acc.residual_share > float(p.get("residual_ink_review_share", 0.08)))}

