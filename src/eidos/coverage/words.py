"""Word accounting primitives (pure functions, no DB): word normalisation, claiming by box + text, and clustering
of unclaimed words into lines and blocks.

All boxes are normalized top-left {x0, y0, x1, y1} (eidos.geometry)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_EDGE_PUNCT = re.compile(r"^[\W_]+|[\W_]+$")
_WS = re.compile(r"\s+")


def word_token(text: str) -> str:
    """Case-folded word without leading / trailing punctuation ("(B16.9)," -> "b16.9")."""
    return _EDGE_PUNCT.sub("", (text or "").casefold())


def compact(text: str | None) -> str:
    """Case-folded text without whitespace (substring tests survive different line breaks / spacing)."""
    return _WS.sub("", (text or "").casefold())


@dataclass
class NWord:
    idx: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    token: str
    block: int = 0
    line: int = 0

    @property
    def h(self) -> float:
        return max(self.y1 - self.y0, 1e-6)

    @property
    def box(self) -> dict:
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}


def normalize_words(words, page_w: float, page_h: float) -> list[NWord]:
    """eidos.extract.common.Word (points, top-left) -> NWord (normalized), clamped to the page."""
    out = []
    if not page_w or not page_h:
        return out
    for i, w in enumerate(words):
        x0, x1 = sorted((w.x0 / page_w, w.x1 / page_w))
        y0, y1 = sorted((w.y0 / page_h, w.y1 / page_h))
        x0, y0, x1, y1 = (min(max(v, 0.0), 1.0) for v in (x0, y0, x1, y1))
        if x1 <= x0 or y1 <= y0:
            x1, y1 = min(1.0, x0 + 1e-4), min(1.0, y0 + 1e-4)
        out.append(NWord(i, x0, y0, x1, y1, w.text, word_token(w.text), getattr(w, "block", 0),
                         getattr(w, "line", 0)))
    return out


@dataclass
class Claimer:
    """Something that can account for words: an object box (+ its text), an evidence box, boilerplate."""
    box: dict
    kind: str  # object | boilerplate
    ref: str  # object id / region id / "triage"
    text: str | None = None  # compact text; None = claims by geometry alone
    stage: str | None = None


def overlap_share(w: NWord, b: dict) -> float:
    ix = min(w.x1, b["x1"]) - max(w.x0, b["x0"])
    iy = min(w.y1, b["y1"]) - max(w.y0, b["y0"])
    if ix <= 0 or iy <= 0:
        return 0.0
    return (ix * iy) / max((w.x1 - w.x0) * (w.y1 - w.y0), 1e-12)


class _Grid:
    """Uniform grid over the unit square so each word only meets the claimers near it."""

    def __init__(self, items: list[Claimer], n: int = 16):
        self.n = n
        self.cells: dict[tuple[int, int], list[int]] = {}
        for i, c in enumerate(items):
            for gx in range(self._c(c.box["x0"]), self._c(c.box["x1"]) + 1):
                for gy in range(self._c(c.box["y0"]), self._c(c.box["y1"]) + 1):
                    self.cells.setdefault((gx, gy), []).append(i)

    def _c(self, v: float) -> int:
        return min(self.n - 1, max(0, int(v * self.n)))

    def near(self, w: NWord) -> list[int]:
        out: set[int] = set()
        for gx in range(self._c(w.x0), self._c(w.x1) + 1):
            for gy in range(self._c(w.y0), self._c(w.y1) + 1):
                out.update(self.cells.get((gx, gy), ()))
        return sorted(out)


def claim_words(words: list[NWord], claimers: list[Claimer], *, min_overlap: float = 0.5) -> list[Claimer | None]:
    """For every word the first claimer (objects before boilerplate) whose box covers >= min_overlap of the
    word and whose text (when it has one) contains the word's token; None when nobody claims it."""
    order = sorted(range(len(claimers)), key=lambda i: (claimers[i].kind != "object", i))
    ranked = [claimers[i] for i in order]
    grid = _Grid(ranked)
    out: list[Claimer | None] = []
    for w in words:
        hit = None
        for i in grid.near(w):
            c = ranked[i]
            if overlap_share(w, c.box) < min_overlap:
                continue
            if c.text is not None and w.token and w.token not in c.text:
                continue
            hit = c
            break
        out.append(hit)
    return out


@dataclass
class Line:
    words: list[NWord] = field(default_factory=list)

    @property
    def box(self) -> dict:
        return {"x0": min(w.x0 for w in self.words), "y0": min(w.y0 for w in self.words),
                "x1": max(w.x1 for w in self.words), "y1": max(w.y1 for w in self.words)}

    @property
    def h(self) -> float:
        b = self.box
        return max(b["y1"] - b["y0"], 1e-6)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in sorted(self.words, key=lambda w: w.x0))


def cluster_lines(words: list[NWord], *, y_overlap: float = 0.5, max_gap_h: float = 3.0) -> list[Line]:
    """Words -> lines (left to right): a word joins a line it overlaps vertically and follows within
    max_gap_h x its height."""
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: (w.x0, w.y0, w.idx)):
        best = None
        for ln in lines:
            b = ln.box
            iy = min(w.y1, b["y1"]) - max(w.y0, b["y0"])
            if iy < y_overlap * min(w.h, ln.h):
                continue
            gap = w.x0 - b["x1"]
            if -0.5 * w.h <= gap <= max_gap_h * w.h:
                best = ln
                break
        if best is None:
            lines.append(Line([w]))
        else:
            best.words.append(w)
    return sorted(lines, key=lambda ln: (round(ln.box["y0"], 4), ln.box["x0"]))


def cluster_blocks(lines: list[Line], *, max_gap_h: float = 1.0, x_tolerance: float = 0.05) -> list[list[Line]]:
    """Lines -> blocks (top to bottom): a line joins the block whose last line sits just above it (gap <=
    max_gap_h x line height) and overlaps it horizontally or starts within x_tolerance of it."""
    blocks: list[list[Line]] = []
    for ln in lines:
        b = ln.box
        target = None
        for blk in reversed(blocks):
            last = blk[-1].box
            gap = b["y0"] - last["y1"]
            if not -0.5 * ln.h <= gap <= max_gap_h * ln.h:
                continue
            ix = min(b["x1"], last["x1"]) - max(b["x0"], last["x0"])
            if ix > 0 or abs(b["x0"] - last["x0"]) <= x_tolerance:
                target = blk
                break
        if target is None:
            blocks.append([ln])
        else:
            target.append(ln)
    return blocks
