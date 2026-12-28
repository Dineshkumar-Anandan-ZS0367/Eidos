"""Reader output model: zones (-> regions) and items (-> information objects), plus shared page state."""

from __future__ import annotations

from dataclasses import dataclass, field

from eidos.extract.readers._layout import BBox, PageInput, Phrase, norm_key, rx

try:  # same key as the ingest triage (lower case, digits -> '#'), owned by extract-docling
    from eidos.extract.common import boilerplate_key as _bp_key
except ImportError:  # pragma: no cover - common.py not available yet
    def _bp_key(text: str) -> str:
        return norm_key(text)


@dataclass
class Zone:
    key: str  # unique within the page, e.g. "title_block", "view:2"
    kind: str  # region_type taxonomy key
    bbox: BBox
    label: str | None = None
    subtype: str | None = None
    confidence: float | None = None
    detector: str = "rules"
    boilerplate: bool = False
    meta: dict = field(default_factory=dict)
    parent: str | None = None  # Zone.key of the enclosing zone (views: the drawing area / enclosing view)


@dataclass
class Item:
    object_type: str
    subtype: str | None = None
    title: str | None = None
    text: str | None = None
    structured: dict = field(default_factory=dict)
    bbox: BBox | None = None
    confidence: float | None = None
    zone: str | None = None  # Zone.key the object belongs to
    evidence: list[tuple[BBox, str]] = field(default_factory=list)
    children: list[Item] = field(default_factory=list)
    table: dict | None = None  # {"title","columns":[..],"rows":[{"type","cells":[{"text","bbox"}],"bbox"}]}
    boilerplate: bool = False
    meta: dict = field(default_factory=dict)


@dataclass
class PageState:
    """Mutable state shared by the readers of one page (claimed phrases keep readers from double-reading)."""

    pi: PageInput
    rules: dict[str, list[dict]]  # ruleset_key -> rules
    zones: list[Zone] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    claimed: set[int] = field(default_factory=set)
    fields: dict = field(default_factory=dict)  # title-block / header fields found so far
    stop_heading_rx: list = field(default_factory=list)
    _bp: set[str] | None = None

    def ruleset(self, key: str) -> list[dict]:
        return self.rules.get(key) or []

    def claim(self, phrases) -> None:
        self.claimed.update(p.pid for p in phrases)

    def free(self, phrases=None) -> list[Phrase]:
        return [p for p in (phrases if phrases is not None else self.pi.phrases) if p.pid not in self.claimed]

    def zone(self, key: str) -> Zone | None:
        return next((z for z in self.zones if z.key == key), None)

    def zones_of(self, kind: str) -> list[Zone]:
        return [z for z in self.zones if z.kind == kind]

    def is_stop_heading(self, text: str) -> bool:
        return any(r.search(text) for r in self.stop_heading_rx)

    def is_boilerplate(self, text: str) -> bool:
        if self._bp is None:
            self._bp = {_bp_key(t) for t in self.pi.boilerplate if t}
        if self._bp and _bp_key(text) in self._bp:
            return True
        k = norm_key(text)
        for r in self.ruleset("drawing_zones"):
            if r.get("kind") == "boilerplate" and r.get("pattern") and rx(r["pattern"], r.get("flags", "i")).search(k):
                return True
        return False


@dataclass
class PageAnalysis:
    zones: list[Zone]
    items: list[Item]
    metadata: dict  # per-page summary (drawingType, drawingNumber, ... findings)
    classification: dict | None
    edges: list = field(default_factory=list)  # segment.bind.EdgeSpec (same-sheet bindings)
    coverage: dict | None = None  # word / ink accounting (segment.account_page)
    sheet: object = None  # segment.SheetResult (panels, labels, callouts, stats)


def nbox(b, pi) -> dict | None:
    """Points bbox -> normalized top-left dict (None-safe)."""
    from eidos.geometry import norm_bbox

    return norm_bbox(*b, pi.page_w, pi.page_h) if b else None
