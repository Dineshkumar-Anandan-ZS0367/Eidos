"""Pure layout helpers shared by the drawing/datasheet readers (no DB, no domain vocabulary).

Coordinates are PDF points, top-left origin, page as displayed (the words.json contract
"pt_topleft_displayed"). Boxes are (x0, y0, x1, y1) tuples.
"""

from __future__ import annotations

import bisect
import itertools
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache

BBox = tuple[float, float, float, float]


# ------------------------------------------------------------------------------------------------ geometry
def union(boxes: Iterable[BBox | None]) -> BBox | None:
    bs = [b for b in boxes if b]
    if not bs:
        return None
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def center(b: BBox) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def area(b: BBox | None) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1]) if b else 0.0


def contains_point(b: BBox, x: float, y: float, tol: float = 0.0) -> bool:
    return b[0] - tol <= x <= b[2] + tol and b[1] - tol <= y <= b[3] + tol


def contains(outer: BBox, inner: BBox, tol: float = 0.5) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def intersects(a: BBox, b: BBox) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def y_overlap(a: BBox, b: BBox) -> float:
    """Overlap of the vertical extents relative to the smaller height (0..1)."""
    inter = min(a[3], b[3]) - max(a[1], b[1])
    h = min(a[3] - a[1], b[3] - b[1]) or 1e-6
    return max(0.0, inter) / h


def x_overlap(a: BBox, b: BBox) -> float:
    inter = min(a[2], b[2]) - max(a[0], b[0])
    w = min(a[2] - a[0], b[2] - b[0]) or 1e-6
    return max(0.0, inter) / w


def clip(b: BBox, page_w: float, page_h: float) -> BBox:
    return (max(0.0, min(b[0], page_w)), max(0.0, min(b[1], page_h)),
            max(0.0, min(b[2], page_w)), max(0.0, min(b[3], page_h)))


def pad(b: BBox, m: float, page_w: float, page_h: float) -> BBox:
    return clip((b[0] - m, b[1] - m, b[2] + m, b[3] + m), page_w, page_h)


def frac_box(f: dict, page_w: float, page_h: float) -> BBox:
    """{"x0","y0","x1","y1"} fractions of the page -> points."""
    return (f.get("x0", 0) * page_w, f.get("y0", 0) * page_h, f.get("x1", 1) * page_w, f.get("y1", 1) * page_h)


# ------------------------------------------------------------------------------------------------ text
@dataclass(frozen=True)
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    block: int = 0
    line: int = 0
    idx: int = 0

    @property
    def bbox(self) -> BBox:
        return (self.x0, self.y0, self.x1, self.y1)


@dataclass
class Phrase:
    """Words of one text line that sit close together (and are not split by a cell border)."""

    words: list[Word]
    pid: int = 0

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def bbox(self) -> BBox:
        return union(w.bbox for w in self.words)  # type: ignore[return-value]

    @property
    def cx(self) -> float:
        return center(self.bbox)[0]

    @property
    def cy(self) -> float:
        return center(self.bbox)[1]

    @property
    def h(self) -> float:
        b = self.bbox
        return max(1e-3, b[3] - b[1])

    def tail_bbox(self, n_words: int) -> BBox | None:
        if n_words <= 0:
            return None
        return union(w.bbox for w in self.words[-n_words:])


def norm_space(s: str) -> str:
    return " ".join((s or "").split())


def norm_key(s: str) -> str:
    """Comparison key for boilerplate / duplicate detection: upper case, single spaces."""
    return norm_space(s).upper()


@lru_cache(maxsize=4096)
def rx(pattern: str, flags: str = "") -> re.Pattern:
    f = 0
    if "i" in flags:
        f |= re.IGNORECASE
    if "m" in flags:
        f |= re.MULTILINE
    if "s" in flags:
        f |= re.DOTALL
    return re.compile(pattern, f)


def params(rules: list[dict]) -> dict:
    """Merged `then` of every rule with kind == "params" (thresholds live in the ruleset, not in code)."""
    out: dict = {}
    for r in rules or []:
        if r.get("kind") == "params":
            out.update(r.get("then") or {})
    return out


def of_kind(rules: list[dict], kind: str, default_kind: str | None = None) -> list[dict]:
    return [r for r in rules or [] if r.get("kind", default_kind) == kind]


# ------------------------------------------------------------------------------------------------ vectors
@dataclass
class Segments:
    """Axis-aligned vector line segments: h = (x0, y, x1, y), v = (x, y0, x, y1)."""

    h: list[BBox] = field(default_factory=list)
    v: list[BBox] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.h and self.v)

    def v_between(self, xa: float, xb: float, y: float, tol: float = 0.5) -> bool:
        """Is there a vertical segment strictly between xa and xb that spans height y? (bisect on x)"""
        lo, hi = min(xa, xb) + tol, max(xa, xb) - tol
        if hi <= lo or not self.v:
            return False
        if getattr(self, "_vx", None) is None or len(self._vx) != len(self.v):
            self.v.sort(key=lambda s: s[0])
            self._vx = [s[0] for s in self.v]
        i = bisect.bisect_right(self._vx, lo)
        while i < len(self._vx) and self._vx[i] < hi:
            s = self.v[i]
            if s[1] - tol <= y <= s[3] + tol:
                return True
            i += 1
        return False

    def cell_of(self, x: float, y: float, bounds: BBox, max_span: tuple[float, float] | None = None) -> BBox | None:
        """Ray-cast the nearest border on each side of (x, y). None if any side is open."""
        left = max((s[0] for s in self.v if s[0] < x and s[1] <= y <= s[3]), default=None)
        right = min((s[0] for s in self.v if s[0] > x and s[1] <= y <= s[3]), default=None)
        top = max((s[1] for s in self.h if s[1] < y and s[0] <= x <= s[2]), default=None)
        bottom = min((s[1] for s in self.h if s[1] > y and s[0] <= x <= s[2]), default=None)
        if None in (left, right, top, bottom):
            return None
        cell = (left, top, right, bottom)
        if max_span and (cell[2] - cell[0] > max_span[0] or cell[3] - cell[1] > max_span[1]):
            return None
        if not contains(bounds, cell, tol=2.0):
            return None
        return cell


def segments_from_drawings(paths: list[dict], matrix=None, min_len: float = 4.0, axis_tol: float = 0.8,
                           max_segments: int = 50000) -> Segments:
    """pymupdf page.get_drawings() output -> axis-aligned segments (optionally transformed by `matrix`)."""
    seg = Segments()

    def add(p1, p2):
        if matrix is not None:
            p1, p2 = p1 * matrix, p2 * matrix
        x0, y0, x1, y1 = p1.x, p1.y, p2.x, p2.y
        if abs(y1 - y0) <= axis_tol and abs(x1 - x0) >= min_len:
            seg.h.append((min(x0, x1), (y0 + y1) / 2, max(x0, x1), (y0 + y1) / 2))
        elif abs(x1 - x0) <= axis_tol and abs(y1 - y0) >= min_len:
            seg.v.append(((x0 + x1) / 2, min(y0, y1), (x0 + x1) / 2, max(y0, y1)))

    for p in paths:
        for it in p.get("items", []):
            op = it[0]
            if op == "l":
                add(it[1], it[2])
            elif op in ("re", "qu"):
                r = it[1] if op == "re" else it[1].rect
                tl, tr, br, bl = r.tl, r.tr, r.br, r.bl
                add(tl, tr)
                add(bl, br)
                add(tl, bl)
                add(tr, br)
            if len(seg.h) + len(seg.v) >= max_segments:
                return seg
    return seg


# ------------------------------------------------------------------------------------------------ page input
@dataclass
class PageInput:
    page_number: int
    page_w: float
    page_h: float
    words: list[Word]
    text_lines: list[dict] = field(default_factory=list)
    segments: Segments = field(default_factory=Segments)
    context: dict = field(default_factory=dict)  # doc_kind, doc_number, toc_title, discipline, page_family
    boilerplate: list[str] = field(default_factory=list)
    phrases: list[Phrase] = field(default_factory=list)
    rects: list[BBox] = field(default_factory=list)  # stroked closed rectangles (vector frames)
    circles: list[BBox] = field(default_factory=list)  # small closed curves (callout bubbles)
    raster: object = None  # segment.raster.Raster of the page (ink clusters, accounting; scans)
    extra_candidates: list = field(default_factory=list)  # segment.signals.Candidate (Docling / VLM boxes)

    @property
    def bounds(self) -> BBox:
        return (0.0, 0.0, self.page_w, self.page_h)


def words_from_json(data: dict) -> list[Word]:
    out = []
    for i, w in enumerate(data.get("words") or []):
        if len(w) < 5 or not str(w[4]).strip():
            continue
        out.append(Word(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]),
                        int(w[5]) if len(w) > 5 else 0, int(w[6]) if len(w) > 6 else 0, i))
    return out


def build_phrases(words: list[Word], segments: Segments | None = None, gap_factor: float = 1.2) -> list[Phrase]:
    """Group words by (block, line), sort by x, split where the gap exceeds gap_factor * height or a
    vertical cell border runs between two words."""
    groups: dict[tuple[int, int], list[Word]] = {}
    for w in words:
        groups.setdefault((w.block, w.line), []).append(w)
    phrases: list[Phrase] = []
    for ws in groups.values():
        ws.sort(key=lambda w: w.x0)
        cur = [ws[0]]
        for prev, w in itertools.pairwise(ws):
            h = max(prev.y1 - prev.y0, w.y1 - w.y0, 1e-3)
            gap = w.x0 - prev.x1
            split = gap > gap_factor * h
            if not split and segments and segments.v:
                split = segments.v_between(prev.x1 - 0.1, w.x0 + 0.1, (w.y0 + w.y1) / 2)
            if split:
                phrases.append(Phrase(cur))
                cur = [w]
            else:
                cur.append(w)
        phrases.append(Phrase(cur))
    phrases.sort(key=lambda p: (round(p.bbox[1], 1), p.bbox[0]))
    for i, p in enumerate(phrases):
        p.pid = i
    return phrases


def rows_of(phrases: list[Phrase], min_overlap: float = 0.5) -> list[list[Phrase]]:
    """Cluster phrases into visual rows (vertical overlap), each row sorted left -> right."""
    rows: list[list[Phrase]] = []
    for p in sorted(phrases, key=lambda p: (p.cy, p.bbox[0])):
        for row in rows:
            if y_overlap(row[0].bbox, p.bbox) >= min_overlap:
                row.append(p)
                break
        else:
            rows.append([p])
    for row in rows:
        row.sort(key=lambda p: p.bbox[0])
    rows.sort(key=lambda r: min(p.bbox[1] for p in r))
    return rows


def words_in(words: Iterable[Word], box: BBox, tol: float = 0.5) -> list[Word]:
    return [w for w in words if contains_point(box, *center(w.bbox), tol=tol)]


def span_words(phrase: Phrase, start: int, end: int) -> list[Word]:
    """Words of `phrase` overlapping the character span [start, end) of phrase.text."""
    out, pos = [], 0
    for w in phrase.words:
        a, b = pos, pos + len(w.text)
        if a < end and start < b:
            out.append(w)
        pos = b + 1
    return out
