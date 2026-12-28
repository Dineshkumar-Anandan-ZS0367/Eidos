"""P&ID take-off: counts of drawn piping symbols (figure-8 blinds, spacers) read from the vector drawing.

P&ID lettering in this kind of pack is drawn as outlines (no text layer), so no text stage can see it. This module
works on the PDF's vector paths, in displayed page coordinates (points):

1. **Circles**, drawn with Bezier curves or as polygons of short segments (a stem in the same path is ignored).
2. **Symbols** (legend of the P&ID set): *figure-8 blind* = two equal touching circles; *spacer* = one circle of the
   page's blind-circle size with a short straight stem. The same symbol drawn twice counts once.
3. **Text runs** from glyph-sized strokes (characters chained across dashes and inch marks; a label wrapped on two
   lines is merged when one line is a fragment), **pipes** from straight pieces chained across valve gaps and joined
   at corners / tees, **leaders** (diagonal lines from a label's text line to a pipe).
4. **Label of a symbol**: start from the pipe the symbol *interrupts* (pieces end before it and start after it, none
   spans it); walk the connected pipes; labels on the symbol's own pipe first, then by distance of the attachment
   point (leader tip / point beside an along-label). Only that one label is rendered and read by a vision model
   (`reader_provider`), then parsed as SIZE"-SERVICE-UNIT-NUMBER-CLASS.

The per-page result (symbols with size, class, unit, line number, page position and how sure the label choice is)
is the **P&ID index**, built once per document version (`build_index`, CLI `copilot-pid-index`) and cached per page.
At answer time `takeoff_for` matches a Piping count row (item words -> symbol kind, size, class, rating from the
PMS, unit scope from the sheet's location aliases) against the index; every symbol is one counted record with its
page position as evidence. Nothing here names a client, a drawing or a line: every threshold is configuration
(ruleset copilot_pid_takeoff). Absence of a symbol is never turned into zero.
"""

from __future__ import annotations

import heapq
import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from eidos.copilot.contracts import AdjudicationResult, EvidenceItem

log = logging.getLogger(__name__)

RULESET_KEY = "copilot_pid_takeoff"
ALGO_VERSION = 4  # 2: line-number lists, page symbol scale, stray characters; 3: "8" outlines, lettering scale,
#                   reference labels; 4: circles from joined arcs, labels along the pipe, same line before branches

DEFAULTS: dict = {
    "enabled": True,
    "intents": ["count"],
    "page_families": ["drawing"],  # pages of these triage families are indexed
    # which BOQ items are which symbol (words of the row's item / description)
    "item_symbols": [
        {"symbol": "figure8", "words": ["SB", "FIG 8", "FIG-8", "FIGURE 8", "SPECTACLE"]},
        {"symbol": "spacer", "words": ["SPCR", "SPACER"]},
    ],
    "row_attributes": {"size": ["size_inch", "size"], "class": ["pipe_class", "class"], "rating": ["rating"]},
    # geometry
    "circle_diameter": [1.5, 40.0],
    "circle_min_curves": 4,
    "polygon_min_segments": 8,
    "polygon_max_segment": 2.5,
    "polygon_max_rms": 0.08,
    "blind_max_diameter": 12.0,
    "blind_equal_tolerance": 0.3,
    "blind_centre_distance": [0.8, 1.25],  # x diameter
    "symbol_scale_tolerance": 0.25,
    "arc_join_tolerance": 0.3,  # circles drawn as several arc paths: arcs whose ends meet within this join
    "arc_min_coverage": 10,     # ... and must cover this many of 12 sectors round the centre  # blinds drawn at another scale (a typical-detail sketch) are not counted
    # a figure-8 drawn as ONE "8"-shaped outline (two lobes along its long side) with one lobe filled
    "outline_blind": {"aspect": [1.6, 2.4], "max_size": 20.0, "min_segments": 8, "max_segment_ratio": 0.35},
    # sheets lettered at another scale (A3 drawings): when the page's dominant lettering height is outside text_height,
    # every length below is scaled by lettering height / the middle of text_height
    "lettering_scale": True,
    "scaled_lengths": ["glyph_max", "text_height", "char_gap", "wrap_gap", "min_piece", "chain_gap", "min_chain",
                       "own_gap", "own_reach_min", "label_perp", "own_label_perp", "label_margin", "leader_length",
                       "leader_text_tolerance", "leader_tip_tolerance", "arrow_max_size", "arrow_stroke_max"],
    "spacer_size_tolerance": 0.4,
    "spacer_stem": [2.0, 12.0],
    "glyph_max": 9.6,
    "text_height": [6.0, 9.6],
    "char_gap": 18.0,
    "min_run_chars": 4,
    "min_label_chars": 10,
    "wrap_gap": 6.0,
    "min_piece": 2.0,
    "chain_gap": 30.0,
    "min_chain": 12.0,
    "own_reach": 2.5,  # x symbol diameter, across the pipe
    "own_reach_min": 14.0,  # pt: tiny symbols drawn beside their pipe (a blind on a valve stem)
    "own_gap": 30.0,   # along the pipe (flanges / valve around the symbol)
    "label_perp": 16.0,
    "own_label_perp": 32.0,  # on the symbol's own pipe the label may sit further off (the symbol is in between)
    "label_margin": 15.0,
    "leader_length": [10.0, 260.0],
    "leader_text_tolerance": 25.0,
    "leader_tip_tolerance": 4.0,
    "leader_requires_arrow": True,  # a leader ends in an arrowhead (a small filled shape at its tip)
    "arrow_max_size": 8.0,
    "arrow_stroke_max": 10.0,  # an arrowhead drawn as hatching: short strokes radiating from the tip
    "arrow_min_strokes": 3,
    "max_hops": 6,
    "label_candidates": 3,
    "review_hops": 2,  # a label found this many pipes away is a review case
    "review_symbols": ["figure8"],
    # a drawn blind (figure-8 or spacer) is the blind item the PMS lists for its line's class, size and rating
    # (approved spec mapping: BOQ item -> PMS item type); the drawn shape decides only when the PMS does not
    "classify_by_pms": True,  # symbol kinds whose counts always go to review (not yet validated enough)
    # reading
    "reader_provider": "qwen9b",
    "reader_prompt": "Transcribe the text in this image exactly, character by character. Return only that text.",
    "reader_max_side": 1400,
    "reader_concurrency": 6,
    # SIZE"-SERVICE-UNIT-NUMBER(/NUMBER...)-CLASS, matched on the text with spaces and stray marks removed; a label
    # listing several numbers stands for that many identical lines
    "line_number_pattern": r"(\d+(?:1/2)?|\d+/\d+)[\"”″'’]{1,2}-([A-Z]{1,3})-(\d{3})"
                           r"-(\d{3,5}(?:/\d{3,5})*)-([A-Z]\d{1,2}[A-Z]{1,2})",
    # a pipe labelled by reference ("LINE SIZE (5)") resolved through the sheet's own table, where the same
    # reference is printed directly above the full line number
    "reference_label_pattern": r"(LINE\s*(?:SIZE|NO|NUMBER|REF))\.?\s*[(\[]?\s*(\d{1,2}|[\u2460-\u2473])",
    "reference_header_gap": 3.0,  # x text height between a table header and its value
    "header_height_ratio": 1.6,  # table headers may be lettered larger than the text
    "reference_max_reads": 24,  # table cells read at most to resolve one reference
    # rating of a line: the predominant flange rating of its class in the PMS (spec check mapping)
    "rating_values": [150, 300, 600, 900, 1500, 2500],
}


def settings(s=None) -> tuple[dict, int | None]:
    try:
        from eidos.copilot import caches

        cfg, _rules, ver = caches.ruleset_config(RULESET_KEY, DEFAULTS, s)
        return cfg, ver
    except Exception as e:  # noqa: BLE001 - no DB / no ruleset: code defaults
        log.debug("P&ID take-off settings fallback: %s", e)
        return dict(DEFAULTS), None


# ---------------------------------------------------------------------------------------------- geometry
@dataclass
class P:
    x: float
    y: float

    def __sub__(self, o):
        return P(self.x - o.x, self.y - o.y)

    def __add__(self, o):
        return P(self.x + o.x, self.y + o.y)

    def __mul__(self, k):
        return P(self.x * k, self.y * k)

    def __truediv__(self, k):
        return P(self.x / k, self.y / k)

    def __abs__(self):
        return math.hypot(self.x, self.y)


@dataclass
class R:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0

    def contains(self, o) -> bool:
        if isinstance(o, P):
            return self.x0 <= o.x <= self.x1 and self.y0 <= o.y <= self.y1
        return self.x0 <= o.x0 and self.y0 <= o.y0 and o.x1 <= self.x1 and o.y1 <= self.y1

    def union(self, o):
        return R(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def grow(self, m):
        return R(self.x0 - m, self.y0 - m, self.x1 + m, self.y1 + m)

    def key(self):
        return (round(self.x0, 2), round(self.y0, 2), round(self.x1, 2), round(self.y1, 2))

    def nearest(self, p: P) -> P:
        return P(min(max(p.x, self.x0), self.x1), min(max(p.y, self.y0), self.y1))


def _rect(points: list[P]) -> R:
    return R(min(p.x for p in points), min(p.y for p in points), max(p.x for p in points), max(p.y for p in points))


class PageGeom:
    """Symbols, text runs and pipes of one page. `paths` = [{"segs": [(kind, [P, ...]), ...]}] in displayed
    coordinates; kind "l" (line) or "c" (Bezier curve)."""

    def __init__(self, paths: list[dict], width: float, height: float, cfg: dict | None = None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.W, self.H = width, height
        self.paths = [{"segs": p["segs"], "rect": _rect([q for _k, pts in p["segs"] for q in pts]),
                       "fill": bool(p.get("fill"))} for p in paths if p.get("segs")]
        self.scale = self._lettering_scale()
        if self.scale != 1.0:
            for k in self.cfg.get("scaled_lengths") or []:
                v = self.cfg.get(k)
                if isinstance(v, (int, float)):
                    self.cfg[k] = v * self.scale
                elif isinstance(v, (list, tuple)):
                    self.cfg[k] = [x * self.scale for x in v]
        am = float(self.cfg.get("arrow_max_size") or 8.0)
        self._arrows = [p["rect"] for p in self.paths if p["fill"] and max(p["rect"].width, p["rect"].height) <= am]
        sm = float(self.cfg.get("arrow_stroke_max") or 6.0)
        self._short_ends = [q for p in self.paths for k, pts in p["segs"] if k == "l" and abs(pts[0] - pts[1]) <= sm
                            for q in pts]
        self._circles = self._find_circles()
        self.blinds = self._find_blinds()
        self.spacers = self._find_spacers()  # spacer size follows the circle-pair blinds only
        self.blinds += [o for o in self._find_outline_blinds()
                        if not any(abs(o["c"] - b["c"]) < o["d"] for b in self.blinds)]
        zone = 1.6
        self._zones = [R(s["c"].x - zone * s["d"], s["c"].y - zone * s["d"], s["c"].x + zone * s["d"],
                         s["c"].y + zone * s["d"]) for s in self.blinds + self.spacers]
        runs = self._runs("h") + self._runs("v")
        self.text_runs = [r for r in runs if r[2] >= self.cfg["min_label_chars"]]
        self.short_runs = [r for r in runs if r[2] < self.cfg["min_label_chars"]]
        boxes = [b.grow(0.6) for _o, b, _n in self.text_runs]
        self.segs = [s for s in self._raw_segs() if not self._inside(s, boxes)]
        self.chains = self._chains()
        self.leaders = self._leaders()
        self._led = {b.key() for _tip, b in self.leaders}

    # -- circles and symbols
    def _find_circles(self):
        c = self.cfg
        dmin, dmax = c["circle_diameter"]
        out = []
        for p in self.paths:
            r = p["rect"]
            if sum(1 for k, _ in p["segs"] if k == "c") >= c["circle_min_curves"] and \
                    abs(r.width - r.height) < 0.15 * max(r.width, r.height) and dmin < r.width < dmax:
                out.append((P((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2), r.width))
                continue
            short = [pts for k, pts in p["segs"] if k == "l" and abs(pts[0] - pts[1]) <= c["polygon_max_segment"]]
            if len(short) < c["polygon_min_segments"]:
                continue
            pts = [q for s in short for q in s]
            ctr = P(sum(q.x for q in pts) / len(pts), sum(q.y for q in pts) / len(pts))
            rs = [abs(q - ctr) for q in pts]
            rad = sum(rs) / len(rs)
            rms = (sum((x - rad) ** 2 for x in rs) / len(rs)) ** 0.5
            if dmin / 2 < rad < dmax / 2 and rms < c["polygon_max_rms"] * rad:
                out.append((ctr, 2 * rad))
        return out + [o for o in self._joined_arc_circles() if not any(abs(o[0] - q) < 0.5 for q, _d in out)]

    def _joined_arc_circles(self):
        """Circles drawn as several arc paths: short strokes of different paths joined end to end."""
        c = self.cfg
        _dmin, dmax = c["circle_diameter"]
        tol = float(c.get("arc_join_tolerance") or 0.3)
        segs = [(i, pts[0], pts[1]) for i, p in enumerate(self.paths) if not p["fill"] and p["rect"].width <= dmax
                and p["rect"].height <= dmax + 12 for k, pts in p["segs"]
                if k == "l" and abs(pts[0] - pts[1]) <= c["polygon_max_segment"]]
        parent = list(range(len(segs)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        grid: dict = {}
        for n, (_i, a, b) in enumerate(segs):
            for q in (a, b):
                grid.setdefault((round(q.x), round(q.y)), []).append((n, q))
        for n, (_i, a, b) in enumerate(segs):
            for q in (a, b):
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for m, r in grid.get((round(q.x) + dx, round(q.y) + dy), []):
                            if m != n and abs(q - r) <= tol:
                                parent[find(n)] = find(m)
        groups: dict = {}
        for n in range(len(segs)):
            groups.setdefault(find(n), []).append(n)
        out = []
        for members in groups.values():
            if len(members) < c["polygon_min_segments"] or len({segs[n][0] for n in members}) < 2:
                continue  # single paths are handled by the polygon fit
            fit = self._arc_fit([segs[n][1:] for n in members])
            if fit:
                out.append(fit)
                continue
            # two circles touching (a figure-8) join into one group: split across its long side and fit each half
            pts = [q for n in members for q in segs[n][1:]]
            r = _rect(pts)
            long_v = r.height > r.width
            mid = (r.y0 + r.y1) / 2 if long_v else (r.x0 + r.x1) / 2
            halves = ([], [])
            for n in members:
                a, b = segs[n][1:]
                halves[0 if ((a.y + b.y) / 2 if long_v else (a.x + b.x) / 2) < mid else 1].append((a, b))
            fits = [self._arc_fit(h) for h in halves if len(h) >= c["polygon_min_segments"]]
            if len(fits) == 2 and all(fits):
                out.extend(fits)
        return out

    def _arc_fit(self, strokes):
        """(centre, diameter) when the strokes lie round a circle of the configured size, else None."""
        c = self.cfg
        dmin, dmax = c["circle_diameter"]
        pts = [q for s in strokes for q in s]
        ctr = P(sum(q.x for q in pts) / len(pts), sum(q.y for q in pts) / len(pts))
        rs = [abs(q - ctr) for q in pts]
        rad = sum(rs) / len(rs)
        rms = (sum((x - rad) ** 2 for x in rs) / len(rs)) ** 0.5
        sectors = {int((math.atan2(q.y - ctr.y, q.x - ctr.x) + math.pi) / (2 * math.pi) * 12) % 12 for q in pts}
        if dmin / 2 < rad < dmax / 2 and rms < c["polygon_max_rms"] * rad \
                and len(sectors) >= int(c.get("arc_min_coverage") or 10):
            return (ctr, 2 * rad)
        return None

    def _lettering_scale(self) -> float:
        """1.0 when the page's dominant lettering height lies in text_height; else lettering / middle of the range."""
        if not self.cfg.get("lettering_scale", True):
            return 1.0
        from collections import Counter

        hs = Counter(round(p["rect"].height * 2) / 2 for p in self.paths
                     if 2.0 <= p["rect"].height <= 12.0 and 0.3 < p["rect"].width <= p["rect"].height)
        if not hs:
            return 1.0
        mode = hs.most_common(1)[0][0]
        lo, hi = self.cfg["text_height"]
        return 1.0 if lo <= mode <= hi else mode / ((lo + hi) / 2)

    def _find_outline_blinds(self):
        """A figure-8 drawn as one "8"-shaped outline of short strokes, twice as long as wide, with filled paths inside
        it (one lobe filled): a digit "8" is never filled."""
        oc = {**DEFAULTS["outline_blind"], **(self.cfg.get("outline_blind") or {})}
        alo, ahi = oc["aspect"]
        fills = [p["rect"] for p in self.paths if p["fill"]]
        out = []
        for p in self.paths:
            r = p["rect"]
            if p["fill"] or len(p["segs"]) < int(oc["min_segments"]) or max(r.width, r.height) > float(oc["max_size"]):
                continue
            long_v = r.height > r.width
            lw, sh = (r.height, r.width) if long_v else (r.width, r.height)
            if sh <= 0 or not alo <= lw / sh <= ahi:
                continue
            if any(k != "l" or abs(pts[0] - pts[1]) > float(oc["max_segment_ratio"]) * sh for k, pts in p["segs"]):
                continue
            box = r.grow(0.1)
            if not any(box.contains(f) for f in fills):
                continue
            mid = P((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
            half = P(0, lw / 4) if long_v else P(lw / 4, 0)
            if not any(abs(mid - o["c"]) < sh for o in out):  # the same symbol drawn twice
                out.append({"kind": "figure8", "c": mid, "a": mid - half, "b": mid + half, "d": sh, "style": "outline"})
        return out

    def _find_blinds(self):
        c = self.cfg
        lo, hi = c["blind_centre_distance"]
        out = []
        for i, (ca, da) in enumerate(self._circles):
            for cb, db in self._circles[i + 1:]:
                if abs(da - db) < c["blind_equal_tolerance"] and da < c["blind_max_diameter"] \
                        and lo * da < abs(ca - cb) < hi * da:
                    ctr = (ca + cb) / 2
                    if not any(abs(ctr - o["c"]) < 2 for o in out):  # the same symbol drawn twice
                        out.append({"kind": "figure8", "c": ctr, "a": ca, "b": cb, "d": da})
        if out:  # the page's symbol scale: the most common blind size; other scales are detail sketches
            from collections import Counter

            main = Counter(round(o["d"], 1) for o in out).most_common(1)[0][0]
            tol = float(c.get("symbol_scale_tolerance") or 0.25)
            out = [o for o in out if abs(o["d"] - main) <= tol * main]
        return out

    def _find_spacers(self):
        c = self.cfg
        if not self.blinds:
            return []
        sizes = sorted(b["d"] for b in self.blinds)
        ref = sizes[len(sizes) // 2]  # the page's blind-circle size
        paired = [q for b in self.blinds for q in (b["a"], b["b"])]
        lines = [(pts[0], pts[1]) for p in self.paths for k, pts in p["segs"] if k == "l"]
        smin, smax = c["spacer_stem"]
        out = []
        for ctr, dia in self._circles:
            if abs(dia - ref) > c["spacer_size_tolerance"] or any(abs(ctr - q) < 1.0 for q in paired) \
                    or any(abs(ctr - o["c"]) < 1.0 for o in out):
                continue
            rad, stem_end = dia / 2, None
            for a, b in lines:
                if not smin <= abs(a - b) <= smax:
                    continue
                for e, f in ((a, b), (b, a)):  # one end on the circle's edge, pointing away from it
                    if abs(abs(e - ctr) - rad) < 0.6 and abs(f - ctr) > rad + 1.5:
                        stem_end = f
            if stem_end is not None:
                out.append({"kind": "spacer", "c": ctr, "a": ctr, "b": ctr + (stem_end - ctr) * 2, "d": dia})
        return out

    # -- text runs
    def _runs(self, orient, heights=None):
        """Runs of glyphs on one text line: [orient, box, glyph count], every run of min_run_chars or more."""
        c = self.cfg
        tmin, tmax = heights or c["text_height"]
        glyphs = [p["rect"] for p in self.paths if max(p["rect"].width, p["rect"].height) <= max(c["glyph_max"], tmax)
                  and not any(z.contains(p["rect"]) for z in self._zones)]  # symbol hatching is not text
        tall = [g for g in glyphs if tmin <= (g.height if orient == "h" else g.width) <= tmax]
        bands: dict = {}
        for g in tall:
            k = (round(g.y0), round(g.y1)) if orient == "h" else (round(g.x0), round(g.x1))
            bands.setdefault(k, []).append(g)
        res = []
        for gs in bands.values():
            gs.sort(key=lambda r: r.x0 if orient == "h" else r.y0)
            groups, cur = [], [gs[0]]
            for g in gs[1:]:
                gap = (g.x0 - cur[-1].x1) if orient == "h" else (g.y0 - cur[-1].y1)
                if gap <= c["char_gap"]:
                    cur.append(g)
                else:
                    groups.append(cur)
                    cur = [g]
            groups.append(cur)
            for grp in groups:
                if len(grp) >= c["min_run_chars"]:
                    box = grp[0]
                    for g in grp[1:]:
                        box = box.union(g)
                    res.append([orient, box, len(grp)])
        merged = True
        while merged:  # a label wrapped on two lines: one line is a fragment
            merged = False
            for i in range(len(res)):
                for j in range(i + 1, len(res)):
                    a, b = res[i][1], res[j][1]
                    if orient == "h":
                        overlap, gap = min(a.x1, b.x1) - max(a.x0, b.x0), max(a.y0, b.y0) - min(a.y1, b.y1)
                    else:
                        overlap, gap = min(a.y1, b.y1) - max(a.y0, b.y0), max(a.x0, b.x0) - min(a.x1, b.x1)
                    if overlap > 0 and 0 <= gap <= c["wrap_gap"] and min(res[i][2], res[j][2]) < c["min_label_chars"]:
                        res[i] = [orient, a.union(b), res[i][2] + res[j][2]]
                        del res[j]
                        merged = True
                        break
                if merged:
                    break
        return [tuple(r) for r in res]

    # -- pipes
    def _raw_segs(self):
        m = self.cfg["min_piece"]
        out = []
        for p in self.paths:
            for k, pts in p["segs"]:
                if k != "l":
                    continue
                a, b = pts
                if abs(a.x - b.x) < 0.3 and abs(a.y - b.y) >= m:
                    out.append(("v", round((a.x + b.x) / 2, 1), min(a.y, b.y), max(a.y, b.y)))
                elif abs(a.y - b.y) < 0.3 and abs(a.x - b.x) >= m:
                    out.append(("h", round((a.y + b.y) / 2, 1), min(a.x, b.x), max(a.x, b.x)))
        return out

    @staticmethod
    def _inside(s, boxes):
        o, pos, a, b = s
        r = R(pos, a, pos, b) if o == "v" else R(a, pos, b, pos)
        return any(bx.contains(r) for bx in boxes)

    def _chains(self):
        by: dict = {}
        for s in self.segs:
            by.setdefault((s[0], round(s[1] * 2) / 2), []).append(s)
        out = []
        for (o, pos), ss in by.items():
            ss.sort(key=lambda s: s[2])
            lo, hi = ss[0][2], ss[0][3]
            for s in ss[1:]:
                if s[2] <= hi + self.cfg["chain_gap"]:
                    hi = max(hi, s[3])
                else:
                    out.append((o, pos, lo, hi))
                    lo, hi = s[2], s[3]
            out.append((o, pos, lo, hi))
        return [ch for ch in out if ch[3] - ch[2] >= self.cfg["min_chain"]]

    @staticmethod
    def dist(c: P, ch) -> float:
        o, pos, a, b = ch
        if o == "v":
            return math.hypot(c.x - pos, 0 if a <= c.y <= b else min(abs(c.y - a), abs(c.y - b)))
        return math.hypot(c.y - pos, 0 if a <= c.x <= b else min(abs(c.x - a), abs(c.x - b)))

    @staticmethod
    def touches(a, b, tol=2.5) -> bool:
        if a[0] == b[0]:
            return False
        v, h = (a, b) if a[0] == "v" else (b, a)
        return h[2] - tol <= v[1] <= h[3] + tol and v[2] - tol <= h[1] <= v[3] + tol

    def _leaders(self):
        """Leaders: a straight diagonal or a zig-zag polyline of diagonal strokes ("break" leader) with one end at a
        label's text and an arrowhead at the other end (on a pipe)."""
        c = self.cfg
        lmin, lmax = c["leader_length"]
        runs = [(o, b) for o, b, _n in self.text_runs]
        strokes = [(pts[0], pts[1]) for p in self.paths if not p["fill"] for k, pts in p["segs"]
                   if k == "l" and abs(pts[0].x - pts[1].x) >= 0.5 and abs(pts[0].y - pts[1].y) >= 0.5
                   and abs(pts[0] - pts[1]) >= 1.5 and not any(z.contains(pts[0]) for z in self._zones)]
        # an arrowhead drawn as hatching (short strokes meeting at its tip) is not part of the leader's polyline
        sm, need = float(c.get("arrow_stroke_max") or 6.0), int(c.get("arrow_min_strokes") or 3)
        meet: dict = {}
        for a, b in strokes:
            if abs(a - b) <= sm:
                for q in (a, b):
                    meet[(round(q.x * 2), round(q.y * 2))] = meet.get((round(q.x * 2), round(q.y * 2)), 0) + 1
        hatch = {k for k, n in meet.items() if n >= need}
        strokes = [(a, b) for a, b in strokes if not (abs(a - b) <= sm and (
            (round(a.x * 2), round(a.y * 2)) in hatch or (round(b.x * 2), round(b.y * 2)) in hatch))]
        # join diagonal strokes that share an end into polylines (union-find on endpoints)
        parent = list(range(len(strokes)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        grid: dict = {}
        for idx, (a, b) in enumerate(strokes):
            for q in (a, b):
                grid.setdefault((round(q.x), round(q.y)), []).append((idx, q))
        for idx, (a, b) in enumerate(strokes):
            for q in (a, b):
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for jdx, r in grid.get((round(q.x) + dx, round(q.y) + dy), []):
                            if jdx != idx and abs(q - r) <= 0.8:
                                parent[find(idx)] = find(jdx)
        groups: dict = {}
        for idx in range(len(strokes)):
            groups.setdefault(find(idx), []).append(idx)
        out = []
        for members in groups.values():
            ends: dict = {}
            length = 0.0
            for idx in members:
                a, b = strokes[idx]
                length += abs(a - b)
                for q in (a, b):
                    k = (round(q.x * 2), round(q.y * 2))
                    ends[k] = (ends.get(k, (0, q))[0] + 1, q)
            tips = [q for n, q in ends.values() if n == 1]
            if len(tips) != 2 or not lmin <= length <= lmax:
                continue
            for a, b in ((tips[0], tips[1]), (tips[1], tips[0])):
                near = [(o, bx) for o, bx in runs if abs(bx.nearest(a) - a) <= c["leader_text_tolerance"]]
                if not near or any(bx.contains(b) for _o, bx in runs):
                    continue
                if c.get("leader_requires_arrow", True) and not self._arrow_at(b):
                    continue  # no arrowhead at the tip: a symbol's stroke (a drain funnel arm), not a leader

                def key(ob, a=a):  # the leader continues its label's own text line, then nearest edge
                    o, bx = ob
                    on_line = (bx.y0 - 1 <= a.y <= bx.y1 + 1) if o == "h" else (bx.x0 - 1 <= a.x <= bx.x1 + 1)
                    return (0 if on_line else 1, abs(bx.nearest(a) - a))

                out.append((b, min(near, key=key)[1]))
        return out

    def _nearest_parallel(self, box, o):
        """The pipe running alongside a label (parallel, overlapping it), nearest first."""
        a, b = (box.y0, box.y1) if o == "v" else (box.x0, box.x1)
        mid = (box.x0 + box.x1) / 2 if o == "v" else (box.y0 + box.y1) / 2
        best = None
        for ch in self.chains:
            if ch[0] == o and ch[3] >= a and ch[2] <= b and (best is None or abs(ch[1] - mid) < abs(best[1] - mid)):
                best = ch
        return best

    def _arrow_at(self, tip) -> bool:
        """An arrowhead at a point: a small filled shape, or several short strokes radiating from it."""
        if any(r.grow(3).contains(tip) for r in self._arrows):
            return True
        n = sum(1 for q in self._short_ends if abs(q - tip) <= 1.0)
        return n >= int(self.cfg.get("arrow_min_strokes") or 3)

    def _label_along(self, ch, perp: float | None = None):
        o, pos, lo, hi = ch
        wide = perp is not None and perp > self.cfg["label_perp"]
        perp = self.cfg["label_perp"] if perp is None else perp
        best = None
        for ro, box, _n in self.text_runs:
            if ro != o or box.key() in self._led:
                continue  # a label with a leader belongs where its leader points
            mid = (box.x0 + box.x1) / 2 if o == "v" else (box.y0 + box.y1) / 2
            a, b = (box.y0, box.y1) if o == "v" else (box.x0, box.x1)
            m = self.cfg["label_margin"]
            # a label lying along the pipe comes before one only within the margin past its end (that one belongs
            # to what continues beyond, e.g. past a reducer); then the nearer one
            beyond = 0 if min(b, hi) - max(a, lo) >= 0.5 * (b - a) else 1
            rank = (beyond, abs(mid - pos))
            if abs(mid - pos) <= perp and b >= lo - m and a <= hi + m and (best is None or rank < best[0]):
                if wide and abs(mid - pos) > self.cfg["label_perp"]:
                    near = self._nearest_parallel(box, o)
                    if near is None or abs(near[1] - pos) > 0.6:
                        continue  # a label further off must have this pipe as its nearest neighbour
                best = (rank, box)
        return best[1] if best else None

    def _label_leader(self, ch):
        for tip, box in self.leaders:
            if self.dist(tip, ch) <= self.cfg["leader_tip_tolerance"]:
                return box, tip
        return None, None

    @staticmethod
    def colinear(a, b, gap: float, tol: float = 0.6) -> bool:
        """Two pieces of one straight line (same orientation, offset by rounding only, overlapping or close)."""
        return a[0] == b[0] and abs(a[1] - b[1]) <= tol and b[2] <= a[3] + gap and a[2] <= b[3] + gap

    @staticmethod
    def is_corner(a, b, tol=2.5) -> bool:
        """Two touching pipes meeting at an end of each: the same line turning (a tee meets the other's middle)."""
        v, h = (a, b) if a[0] == "v" else (b, a)
        x, y = v[1], h[1]
        return (abs(y - v[2]) <= tol or abs(y - v[3]) <= tol) and (abs(x - h[2]) <= tol or abs(x - h[3]) <= tol)

    def own_pipes(self, sym) -> list:
        """The pipe the symbol sits on: perpendicular to its axis, near it, and interrupted at it."""
        ax = sym["b"] - sym["a"]
        perp = "h" if abs(ax.y) > abs(ax.x) else "v"
        reach = max(self.cfg["own_reach"] * sym["d"], float(self.cfg.get("own_reach_min") or 0.0))
        gap = self.cfg["own_gap"]
        out = []
        for ch in self.chains:
            if ch[0] != perp:
                continue
            o, pos, lo, hi = ch
            best = None
            for pt in (sym["a"], sym["b"]):
                off = abs((pt.x if o == "v" else pt.y) - pos)
                along = pt.y if o == "v" else pt.x
                g = 0 if lo <= along <= hi else min(abs(along - lo), abs(along - hi))
                if off <= reach and g <= gap:
                    best = off if best is None else min(best, off)
            if best is not None:
                out.append((best, ch))
        if not out:
            return []
        cut = [(o, ch) for o, ch in out if self._interrupted(ch, sym)]
        pool = cut or out
        lowest = min(o for o, _ch in pool)
        return [ch for o, ch in sorted(pool) if o <= lowest + 2]

    def _interrupted(self, ch, sym) -> bool:
        o, pos = ch[0], ch[1]
        at = sym["c"].y if o == "v" else sym["c"].x
        gap = self.cfg["own_gap"]
        pieces = [s for s in self.segs if s[0] == o and abs(s[1] - pos) < 0.6]
        spans = any(s[2] < at - 1 and s[3] > at + 1 for s in pieces)
        return (not spans and any(at - gap <= s[3] <= at for s in pieces)
                and any(at <= s[2] <= at + gap for s in pieces))

    def label_candidates(self, sym) -> list[tuple[str, R, int]]:
        """[(orientation to read, label box, hops)]: labels met walking the pipes from the symbol's own pipe; own
        pipe first, then by distance of the attachment point."""
        c = sym["c"]
        start = self.own_pipes(sym)
        index = {ch: i for i, ch in enumerate(self.chains)}
        if start:
            heap = [(0, self.dist(c, ch), 0, index[ch]) for ch in start if ch in index]
        else:
            heap = [(0, self.dist(c, ch), 0, i) for i, ch in enumerate(self.chains) if self.dist(c, ch) <= 30]
        heapq.heapify(heap)
        seen, found, boxes = set(), [], set()
        limit = int(self.cfg["label_candidates"])
        while heap and len(found) < limit + 2:
            tees, d, hops, i = heapq.heappop(heap)
            if i in seen:
                continue
            seen.add(i)
            ch = self.chains[i]
            along = self._label_along(ch, self.cfg.get("own_label_perp") if hops == 0 and start else None)
            lead, tip = self._label_leader(ch)
            if along is not None and along.key() not in boxes:
                boxes.add(along.key())
                o, pos, lo, hi = ch
                at = P(pos, min(max((along.y0 + along.y1) / 2, lo), hi)) if o == "v" else \
                    P(min(max((along.x0 + along.x1) / 2, lo), hi), pos)
                found.append((o, along, hops, abs(at - c), tees))
            if lead is not None and lead.key() not in boxes:
                boxes.add(lead.key())
                found.append(("h", lead, hops, abs(tip - c), tees))  # a leader label is read upright
            if hops < self.cfg["max_hops"]:
                for j, other in enumerate(self.chains):
                    if j in seen:
                        continue
                    if self.touches(ch, other):
                        t2 = tees + (0 if self.is_corner(ch, other) else 1)
                        heapq.heappush(heap, (t2, d + (ch[3] - ch[2]) / 2, hops + 1, j))
                    elif self.colinear(ch, other, self.cfg["chain_gap"]):  # the same line, drawn in two pieces
                        heapq.heappush(heap, (tees, d + (ch[3] - ch[2]) / 2, hops + 1, j))
        found.sort(key=lambda f: (f[4], f[2], f[3]))  # the same line (corners only) before a branch, then nearer
        return [f[:3] for f in found[:limit]]


    def reference_candidates(self, sym) -> list[tuple[str, R, int]]:
        """Short labels (a reference such as "LINE SIZE (5)") along the symbol's own pipe, nearest first."""
        start = self.own_pipes(sym)
        pipes = list(start)  # only the symbol's own pipe: a reference names that pipe's line
        perp, m = self.cfg["own_label_perp"], self.cfg["label_margin"]
        found = []
        for ch in pipes:
            o, pos, lo, hi = ch
            for ro, box, n in self.short_runs:
                if ro != o:
                    continue
                mid = (box.x0 + box.x1) / 2 if o == "v" else (box.y0 + box.y1) / 2
                a, b = (box.y0, box.y1) if o == "v" else (box.x0, box.x1)
                if abs(mid - pos) <= perp and b >= lo - m and a <= hi + m:
                    found.append((abs(box.nearest(sym["c"]) - sym["c"]), ro, box, n))
        seen, out = set(), []
        for _d, ro, box, n in sorted(found, key=lambda f: f[0]):
            if box.key() not in seen:
                seen.add(box.key())
                out.append((ro, box, n))
        return out[: int(self.cfg["label_candidates"])]

    def _extend_line(self, box: R) -> R:
        """A horizontal text run grown along its line over neighbouring small marks (a size digit and inch mark
        of another height than the run's letters), never across a cell border (a vertical line over the run)."""
        gm, cg = self.cfg["glyph_max"] * 1.6, self.cfg["char_gap"]
        marks = [p["rect"] for p in self.paths if max(p["rect"].width, p["rect"].height) <= gm
                 and box.y0 - 1 <= (p["rect"].y0 + p["rect"].y1) / 2 <= box.y1 + 1]
        borders = [s[1] for s in self.segs if s[0] == "v" and s[2] <= box.y0 and s[3] >= box.y1]
        left = max([x for x in borders if x <= box.x0], default=-math.inf)
        right = min([x for x in borders if x >= box.x1], default=math.inf)
        grown = True
        while grown:
            grown = False
            for r in marks:
                if not box.contains(r) and left < r.x0 and r.x1 < right and (
                        box.x0 - cg <= r.x1 <= box.x0 or box.x1 <= r.x0 <= box.x1 + cg):
                    box, grown = box.union(r), True
        return box

    def header_pairs(self, like: tuple[R, int] | None = None) -> list[R]:
        """Table cells: a run (a header) printed directly above a long run (its value); the box of both. With
        `like` (a reference label's box and glyph count) the cells whose header looks most like it come first."""
        lo, th = self.cfg["text_height"]
        gap = float(self.cfg.get("reference_header_gap") or 3.0) * th
        heads = self._runs("h", (lo, th * float(self.cfg.get("header_height_ratio") or 1.6)))  # headers: larger
        out = []
        for _o, val, _n in [r for r in self.text_runs if r[0] == "h"]:
            for _o2, head, _n2 in heads:
                ov = min(val.x1, head.x1) - max(val.x0, head.x0)
                if ov > 0.5 * min(val.width, head.width) and 0 <= val.y0 - head.y1 <= gap:
                    out.append((self._extend_line(val).union(head), head, _n2))
        if like is not None:
            box, n = like
            shape = box.width / max(box.height, 0.1)
            out.sort(key=lambda c: (abs(c[2] - n), abs(c[1].width / max(c[1].height, 0.1) - shape)))
        seen, cells = set(), []
        for cell, _h, _n in out:
            if cell.key() not in seen:
                seen.add(cell.key())
                cells.append(cell)
        return cells


# ---------------------------------------------------------------------------------------------- page loading
def page_paths(version_id: str, page_number: int) -> tuple[list[dict], float, float, str | None]:
    """Vector paths of a page in displayed coordinates (rotation applied), page size, page id."""
    from pathlib import Path

    import pymupdf

    from eidos.storage import get_storage
    from eidos.ui_data.read import _rows

    src = _rows("SELECT source_uri FROM document_versions WHERE id = :v", v=str(version_id))[0]["source_uri"]
    path = get_storage().local_path(src) if str(src).startswith("file://") else Path(src)
    row = _rows("SELECT id, pdf_page_index FROM pages WHERE document_version_id = :v AND page_number = :p",
                v=str(version_id), p=int(page_number))
    index = int(row[0]["pdf_page_index"]) if row and row[0].get("pdf_page_index") is not None else page_number - 1
    with pymupdf.open(str(path)) as doc:
        pg = doc[index]
        m = pg.rotation_matrix
        out = []
        for d in pg.get_drawings():
            segs = []
            for it in d["items"]:
                if it[0] == "l":
                    a, b = it[1] * m, it[2] * m
                    segs.append(("l", [P(a.x, a.y), P(b.x, b.y)]))
                elif it[0] == "c":
                    segs.append(("c", [P(q.x, q.y) for q in (it[1] * m, it[2] * m, it[3] * m, it[4] * m)]))
                elif it[0] == "re":  # boxes: part of the shape's extent, never a pipe piece
                    r = it[1]
                    a, b = pymupdf.Point(r.x0, r.y0) * m, pymupdf.Point(r.x1, r.y1) * m
                    segs.append(("re", [P(a.x, a.y), P(b.x, b.y)]))
                elif it[0] == "qu":
                    q = it[1]
                    segs.append(("qu", [P(x.x, x.y) for x in (q.ul * m, q.ur * m, q.lr * m, q.ll * m)]))
            if segs:
                out.append({"segs": segs, "fill": d.get("fill") is not None})
        return out, pg.rect.width, pg.rect.height, (str(row[0]["id"]) if row else None)


# ---------------------------------------------------------------------------------------------- reading labels
def parse_line_number(text: str | None, cfg: dict) -> dict | None:
    t = str(text or "").upper().replace("\u2013", "-").replace("\u2014", "-")
    t = re.sub(r"(?<=\d)\s*[\\|]+\s*(?=\d)", "/", t)  # "1245\\1246": a list of line numbers
    t = re.sub(r"[^0-9A-Z/\"'\u201d\u2033\u2019-]", "", t)  # spaces, line breaks, stray marks
    m = re.search(cfg.get("line_number_pattern") or DEFAULTS["line_number_pattern"], t)
    if not m:
        return None
    size = m.group(1)
    if len(size) > 3 and size.endswith("1/2") and "/" not in size[:-3]:  # "11/2" from "1 1/2"
        size = size[:-3] + " 1/2"
    numbers = m.group(4).split("/")
    return {"size": size_value(size), "size_text": size + '"', "service": m.group(2), "unit": m.group(3),
            "number": numbers[0], "numbers": numbers, "lines": len(numbers), "class": m.group(5),
            "line_number": f'{size}"-{m.group(2)}-{m.group(3)}-{m.group(4)}-{m.group(5)}'}

def parse_reference(text: str | None, cfg: dict) -> str | None:
    """A reference label's key ("LINE SIZE 5"), circled digits as numbers; None when the text is not one."""
    t = re.sub(r"\s+", " ", str(text or "").upper())
    m = re.search(cfg.get("reference_label_pattern") or DEFAULTS["reference_label_pattern"], t)
    if not m:
        return None
    n = m.group(2)
    if len(n) == 1 and "\u2460" <= n <= "\u2473":
        n = str(ord(n) - 0x2460 + 1)
    return re.sub(r"\s+", " ", m.group(1)).strip() + " " + str(int(n))


def _after_reference(text: str | None, cfg: dict) -> str:
    """The text after a reference label (a table cell's value below its header)."""
    t = re.sub(r"\s+", " ", str(text or "").upper())
    m = re.search(cfg.get("reference_label_pattern") or DEFAULTS["reference_label_pattern"], t)
    return t[m.end():] if m else t


def size_value(text: Any) -> float | None:
    t = str(text or "").replace('"', "").replace("”", "").strip()
    if not t:
        return None
    total = 0.0
    try:
        for part in t.split():
            if "/" in part:
                a, b = part.split("/", 1)
                total += float(a) / float(b)
            else:
                total += float(part)
        return total
    except (ValueError, ZeroDivisionError):
        return None


def _reader(cfg: dict, client=None):
    if client is not None:
        return client
    from eidos.providers import get_chat_client

    return get_chat_client(str(cfg.get("reader_provider") or "qwen9b"))


def read_box(page_id: str, geom: PageGeom, orient: str, box: R, cfg: dict, client=None) -> str | None:
    from eidos.api.routers.pages import _page_row, render_region
    from eidos.providers.openai_compat import image_part
    from eidos.ui_data import overlay as ov

    m = 2.5
    bb = {"x0": max(0.0, (box.x0 - m) / geom.W), "y0": max(0.0, (box.y0 - m) / geom.H),
          "x1": min(1.0, (box.x1 + m) / geom.W), "y1": min(1.0, (box.y1 + m) / geom.H)}
    im = render_region(_page_row(page_id), bb, max_side=int(cfg.get("reader_max_side") or 1400))
    if im is None:
        return None
    if orient == "v":
        im = im.rotate(90, expand=True)  # vertical labels read bottom-to-top
    schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    res = _reader(cfg, client).chat([{"role": "user", "content": [
        {"type": "text", "text": str(cfg.get("reader_prompt") or DEFAULTS["reader_prompt"])},
        image_part(ov.to_png(im))]}], json_schema=schema, schema_name="transcribe")
    d = res.parsed if isinstance(getattr(res, "parsed", None), dict) else None
    return (d or {}).get("text") if d else getattr(res, "content", None)


def index_page(version_id: str, page_number: int, cfg: dict, *, client=None, reader=None) -> dict:
    """The P&ID index record of one page: every symbol with its label (or why none was read)."""
    paths, width, height, page_id = page_paths(version_id, page_number)
    geom = PageGeom(paths, width, height, cfg)
    read = reader or (lambda orient, box: read_box(page_id, geom, orient, box, cfg, client))
    symbols = []
    table: dict = {}  # the sheet's reference table cells read so far (only when a reference label is met)
    read_cells: set = set()
    for sym in geom.blinds + geom.spacers:
        rec = {"kind": sym["kind"], "page_number": page_number, "page_id": page_id,
               "bbox": {"x0": round((sym["c"].x - sym["d"] * 1.5) / width, 5),
                        "y0": round((sym["c"].y - sym["d"] * 1.5) / height, 5),
                        "x1": round((sym["c"].x + sym["d"] * 1.5) / width, 5),
                        "y1": round((sym["c"].y + sym["d"] * 1.5) / height, 5)},
               "label": None, "hops": None, "tried": []}
        def by_reference(rec=rec, sym=sym) -> bool:
            """A reference label on the symbol's own pipe, resolved through the sheet's table."""
            for orient, box, n in geom.reference_candidates(sym):
                txt = read(orient, box)
                rec["tried"].append(str(txt or "")[:80])
                ref = parse_reference(txt, cfg)
                if ref is None:
                    continue
                if ref not in table:  # read the cells most like the reference first, until it is found
                    for cell in geom.header_pairs((box, n))[: int(cfg.get("reference_max_reads") or 24)]:
                        if cell.key() in read_cells:
                            continue
                        read_cells.add(cell.key())
                        cell_txt = read("h", cell)
                        key = parse_reference(cell_txt, cfg)
                        ln = parse_line_number(_after_reference(cell_txt, cfg), cfg)  # the header's digit is not
                        # part of the size below it
                        if key and ln:
                            table.setdefault(key, (ln, cell))
                        if key == ref:
                            break
                if ref in table:
                    ln, cell = table[ref]
                    rec.update(label=ln, hops=0, reference=ref,
                               label_bbox={"x0": round(cell.x0 / width, 5), "y0": round(cell.y0 / height, 5),
                                           "x1": round(cell.x1 / width, 5), "y1": round(cell.y1 / height, 5)})
                    return True
            return False

        referenced = False
        for orient, box, hops in geom.label_candidates(sym):
            if hops > 0 and not referenced:  # the own pipe's labels, a reference included, before any other pipe's
                referenced = True
                if by_reference():
                    break
            txt = read(orient, box)
            rec["tried"].append(str(txt or "")[:80])
            ln = parse_line_number(txt, cfg)
            if ln:
                rec.update(label=ln, hops=hops,
                           label_bbox={"x0": round(box.x0 / width, 5), "y0": round(box.y0 / height, 5),
                                       "x1": round(box.x1 / width, 5), "y1": round(box.y1 / height, 5)})
                break
        if rec["label"] is None and not referenced:
            by_reference()
        symbols.append(rec)
    return {"page_number": page_number, "page_id": page_id, "symbols": symbols,
            "counts": {"figure8": len(geom.blinds), "spacer": len(geom.spacers)}}


# ---------------------------------------------------------------------------------------------- the index
def _page_key(version_id: str, page_number: int, cfg: dict) -> str:
    from eidos.copilot import caches

    return ("pid:page:" + caches.plan_key({"version": str(version_id), "page": int(page_number)},
                                         {"algo": ALGO_VERSION, "reader": cfg.get("reader_provider"),
                                          "cfg": caches.stable_hash({k: v for k, v in cfg.items()
                                                                     if k not in ("item_symbols", "row_attributes",
                                                                                  "rating_values", "intents",
                                                                                  "enabled", "review_hops",
                                                                                  "review_symbols")})}))[:64]  # key column


def candidate_pages(version_id: str, cfg: dict, pages: list[int] | None = None) -> list[int]:
    from eidos.ui_data.read import _rows

    if pages:
        return sorted(int(p) for p in pages)
    fams = [str(f) for f in cfg.get("page_families") or []]
    rows = _rows("SELECT page_number FROM pages WHERE document_version_id = :v AND page_family = ANY(:f) "
                 "ORDER BY page_number", v=str(version_id), f=fams)
    return [int(r["page_number"]) for r in rows]


def build_index(version_id: str, *, pages: list[int] | None = None, client=None, refresh: bool = False,
                progress=None) -> dict:
    """Index every candidate page (cached per page; a page already indexed with the same settings is skipped)."""
    from concurrent.futures import ThreadPoolExecutor

    from eidos.copilot import caches

    cfg, _ = settings()
    todo = candidate_pages(version_id, cfg, pages)
    done = {"pages": len(todo), "indexed": 0, "cached": 0, "failed": 0, "symbols": 0}

    def one(pn):
        key = _page_key(version_id, pn, cfg)
        if not refresh and isinstance(caches.get_plan(key), dict):
            return "cached", caches.get_plan(key)
        try:
            rec = index_page(version_id, pn, cfg, client=client)
        except Exception as e:  # noqa: BLE001 - one bad page never stops the index
            log.warning("P&ID index failed for page %s: %s", pn, e)
            return "failed", None
        caches.put_plan(key, rec, {"version": str(version_id), "page": pn}, {"algo": ALGO_VERSION})
        return "indexed", rec

    with ThreadPoolExecutor(max(1, int(cfg.get("reader_concurrency") or 4))) as ex:
        for status, rec in ex.map(one, todo):
            done[status] += 1
            done["symbols"] += len((rec or {}).get("symbols") or [])
            if progress:
                progress(done)
    caches.put_plan(_index_key(version_id, cfg), {"pages": todo, "summary": done},
                    {"version": str(version_id)}, {"algo": ALGO_VERSION})
    return done


def _index_key(version_id: str, cfg: dict) -> str:
    from eidos.copilot import caches

    return ("pid:index:" + caches.plan_key({"version": str(version_id)},
                                           {"algo": ALGO_VERSION, "reader": cfg.get("reader_provider")}))[:64]


_LOAD_LOCK = threading.Lock()
_LOADED: dict[str, list[dict]] = {}


def load_index(version_id: str, cfg: dict) -> list[dict] | None:
    """All indexed symbols of a version, or None when the index was never built."""
    from eidos.copilot import caches

    with _LOAD_LOCK:
        if str(version_id) in _LOADED:
            return _LOADED[str(version_id)]
        meta = caches.get_plan(_index_key(version_id, cfg))
        if not isinstance(meta, dict):
            return None
        out = []
        for pn in meta.get("pages") or []:
            rec = caches.get_plan(_page_key(version_id, int(pn), cfg))
            if isinstance(rec, dict):
                out.extend(rec.get("symbols") or [])
        _LOADED[str(version_id)] = out
        return out


# ---------------------------------------------------------------------------------------------- answering
def symbol_of(req: Any, cfg: dict) -> str | None:
    attrs = getattr(req, "attributes", None) or {}
    return _symbol_of_text(" ".join(str(x) for x in (attrs.get("item"), getattr(req, "description_raw", "")) if x),
                           cfg)


def _symbol_of_text(text: str, cfg: dict) -> str | None:
    norm = " " + re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()) + " "
    for rule in cfg.get("item_symbols") or []:
        for w in rule.get("words") or []:
            if " " + re.sub(r"[^A-Z0-9]+", " ", str(w).upper()).strip() + " " in norm:
                return str(rule.get("symbol"))
    return None


def _attr(req: Any, names: list[str]) -> Any:
    attrs = getattr(req, "attributes", None) or {}
    for n in names:
        if attrs.get(n) not in (None, ""):
            return attrs[n]
    return None


def class_ratings(workbook_id: Any, version_ids: list[str], cfg: dict) -> dict[str, int]:
    """Predominant flange rating of each pipe class in the PMS rows of the approved spec mapping."""
    from collections import Counter

    try:
        from eidos.copilot import spec_check as sc

        m = sc.latest(workbook_id, "spec_map", "approved")
        if not m:
            return {}
        rows = sc.spec_rows(list(version_ids), (m["body"] or {}).get("mapping") or {})
        scfg = sc.settings()
    except Exception as e:  # noqa: BLE001 - no PMS: ratings unknown
        log.debug("class ratings unavailable: %s", e)
        return {}
    allowed = {int(v) for v in cfg.get("rating_values") or []}
    per: dict[str, Counter] = {}
    for r in rows:
        cls = str(r.get("class") or "").upper()
        text = " ".join(str(v) for v in (r.get("data") or {}).values())
        for v in sc.ratings(text, scfg):
            if v in allowed:
                per.setdefault(cls, Counter())[v] += 1
    return {cls: c.most_common(1)[0][0] for cls, c in per.items() if c}


_RATINGS: dict[str, dict] = {}


def _ratings_for(req: Any, version_ids: list[str], cfg: dict) -> dict[str, int]:
    k = f"{getattr(req, 'workbook_id', '')}|{','.join(version_ids)}"
    if k not in _RATINGS:
        _RATINGS[k] = class_ratings(getattr(req, "workbook_id", None), version_ids, cfg)
    return _RATINGS[k]


def pms_blinds(workbook_id: Any, version_ids: list[str], cfg: dict) -> dict | None:
    """The PMS blind items of the approved spec mapping: {"items": {BOQ item: [PMS item types]} for items that are
    drawn symbols, "rows": [(class, item type, lower size, upper size, ratings)]}; None without an approved mapping."""
    try:
        from eidos.copilot import spec_check as sc

        m = sc.latest(workbook_id, "spec_map", "approved")
        if not m:
            return None
        mapping = (m["body"] or {}).get("mapping") or {}
        f = mapping.get("spec") or {}
        rows = sc.spec_rows(list(version_ids), mapping)
        scfg = sc.settings()
    except Exception as e:  # noqa: BLE001 - no PMS: drawn shapes decide
        log.debug("PMS blind items unavailable: %s", e)
        return None
    items = {" ".join(str(k).upper().split()): [str(x).upper() for x in v]
             for k, v in (mapping.get("item_map") or {}).items() if _symbol_of_text(k, cfg)}
    types = {x for v in items.values() for x in v}
    out = []
    for r in rows:
        d = r.get("data") or {}
        it = str(d.get(f.get("item_field") or "") or "").upper()
        lo, hi = size_value(d.get(f.get("low_field") or "")), size_value(d.get(f.get("high_field") or ""))
        if it in types and lo is not None and hi is not None:
            out.append((str(r.get("class") or "").upper(), it, lo, hi,
                        set(sc.ratings(" ".join(str(v) for v in d.values()), scfg))))
    return {"items": items, "rows": out}


def pms_item(label: dict, rating: int | None, pms: dict) -> str | None:
    """The one PMS blind item type for a line's class and size (at the class rating), or None when not exactly one."""
    size = label.get("size")
    if size is None:
        return None
    types = {it for c, it, lo, hi, rs in pms.get("rows") or [] if c == label.get("class")
             and lo - 1e-9 <= float(size) <= hi + 1e-9 and (rating is None or not rs or rating in rs)}
    return next(iter(types)) if len(types) == 1 else None


_PMS_CACHE: dict[str, dict | None] = {}


def _pms_for(req: Any, version_ids: list[str], cfg: dict) -> dict | None:
    k = f"{getattr(req, 'workbook_id', '')}|{','.join(version_ids)}"
    if k not in _PMS_CACHE:
        _PMS_CACHE[k] = pms_blinds(getattr(req, "workbook_id", None), version_ids, cfg)
    return _PMS_CACHE[k]


def scope_units(req: Any) -> list[str] | None:
    """Unit codes of the sheet's area (location aliases), or None when the sheet maps to no area."""
    try:
        from eidos.copilot import census

        probe = req.model_copy(update={"dimension": {"kind": "area", "label": getattr(req, "sheet_name", None)}})
        units, _why = census.area_units(probe)
        return units or None
    except Exception:  # noqa: BLE001
        return None


@dataclass
class PidTakeoff:
    symbol: str | None
    counted: list[dict] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    skipped: str | None = None
    filters: dict = field(default_factory=dict)

    def summary(self) -> dict:
        return {"method": "pid_takeoff", "symbol": self.symbol, "count": len(self.counted), "filters": self.filters,
                "pages": sorted({c["page_number"] for c in self.counted}), "review": self.review,
                "skipped": self.skipped}


def lab_size(size: float) -> str:
    return f'{size:g}"'


def takeoff_for(req: Any, plan: Any, version_ids: list[str]) -> PidTakeoff | None:
    cfg, _ = settings()
    if not cfg.get("enabled", True) or getattr(plan, "intent", None) not in (cfg.get("intents") or ["count"]):
        return None
    kind = symbol_of(req, cfg)
    if kind is None:
        return None
    out = PidTakeoff(symbol=kind)
    symbols = []
    for v in version_ids or []:
        idx = load_index(str(v), cfg)
        if idx is None:
            out.skipped = "P&ID index not built for this document version (copilot-pid-index)"
            return out
        symbols.extend(idx)
    ra = cfg.get("row_attributes") or DEFAULTS["row_attributes"]
    size = size_value(_attr(req, ra.get("size") or []))
    cls = str(_attr(req, ra.get("class") or []) or "").upper() or None
    rating_txt = str(_attr(req, ra.get("rating") or []) or "")
    rating = int(re.search(r"\d{3,4}", rating_txt).group(0)) if re.search(r"\d{3,4}", rating_txt) else None
    units = scope_units(req)
    ratings = _ratings_for(req, list(version_ids), cfg)
    out.filters = {"size": size, "class": cls, "rating": rating, "units": units}
    if size is None or cls is None:
        out.skipped = "the row has no size or pipe class to match symbols on"
        return out
    if rating and cls not in ratings:
        out.review.append(f"the rating of class {cls} could not be taken from the PMS: {rating}# not verified")
    elif rating and ratings.get(cls) != rating:
        out.skipped = f"class {cls} is {ratings.get(cls)}# in the PMS, the row asks {rating}#"
        return out
    kinds = {str(r.get("symbol")) for r in cfg.get("item_symbols") or []}
    pms = _pms_for(req, list(version_ids), cfg) if cfg.get("classify_by_pms", True) else None
    attrs = getattr(req, "attributes", None) or {}
    targets = None
    if pms:
        item = " ".join(str(attrs.get("item") or getattr(req, "description_raw", "") or "").upper().split())
        targets = (pms.get("items") or {}).get(item)
    unread, reclassified = 0, Counter()
    for s in symbols:
        if s.get("kind") not in kinds:
            continue
        lab = s.get("label")
        if not lab:
            unread += s.get("kind") == kind
            continue
        if lab.get("class") != cls or lab.get("size") is None or abs(float(lab["size"]) - size) > 1e-6:
            continue
        if units and lab.get("unit") not in units:
            continue
        item_type = pms_item(lab, ratings.get(cls) if ratings else None, pms) if targets else None
        if item_type is not None:  # the PMS item for this class and size decides, whatever shape was drawn
            if item_type not in targets:
                continue
            if s.get("kind") != kind:
                reclassified[(s.get("kind"), item_type)] += 1
        elif s.get("kind") != kind:
            continue
        out.counted.append(s)
    for (drawn, it), n in reclassified.items():
        out.review.append(f"{n} symbol(s) drawn as {drawn} counted as {it}: the PMS item of class {cls} at "
                          f"{lab_size(size)} (spec mapping)")
    multi = [c for c in out.counted if int((c.get("label") or {}).get("lines") or 1) > 1]
    if multi:
        out.review.append(f"{len(multi)} symbol(s) sit on a pipe whose label lists several lines: each counts once "
                          "per listed line")
    if out.counted and kind in (cfg.get("review_symbols") or []):
        out.review.append(f"{kind} take-off is not yet validated on every drawing type: review each counted symbol")
    far = [c for c in out.counted if (c.get("hops") or 0) >= int(cfg.get("review_hops") or 2)]
    if far:
        out.review.append(f"{len(far)} symbol label(s) found {cfg.get('review_hops')}+ pipes away: check them")
    if unread:
        out.review.append(f"{unread} {kind} symbol(s) in the index have no readable line number")
    if rating and cls in ratings:
        out.review.append(f"rating {rating}# taken from the PMS for class {cls} (P&ID spec breaks not read)")
    if not out.counted:
        out.skipped = "no matching symbol on the indexed P&IDs"
    return out


def to_adjudication(req: Any, t: PidTakeoff, version_ids: list[str]) -> tuple[AdjudicationResult, list[EvidenceItem]] | None:
    if not t.counted:
        return None
    unit = getattr(req, "unit_raw", None) or getattr(req, "unit_normalized", None)
    vid = str(version_ids[0]) if version_ids else None
    cands, evidence = [], []
    for i, s in enumerate(t.counted):
        lab = s.get("label") or {}
        n = max(1, int(lab.get("lines") or 1))  # a label listing N lines: the drawn pipe stands for N lines
        ev = EvidenceItem(ref_kind="page", ref_id=s.get("page_id"), document_version_id=vid, page_id=s.get("page_id"),
                          page_number=s.get("page_number"), bbox=s.get("bbox"), source_type="pid_symbol",
                          source_text=f"{s.get('kind')} on {lab.get('line_number')}", retrieval_method="pid_takeoff",
                          score=1.0, role="support",
                          extracted={"symbol": s.get("kind"), "line_number": lab.get("line_number"),
                                     "label_bbox": s.get("label_bbox"), "hops": s.get("hops"), "value": n,
                                     "lines": n, "unit": unit})
        evidence.append(ev)
        cands.append({"value": n, "unit": unit, "evidence": [ev], "basis": "aggregated",
                      "tag": f"{s.get('kind')}@{s.get('page_number')}#{i}", "label": lab.get("line_number"),
                      "notes": f"{s.get('kind')} on {lab.get('line_number')}"})
    conflicts = [{"kind": "pid_review", "message": m} for m in t.review
                 if "pipes away" in m or "not yet validated" in m]
    others = [m for m in t.review if not ("pipes away" in m or "not yet validated" in m)]
    if others and cands:  # every other take-off note (unread labels, PMS reclassification, multi-line, rating from
        cands[0]["review"] = others  # the PMS) sends the value to engineer review: never auto-accepted
    adj = AdjudicationResult(requirement_id=str(getattr(req, "id", "")), candidates=cands, conflicts=conflicts,
                             insufficient=False, missing_fields=[])
    return adj, evidence


__all__ = ["ALGO_VERSION", "DEFAULTS", "RULESET_KEY", "P", "PageGeom", "PidTakeoff", "R", "build_index",
           "candidate_pages", "class_ratings", "index_page", "load_index", "page_paths", "parse_line_number",
           "settings", "size_value", "symbol_of", "takeoff_for", "to_adjudication"]
