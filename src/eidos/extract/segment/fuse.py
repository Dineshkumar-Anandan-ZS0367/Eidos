"""Fusion of candidate panels into views (ruleset `sheet_segmentation`).

    panels = fuse(candidates, labels, p, page_w, page_h, area_box)

1. score each candidate by its signals (weights), drop small / weak ones;
2. merge candidates of *different* signals that describe the same box (IoU or containment share), keeping
   the box of the most precise signal (bbox_priority: frame > docling > vlm > ink > label);
3. non-maximum suppression of same-signal overlaps;
4. attach labels: a label near the labelled edge of the panel that holds it names that panel; otherwise the
   nearest panel on its configured side (below / above) inside the same container; one label per panel.
   Several labels on one unframed ink panel split it by its ink blobs (side-by-side views closer than the
   gutter). Labels without any panel get a heuristic box (label-only view, status candidate);
5. drop unlabelled frame-only candidates nested in another panel (rooms, equipment outlines);
6. extend labelled panels by their label (+ scale) box and build the containment tree.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field

from eidos.extract.readers._layout import BBox, area, contains_point, union, x_overlap
from eidos.extract.segment.labels import Label
from eidos.extract.segment.signals import Candidate, iou, overlap_frac


@dataclass
class Panel:
    bbox: BBox
    signals: dict[str, float]
    members: list[BBox] = field(default_factory=list)
    framed: bool = False
    label: Label | None = None
    label_text: str | None = None  # from the VLM layout pass when no printed label was attached
    score: float = 0.0
    key: str = ""
    parent: str | None = None
    depth: int = 0
    subtype: str | None = None
    name: str = ""
    status: str = "observed"
    attach: str | None = None  # how the label was attached: edge | direction | contained | split | label_only
    features: dict = field(default_factory=dict)
    classify_rule: str | None = None

    @property
    def view_id(self) -> str | None:
        return self.label.view_id if self.label else None

    @property
    def cut_id(self) -> str | None:
        return self.label.cut_id if self.label else None

    @property
    def scale(self) -> str | None:
        return self.label.scale if self.label else None


def score_of(signals: dict[str, float], weights: dict) -> float:
    return round(min(1.0, sum(float(weights.get(k, 0.0)) * v for k, v in signals.items())), 3)


def _same_box(a: BBox, b: BBox, p: dict) -> bool:
    if iou(a, b) >= float(p.get("merge_iou", 0.55)):
        return True
    small, big = (a, b) if area(a) <= area(b) else (b, a)
    return overlap_frac(small, big) >= 0.9 and area(small) >= float(p.get("merge_containment", 0.6)) * area(big)


def merge_candidates(cands: Sequence[Candidate], p: dict) -> list[Candidate]:
    prio = {k: i for i, k in enumerate(p.get("bbox_priority") or ["frame", "docling", "vlm", "ink", "label"])}

    def rank(c: Candidate) -> tuple:
        return (min(prio.get(s, 99) for s in c.signals), -area(c.bbox), c.bbox)

    out: list[Candidate] = []
    for c in sorted(cands, key=rank):
        hosts = [o for o in out if not (set(o.signals) & set(c.signals)) and _same_box(o.bbox, c.bbox, p)]
        # two frames (or two ink clusters) are never the same panel: nesting is real
        host = max(hosts, key=lambda o: iou(o.bbox, c.bbox)) if hosts else None
        if host is None:
            out.append(Candidate(c.bbox, dict(c.signals), list(c.members), c.framed, c.label_text, dict(c.meta)))
            continue
        for k, v in c.signals.items():
            host.signals[k] = max(host.signals.get(k, 0.0), v)
        host.members.extend(c.members)
        host.framed |= c.framed
        host.label_text = host.label_text or c.label_text
    return out


def nms(cands: list[Candidate], p: dict) -> list[Candidate]:
    w = p.get("weights") or {}
    thr = float(p.get("nms_iou", 0.5))
    keep: list[Candidate] = []
    for c in sorted(cands, key=lambda c: (-score_of(c.signals, w), -area(c.bbox), c.bbox)):
        if any(iou(c.bbox, k.bbox) >= thr and not _nested(c.bbox, k.bbox) for k in keep):
            continue
        keep.append(c)
    return keep


def _nested(a: BBox, b: BBox) -> bool:
    small, big = (a, b) if area(a) <= area(b) else (b, a)
    return overlap_frac(small, big) >= 0.95 and area(small) < 0.8 * area(big)


# ---------------------------------------------------------------------------------------------- labels
def _options(lab: Label, panels: list[Panel], p: dict, page_h: float) -> list[tuple[float, int, str]]:
    """Ranked (cost, panel index, how) choices for one label. Cost = horizontal centring error (labels are
    centred on what they name) + a small gap term; a label near the labelled edge of the panel holding it
    costs only its centring error; a label merely somewhere inside a panel is the last resort."""
    max_gap = float(p.get("max_label_gap_frac", 0.08)) * page_h
    min_ov = float(p.get("label_min_x_overlap", 0.3))
    band = float(p.get("label_edge_band", 0.2))
    gap_w = float(p.get("label_gap_weight", 0.1))
    holding = [i for i, pn in enumerate(panels) if contains_point(pn.bbox, lab.cx, lab.cy)]
    container = min(holding, key=lambda i: area(panels[i].bbox)) if holding else None

    def centring(b: BBox) -> float:
        return abs(lab.cx - (b[0] + b[2]) / 2) / max(1e-3, b[2] - b[0])

    opts: list[tuple[float, int, str]] = []
    if container is not None:
        pb = panels[container].bbox
        dist = (pb[3] - lab.cy) if lab.position != "above" else (lab.cy - pb[1])
        if dist <= band * (pb[3] - pb[1]):
            opts.append((centring(pb), container, "edge"))
        else:
            opts.append((10.0 + centring(pb), container, "contained"))
    lw = max(1e-3, lab.bbox[2] - lab.bbox[0])
    for i, pn in enumerate(panels):
        if i in holding:
            continue
        if container is not None and overlap_frac(pn.bbox, panels[container].bbox) < 0.9:
            continue  # a label inside a panel only names panels inside the same panel
        b = pn.bbox
        gap = (lab.bbox[1] - b[3]) if lab.position != "above" else (b[1] - lab.bbox[3])
        if gap < -0.5 * lab.h or gap > max_gap:
            continue
        ov = max(0.0, min(b[2], lab.bbox[2]) - max(b[0], lab.bbox[0])) / lw
        if ov < min_ov and not (b[0] <= lab.cx <= b[2]):
            continue
        opts.append((centring(b) + gap_w * max(0.0, gap) / lab.h, i, "direction"))
    opts.sort(key=lambda t: (t[0], -area(panels[t[1]].bbox)))
    return opts


def _split_members(panel: Panel, labs: list[Label]) -> dict[int, list[BBox]]:
    """Assign the panel's ink blobs to its labels. Side by side labels own the x-interval between the
    mid-points of their neighbours, stacked labels the y-interval above them (below for labels above);
    a blob spanning two intervals (a shared dimension line) is clipped into both."""
    big = 0.8 * area(panel.bbox)
    mem = [m for m in panel.members if area(m) < big]
    out: dict[int, list[BBox]] = {i: [] for i in range(len(labs))}
    if not mem:
        return out
    hmax = max(lab.h for lab in labs)
    same_band = max(lab.cy for lab in labs) - min(lab.cy for lab in labs) <= 6 * hmax
    axis = 0 if same_band else 1
    order = sorted(range(len(labs)), key=lambda i: labs[i].cx if same_band else labs[i].cy)
    centres = [labs[i].cx if same_band else labs[i].cy for i in order]
    if same_band:
        cuts = [(centres[k] + centres[k + 1]) / 2 for k in range(len(centres) - 1)]
    else:  # a label names what is above it (below it for labels above the panel)
        above = labs[0].position != "above"
        cuts = [labs[order[k]].bbox[3] if above else labs[order[k + 1]].bbox[1] for k in range(len(order) - 1)]
    lo = [panel.bbox[axis]] + cuts
    hi = cuts + [panel.bbox[axis + 2]]
    for m in mem:
        for k, i in enumerate(order):
            a0, a1 = max(m[axis], lo[k]), min(m[axis + 2], hi[k])
            if a1 - a0 <= 0:
                continue
            clipped = list(m)
            clipped[axis], clipped[axis + 2] = a0, a1
            out[i].append(tuple(clipped))  # type: ignore[arg-type]
    return out


def _assign_members(panel: Panel, labs: list[Label], p: dict) -> tuple[dict[int, list[BBox]], list[BBox]]:
    """2-D split of one ink panel among the labels inside it (views in a grid, bridged by dimension lines).

    A label names the drawing directly above it (below it for labels above the panel): each ink blob goes to
    the label under it with the smallest vertical gap + `label_column_weight` x horizontal offset. A blob that
    is mostly label ink (text + underline) stays with that label. A wide blob (a shared dimension line) that
    spans the centres of several labels in the row under it is cut between those labels.
    Returns ({label index: boxes}, unassigned boxes)."""
    big = 0.8 * area(panel.bbox)
    mem = [m for m in panel.members if area(m) < big]
    out: dict[int, list[BBox]] = {i: [] for i in range(len(labs))}
    rest: list[BBox] = []
    col_w = float(p.get("label_column_weight", 3.0))
    row_tol = float(p.get("label_row_lines", 2.0))

    def below(lab: Label) -> bool:
        return lab.position != "above"

    def gap(m: BBox, lab: Label) -> float | None:
        # the drawing starts above its title (a leader may run down past it); gap 0 when they overlap
        if below(lab):
            return None if m[1] >= lab.bbox[1] else max(0.0, lab.bbox[1] - m[3])
        return None if m[3] <= lab.bbox[3] else max(0.0, m[1] - lab.bbox[3])

    def dx(m: BBox, lab: Label) -> float:
        return max(0.0, m[0] - lab.bbox[2], lab.bbox[0] - m[2])

    for m in mem:
        own = [i for i, lab in enumerate(labs) if overlap_frac(m, lab.full_bbox) >= 0.5]
        if own:
            out[own[0]].append(m)
            continue
        opts = [(g + col_w * dx(m, lab), g, i) for i, lab in enumerate(labs) if (g := gap(m, lab)) is not None]
        if not opts:
            rest.append(m)
            continue
        _c, _g0, i0 = min(opts)
        # the row of labels nearest under (over) this blob; a blob across several of their centres is cut
        h = labs[i0].h
        row = sorted((i for _c, g, i in opts if abs(labs[i].cy - labs[i0].cy) <= row_tol * h
                      and m[0] <= labs[i].cx <= m[2]), key=lambda i: labs[i].cx)
        if len(row) < 2:
            out[i0].append(m)
            continue
        cuts = [m[0]] + [(labs[a].cx + labs[b].cx) / 2 for a, b in itertools.pairwise(row)] + [m[2]]
        for k, i in enumerate(row):
            if cuts[k + 1] > cuts[k]:
                out[i].append((cuts[k], m[1], cuts[k + 1], m[3]))
    return out, rest


def attach_labels(panels: list[Panel], labels: Sequence[Label], p: dict, page_h: float) -> list[Label]:
    """Attach labels to panels in place (may split panels). Returns the labels left without a panel."""
    opts = {id(lab): _options(lab, panels, p, page_h) for lab in labels}
    first: dict[int, list[Label]] = {}
    for lab in labels:
        if opts[id(lab)]:
            first.setdefault(opts[id(lab)][0][1], []).append(lab)
    # an ink panel (several views merged by dimension lines / leaders) is split among ALL labels inside it,
    # not only those whose best choice it is - otherwise a neighbour's label grabs the rest of the grid
    for i, pn in enumerate(panels):
        if not pn.members or pn.framed:
            continue
        inside = [lab for lab in labels if contains_point(pn.bbox, lab.cx, lab.cy)]
        if len(inside) >= 2:
            seen = {id(lab) for lab in inside}
            for labs in first.values():
                labs[:] = [lab for lab in labs if id(lab) not in seen]
            first[i] = inside
    # several labels whose best panel is one unframed (or unlabelled framed) ink panel -> split it
    split_done: set[int] = set()
    new_panels: list[Panel] = []
    for pi, labs in first.items():
        pn = panels[pi]
        if len(labs) < 2 or not pn.members:
            continue
        if pn.framed:
            groups, rest_mem = _split_members(pn, labs), []
        else:
            groups, rest_mem = _assign_members(pn, labs, p)
        if sum(1 for g in groups.values() if g) < 2:
            continue
        split_done.add(pi)
        if rest_mem:  # ink of the merged panel that no label names stays one unlabelled panel
            new_panels.append(Panel(union(rest_mem), dict(pn.signals), rest_mem, False, attach="split_rest"))
        for k, lab in enumerate(labs):
            mem = groups[k]
            if not mem:
                continue
            sub = Panel(union(mem), dict(pn.signals), mem, False, label=lab, attach="split")  # type: ignore[arg-type]
            new_panels.append(sub)
            lab_done = id(lab)
            opts[lab_done] = []
    keep = [pn for i, pn in enumerate(panels) if not (i in split_done and not pn.framed)]
    for i in split_done:
        if panels[i].framed:
            panels[i].members = []
    panels[:] = keep + new_panels
    assigned = {id(pn.label) for pn in new_panels}
    # recompute options against the final panel list for the remaining labels
    rest = [lab for lab in labels if id(lab) not in assigned]
    choices = sorted(((c, n, lab, i, how) for n, lab in enumerate(rest)
                      for c, i, how in _options(lab, panels, p, page_h)), key=lambda t: (t[0], t[1]))
    taken: set[int] = {i for i, pn in enumerate(panels) if pn.label is not None}
    done: set[int] = set()
    for _c, _n, lab, i, how in choices:
        if id(lab) in done or i in taken:
            continue
        panels[i].label = lab
        panels[i].attach = how
        taken.add(i)
        done.add(id(lab))
    return [lab for lab in rest if id(lab) not in done]


def absorb_pieces(panels: list[Panel], p: dict, page_h: float) -> None:
    """An unframed view split by an internal whitespace gutter: unlabelled ink-only pieces stacked on the far
    side of a labelled unframed panel (above it for a label below) join that panel."""
    gap_max = float(p.get("absorb_gap_frac", 0.03)) * page_h
    if gap_max <= 0:
        return
    changed = True
    while changed:
        changed = False
        for lp in panels:
            if lp.label is None or lp.framed:
                continue
            below = lp.label.position != "above"
            best = None
            for u in panels:
                if u is lp or u.label is not None or u.framed or u.label_text or set(u.signals) != {"ink"}:
                    continue
                ov = max(0.0, min(u.bbox[2], lp.bbox[2]) - max(u.bbox[0], lp.bbox[0]))
                if ov < 0.5 * min(u.bbox[2] - u.bbox[0], lp.bbox[2] - lp.bbox[0]):
                    continue
                gap = (lp.bbox[1] - u.bbox[3]) if below else (u.bbox[1] - lp.bbox[3])
                if -1.0 <= gap <= gap_max and (best is None or gap < best[0]):
                    best = (gap, u)
            if best is not None:
                u = best[1]
                lp.bbox = union([lp.bbox, u.bbox])  # type: ignore[assignment]
                lp.members.extend(u.members)
                lp.attach = (lp.attach or "") + "+absorbed"
                panels.remove(u)
                changed = True
                break


def label_only_box(lab: Label, labels: Sequence[Label], panels: Sequence[Panel], area_box: BBox, p: dict) -> BBox:
    """Heuristic box for a label without a panel, bounded by neighbouring labels and existing panels."""
    b = lab.bbox
    band = float(p.get("band_lines", 6)) * lab.h
    others = [o.full_bbox for o in labels if o is not lab] + [pn.bbox for pn in panels]
    same_band = [o for o in others if not (o[3] < b[1] - band or o[1] > b[3] + band)]
    left = max([o[2] for o in same_band if o[2] <= b[0]] + [area_box[0]])
    right = min([o[0] for o in same_band if o[0] >= b[2]] + [area_box[2]])
    fb = lab.full_bbox
    if lab.position == "above":
        below = [o[1] for o in others if o[1] >= fb[3] and x_overlap(o, b) > 0]
        return (left, b[1], right, min(below + [area_box[3]]))
    above = [o[3] for o in others if o[3] <= b[1] and x_overlap(o, (left, b[1], right, b[3])) > 0]
    return (left, max(above + [area_box[1]]), right, fb[3])


# ---------------------------------------------------------------------------------------------- main
def fuse(cands: Sequence[Candidate], labels: Sequence[Label], p: dict, page_w: float, page_h: float,
         area_box: BBox) -> list[Panel]:
    w = p.get("weights") or {}
    min_area = float(p.get("min_panel_area_frac", 0.002)) * page_w * page_h
    min_side = float(p.get("min_panel_side_frac", 0.02)) * min(page_w, page_h)
    usable = [c for c in cands if area(c.bbox) >= min_area and c.bbox[2] - c.bbox[0] >= min_side
              and c.bbox[3] - c.bbox[1] >= min_side]
    merged = nms(merge_candidates(usable, p), p)
    min_score = float(p.get("min_score", 0.3))
    panels = [Panel(c.bbox, c.signals, c.members, c.framed, label_text=c.label_text, score=score_of(c.signals, w))
              for c in merged if score_of(c.signals, w) >= min_score]
    panels.sort(key=lambda pn: (round(pn.bbox[1], 1), round(pn.bbox[0], 1), -area(pn.bbox)))
    leftover = attach_labels(panels, labels, p, page_h)
    absorb_pieces(panels, p, page_h)
    # unlabelled frame-only / weak candidates nested in another panel are details of that panel's drawing
    if p.get("nested_requires_label", True):
        keep = []
        for pn in panels:
            nested_in = [o for o in panels if o is not pn and _nested(pn.bbox, o.bbox) and area(o.bbox) > area(pn.bbox)]
            covered = [o for o in panels if o is not pn and o.label is not None
                       and overlap_frac(pn.bbox, union([o.bbox, o.label.full_bbox])) >= 0.9]
            if (nested_in or covered) and pn.label is None and not pn.label_text:
                continue
            keep.append(pn)
        panels = keep
    for lab in leftover:
        box = label_only_box(lab, labels, panels, area_box, p)
        panels.append(Panel(box, {"label": 1.0}, label=lab, attach="label_only"))
    for pn in panels:
        if pn.label is not None:
            pn.signals["label"] = 1.0
            pn.bbox = union([pn.bbox, pn.label.full_bbox])  # type: ignore[assignment]
        pn.score = score_of(pn.signals, w)
    return build_tree(panels, p)


def build_tree(panels: list[Panel], p: dict) -> list[Panel]:
    """Deterministic keys (reading order) + parent links (smallest panel that contains the panel)."""
    panels.sort(key=lambda pn: (round(pn.bbox[1], 1), round(pn.bbox[0], 1), -area(pn.bbox)))
    for i, pn in enumerate(panels):
        pn.key = f"view:{i}"
    for pn in panels:
        hosts = [o for o in panels if o is not pn and area(o.bbox) > 1.1 * area(pn.bbox)
                 and overlap_frac(pn.bbox, o.bbox) >= 0.9]
        pn.parent = min(hosts, key=lambda o: area(o.bbox)).key if hosts else None
    by_key = {pn.key: pn for pn in panels}
    for pn in panels:
        d, cur = 0, pn
        while cur.parent and d < 20:
            cur = by_key[cur.parent]
            d += 1
        pn.depth = d
    n = 0
    tpl = p.get("unlabelled_name", "Panel {n}")
    for pn in panels:
        if pn.label is not None:
            pn.name = pn.label.text
            pn.status = "observed"
        else:
            if not pn.label_text:
                n += 1
            pn.name = pn.label_text or tpl.format(n=n)
            pn.status = "candidate"
    return panels
