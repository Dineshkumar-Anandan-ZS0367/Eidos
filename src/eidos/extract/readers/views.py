"""Drawing area zone, boilerplate zone and views.

Views are no longer guessed from labels alone: `read_views` runs the multi-drawing sheet segmentation
(eidos.extract.segment) - vector frames, ink clusters, label anchors, Docling / VLM boxes fused into a
containment tree of `view` zones (parent: the drawing area or the enclosing view) + `drawing_view` items +
`callout` items. It works on image-only pages too (raster signal; words may be empty).
"""

from __future__ import annotations

from eidos.extract.readers._layout import norm_space, of_kind, params, union
from eidos.extract.readers.base import PageState, Zone
from eidos.registry.rules import evaluate_first


def drawing_area(st: PageState) -> Zone:
    """Page inside the margin minus the side column / bottom band occupied by text zones."""
    p = params(st.ruleset("drawing_zones"))
    pi = st.pi
    m = p.get("margin_frac", 0.01)
    x0, y0, x1, y1 = m * pi.page_w, m * pi.page_h, (1 - m) * pi.page_w, (1 - m) * pi.page_h
    side = [z for z in st.zones if z.kind in p.get("side_zone_kinds", ["title_block", "notes", "ref_table",
                                                                       "revision_table", "legend"])]
    right_min = p.get("right_column_min_x_frac", 0.6) * pi.page_w
    right = [z for z in side if z.bbox[0] >= right_min]
    if right:
        x1 = min(x1, min(z.bbox[0] for z in right) - 1)
    bottom = [z for z in side if z not in right and z.bbox[1] >= p.get("bottom_band_min_y_frac", 0.75) * pi.page_h]
    if bottom:
        y1 = min(y1, min(z.bbox[1] for z in bottom) - 1)
    z = Zone("drawing_area", "drawing_area", (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)), label="Drawing area",
             confidence=0.6, detector="rules:drawing_zones")
    st.zones.append(z)
    return z


def read_views(st: PageState, area_zone: Zone, drawing_type: str | None = None):
    """Sheet segmentation -> view zones + drawing_view / callout items. Returns the SheetResult."""
    from eidos.extract.segment import segment_sheet

    return segment_sheet(st, area_zone, drawing_type)


def _content_anchor(st: PageState, text: str) -> bool:
    """A view title ("PLAN", "SECTION A-A") or a section heading ("NOTES:", "LEGEND") repeats on most sheets of
    a drawing set, so triage lists it as a repeated line - but it names content on this sheet, so it is never
    boilerplate."""
    from eidos.extract.segment.labels import split_scale

    t = norm_space(text)
    if any(r.search(t) for r in (getattr(st, "stop_heading_rx", None) or [])):
        return True
    rules = st.ruleset("view_labels")
    head, _scale = split_scale(t, params(rules))
    return bool(head) and evaluate_first(of_kind(rules, "label", default_kind="label"), {"text": head}) is not None


def boilerplate_zone(st: PageState) -> Zone | None:
    bp = [ph for ph in st.free() if st.is_boilerplate(ph.text) and not _content_anchor(st, ph.text)]
    if not bp:
        return None
    st.claim(bp)
    z = Zone("boilerplate", "boilerplate", union(ph.bbox for ph in bp), label="Boilerplate", confidence=0.7,
             detector="rules:drawing_zones", boilerplate=True,
             meta={"lines": [" ".join(ph.text.split()) for ph in bp][:20],
                   # the lines may sit far apart (header + footer): accounting uses the line boxes
                   "boxes": [[round(v, 2) for v in ph.bbox] for ph in bp][:200]})
    st.zones.append(z)
    return z
