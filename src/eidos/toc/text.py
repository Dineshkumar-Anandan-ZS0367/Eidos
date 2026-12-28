"""Generic text helpers for the TOC stages: normalisation, page words (words.json or pymupdf fallback),
visual line clustering and link annotations. No domain vocabulary here."""

from __future__ import annotations

import logging
import re
import statistics
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property

import pymupdf

from eidos.storage import FileStorage, keys

log = logging.getLogger("eidos.toc")

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−­﹘﹣－"), "-")
_WS = re.compile(r"\s+")


# ---------------------------------------------------------------------------------------------- normalise
def unify_dashes(s: str) -> str:
    return s.translate(_DASHES)


def unaccent(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def collapse_ws(s: str | None) -> str:
    return _WS.sub(" ", s or "").strip()


def norm_doc_number(s: str | None) -> str | None:
    """'B224-020-81-41- 34213' -> 'B224-020-81-41-34213' (no whitespace, unified dashes, upper case)."""
    if not s:
        return None
    t = unaccent(unify_dashes(s)).upper()
    t = _WS.sub("", t)
    t = re.sub(r"-{2,}", "-", t).strip(" .,;:|")
    return t or None


def compact(s: str | None) -> str:
    """Page text for doc-number search: upper case, unified dashes, no whitespace."""
    return _WS.sub("", unaccent(unify_dashes(s or "")).upper())


def norm_title(s: str | None) -> str | None:
    if not s:
        return None
    t = unaccent(unify_dashes(s)).lower()
    t = re.sub(r"[^\w&/+\-\s]", " ", t)
    t = collapse_ws(t)
    return t or None


def norm_text(s: str | None) -> str:
    """Page text for title matching (same normalisation as titles)."""
    return norm_title(s) or ""


# ---------------------------------------------------------------------------------------------- words
@dataclass
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return max(self.y1 - self.y0, 0.1)


@dataclass
class Line:
    words: list[Word]

    @cached_property
    def bbox(self) -> tuple[float, float, float, float]:
        return (min(w.x0 for w in self.words), min(w.y0 for w in self.words),
                max(w.x1 for w in self.words), max(w.y1 for w in self.words))

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def yc(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2


@dataclass
class PageWords:
    page_number: int
    page_w: float
    page_h: float
    words: list[Word] = field(default_factory=list)
    source: str = "words_json"

    @cached_property
    def median_h(self) -> float:
        hs = [w.h for w in self.words]
        return statistics.median(hs) if hs else 10.0

    def text(self, tol_factor: float = 0.5) -> str:
        return "\n".join(ln.text for ln in cluster_lines(self.words, tol_factor))

    def region_text(self, region: dict, tol_factor: float = 0.5) -> str:
        x0, y0 = region.get("x0", 0) * self.page_w, region.get("y0", 0) * self.page_h
        x1, y1 = region.get("x1", 1) * self.page_w, region.get("y1", 1) * self.page_h
        ws = [w for w in self.words if x0 <= w.xc <= x1 and y0 <= w.yc <= y1]
        return "\n".join(ln.text for ln in cluster_lines(ws, tol_factor))


def cluster_lines(words: list[Word], tol_factor: float = 0.5) -> list[Line]:
    """Group words into visual lines by y-centre (tolerance = factor * median word height)."""
    if not words:
        return []
    med = statistics.median(w.h for w in words)
    tol = max(med * tol_factor, 0.5)
    lines: list[list[Word]] = []
    centres: list[float] = []
    for w in sorted(words, key=lambda w: (w.yc, w.x0)):
        if lines and abs(w.yc - centres[-1]) <= tol:
            lines[-1].append(w)
            centres[-1] = statistics.fmean(x.yc for x in lines[-1])
        else:
            lines.append([w])
            centres.append(w.yc)
    return [Line(sorted(ws, key=lambda w: w.x0)) for ws in lines]


class SourcePdf:
    """Lazy handle on the version's source PDF (fallback for words + link annotations)."""

    def __init__(self, storage: FileStorage, version_id, source_uri: str | None = None):
        self.storage = storage
        self.version_id = version_id
        self.source_uri = source_uri
        self._doc = None
        self._failed = False

    def path(self) -> str | None:
        cands = [keys(self.version_id)["source"]]
        if self.source_uri:
            cands.insert(0, self.source_uri)
        for c in cands:
            try:
                if c.startswith("file://") or not c.startswith("/"):
                    if self.storage.exists(c):
                        return str(self.storage.local_path(c))
                else:
                    import os

                    if os.path.exists(c):
                        return c
            except (ValueError, OSError):
                continue
        return None

    def doc(self):
        if self._doc is None and not self._failed:
            p = self.path()
            if p is None:
                self._failed = True
                return None
            try:
                self._doc = pymupdf.open(p)
            except Exception as e:  # noqa: BLE001
                log.warning("cannot open source pdf %s: %r", p, e)
                self._failed = True
        return self._doc

    def page(self, page_number: int):
        d = self.doc()
        if d is None or not (1 <= page_number <= d.page_count):
            return None
        return d[page_number - 1]

    def words(self, page_number: int) -> PageWords | None:
        pg = self.page(page_number)
        if pg is None:
            return None
        m = pg.rotation_matrix
        out = []
        for x0, y0, x1, y1, t, *_ in pg.get_text("words"):
            r = pymupdf.Rect(x0, y0, x1, y1) * m
            out.append(Word(r.x0, r.y0, r.x1, r.y1, t))
        rect = pg.rect  # displayed size
        return PageWords(page_number, rect.width, rect.height, out, source="pymupdf")

    def links(self, page_number: int) -> list[dict]:
        """Internal links: [{"rect": (x0,y0,x1,y1) displayed top-left pt, "target_page": file page 1-based}]."""
        pg = self.page(page_number)
        if pg is None:
            return []
        m = pg.rotation_matrix
        out = []
        try:
            links = pg.get_links()
        except Exception as e:  # noqa: BLE001 - malformed annotations must not break the stage
            log.warning("links unreadable on page %s: %r", page_number, e)
            return []
        for ln in links:
            if ln.get("kind") not in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED):
                continue
            tgt = ln.get("page")
            if tgt is None or tgt < 0:
                continue
            r = pymupdf.Rect(ln["from"]) * m
            out.append({"rect": (r.x0, r.y0, r.x1, r.y1), "target_page": int(tgt) + 1})
        return out

    def close(self):
        if self._doc is not None:
            self._doc.close()
            self._doc = None


def load_page_words(storage: FileStorage, version_id, page_number: int, src: SourcePdf | None = None
                    ) -> PageWords | None:
    key = keys(version_id)["page_words"].format(page=page_number)
    try:
        if storage.exists(key):
            d = storage.get_json(key)
            ws = [Word(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]))
                  for w in d.get("words") or [] if len(w) >= 5 and str(w[4]).strip()]
            return PageWords(page_number, float(d.get("page_w") or 0) or 595.0,
                             float(d.get("page_h") or 0) or 842.0, ws)
    except Exception as e:  # noqa: BLE001 - fall back to the PDF
        log.warning("words.json unreadable for page %s: %r", page_number, e)
    return src.words(page_number) if src is not None else None
