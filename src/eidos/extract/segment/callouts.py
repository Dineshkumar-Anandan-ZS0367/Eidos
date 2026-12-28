"""Callouts that bind views and sheets (ruleset `callout_patterns`). Pure: phrases + view zones in, callouts out.

    callouts = find_callouts(st, views, circles, rules)

Kinds:
  section_cut   a letter / number printed exactly `cut_marker_count` times inside one view, matching the cut
                id of a section view ("A" ... "A" on the plan + view "SECTION A-A")
  view_ref      SEE DETAIL A / SEE SECTION B-B / A/7-31-0021 / a detail bubble (id inside a small circle,
                optionally a sheet or document number under it = split bubble)
  note_ref      NOTE 3 / SEE NOTE 3 / AS PER NOTE NO. 3 (inside a view)
  continuation  MATCH LINE / CONT. ON SHEET n / off-page connector "TO <doc no>"
Callouts become `callout` objects (subtype = kind); the bindings and the cross-sheet pass turn them into edges.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from eidos.extract.readers._layout import (
    BBox,
    Phrase,
    contains_point,
    norm_space,
    of_kind,
    params,
    rx,
    span_words,
    union,
)
from eidos.extract.readers.base import PageState


@dataclass
class Callout:
    kind: str  # section_cut | view_ref | note_ref | continuation
    text: str
    bbox: BBox
    rule: str
    view_key: str | None = None  # leaf view holding the callout
    target_view_id: str | None = None
    target_doc: str | None = None
    note_number: str | None = None
    continuation: str | None = None
    boxes: list[BBox] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


def norm_doc(s: str | None, cfg: dict | None = None) -> str | None:
    if not s:
        return None
    cfg = cfg or {}
    t = s.upper() if cfg.get("upper", True) else s
    t = re.sub(cfg.get("remove", r"\s"), "", t)
    return t.strip(".,;:") or None


def norm_view_id(s: str | None) -> str | None:
    if not s:
        return None
    t = re.sub(r"[\s\"'“”‘’]", "", s.upper()).replace("–", "-")
    return t or None


def _leaf(views: Sequence, x: float, y: float):
    hits = [v for v in views if contains_point(v.bbox, x, y, tol=0.5)]
    return min(hits, key=lambda v: (v.bbox[2] - v.bbox[0]) * (v.bbox[3] - v.bbox[1])) if hits else None


def find_callouts(st: PageState, views: Sequence, circles: Sequence[BBox], rules: list[dict],
                  cut_ids: set[str] | None = None, view_ids: set[str] | None = None) -> list[Callout]:
    """`views`: objects with .key and .bbox (view zones). `cut_ids`: cut ids of the section views on the page;
    `view_ids`: view ids on the page (a bubble without a sheet number is only a callout when it names one of
    them - instrument bubbles on P&IDs are not view references)."""
    p = params(rules)
    pats = sorted(of_kind(rules, "pattern"), key=lambda r: r.get("priority", 100))
    excl = [z.bbox for z in st.zones if z.kind in (p.get("exclude_zones") or [])]
    phrases = [ph for ph in st.pi.phrases if not any(contains_point(b, ph.cx, ph.cy) for b in excl)]
    out: list[Callout] = []
    used: set[int] = set()
    cut_ids = {norm_view_id(c) for c in (cut_ids or set()) if c}
    view_ids = {norm_view_id(c) for c in (view_ids or set()) if c}

    # ---- section-cut marker pairs
    mk = rx(p.get("cut_marker_regex", r"^[A-Z]{1,2}$|^\d{1,2}$"))
    lo, hi = (p.get("cut_marker_count") or [2, 2])[:2]
    groups: dict[tuple[str, str], list[Phrase]] = defaultdict(list)
    for ph in phrases:
        t = norm_space(ph.text).upper()
        if mk.match(t):
            v = _leaf(views, ph.cx, ph.cy)
            if v is not None:
                groups[(v.key, t)].append(ph)
    for (vkey, t), phs in sorted(groups.items()):
        if t in cut_ids and lo <= len(phs) <= hi:
            boxes = [ph.bbox for ph in phs]
            out.append(Callout("section_cut", t, union(boxes), "cut_marker_pair", vkey,  # type: ignore[arg-type]
                               target_view_id=t, boxes=boxes, meta={"markers": len(phs)}))
            used.update(ph.pid for ph in phs)

    # ---- bubbles: an id inside a small closed curve (+ an optional sheet / document number under it)
    id_rx = rx(p.get("bubble_id_regex", r"^[A-Z0-9]{1,3}$"))
    doc_rx = rx(p.get("bubble_doc_regex", r"^\d-\d{2}-\d{4}$"), "i")
    for c in sorted(circles, key=lambda b: (b[1], b[0])):
        inside = [ph for ph in phrases if ph.pid not in used and contains_point(c, ph.cx, ph.cy)]
        if not inside:
            continue
        inside.sort(key=lambda ph: ph.cy)
        top = norm_space(inside[0].text).upper()
        if not id_rx.match(top):
            continue
        doc = None
        if len(inside) > 1 and doc_rx.match(norm_space(inside[1].text)):
            doc = norm_space(inside[1].text)
        if doc is None and top not in view_ids:
            continue
        v = _leaf(views, (c[0] + c[2]) / 2, (c[1] + c[3]) / 2)
        text = top + (f"/{doc}" if doc else "")
        out.append(Callout("view_ref", text, c, "detail_bubble" if not doc else "split_bubble_drawn",
                           v.key if v else None, target_view_id=top, target_doc=doc, boxes=[c],
                           meta={"bubble": True}))
        used.update(ph.pid for ph in inside[:2])

    # ---- text patterns
    for ph in phrases:
        if ph.pid in used:
            continue
        text = norm_space(ph.text)
        taken: list[tuple[int, int]] = []
        for r in pats:
            then = r.get("then") or {}
            for m in rx(r["pattern"], r.get("flags", "")).finditer(text):
                if any(m.start() < b and a < m.end() for a, b in taken):
                    continue
                kind = then.get("callout")
                words = span_words(ph, m.start(), m.end())
                box = union(w.bbox for w in words) or ph.bbox
                v = _leaf(views, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
                if kind == "note_ref" and p.get("note_ref_require_view", True) and v is None:
                    continue
                gd = m.groupdict()
                out.append(Callout(kind, norm_space(m.group(0)), box, r.get("id"), v.key if v else None,
                                   target_view_id=norm_view_id(gd.get("id")), target_doc=gd.get("doc"),
                                   note_number=gd.get("num"), continuation=then.get("continuation"), boxes=[box],
                                   meta={"phrase": text[:200], **({"direction": gd["dir"].upper()}
                                                                  if gd.get("dir") else {})}))
                taken.append((m.start(), m.end()))
    out = out[: int(p.get("max_callouts", 400))]
    out.sort(key=lambda c: (c.bbox[1], c.bbox[0], c.kind))
    return out
