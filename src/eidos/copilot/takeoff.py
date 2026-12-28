"""Plan take-off: counts of TAGGED plan symbols, read from the drawing's own legend (Civil / architectural GA plans).

A building GA plan marks items with short tags ("PD" on every PVC door) and explains them in a legend on the same
sheet ("PD - PVC DOOR"). For a count row of a location-matrix column ("PVC doors" x GATE HOUSE) the take-off:

1. legend index (once per document version and process): every page whose text holds at least `min_legend_entries`
   legend entries `CODE - DESCRIPTION`, with the positions of every standalone word;
2. pages of the location: plan pages (`plan_words`) whose text names the location label or one of its aliases;
3. row -> legend codes: an entry matches when its description words (singularised, stop words dropped) are all words
   of the row's item name - "PVC DOOR" matches "PVC doors (Sintex or equivalent)", "WOODEN DOOR" does not;
4. count: standalone occurrences of the code on the page minus its legend occurrences, one record per tag with its
   position (evidence crop); a drawing printed twice counts once (same drawing number -> the first page kept).

Nothing here names a client, a building or a symbol: patterns and words are configuration (ruleset
copilot_plan_takeoff). Untagged symbols (a WC drawn without a tag) are not counted here.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

from eidos.copilot.contracts import AdjudicationResult, EvidenceItem

log = logging.getLogger(__name__)

RULESET_KEY = "copilot_plan_takeoff"

DEFAULTS: dict = {
    "enabled": True,
    "intents": ["count"],
    "dimension_kinds": ["location"],
    # a legend entry is CODE - DESCRIPTION; its description ends at the next entry, at a token that is itself a
    # legend code (tags printed right after the legend), at a non-word token ("=") or after max words
    "code_pattern": r"^[A-Z]{2,4}\d{0,2}$",
    "dash_tokens": ["-", "–"],
    "max_description_words": 6,
    "min_legend_entries": 2,          # a page with fewer entries has no legend
    "plan_words": ["PLAN"],           # a plan page says so (a schedule or a section is not counted)
    "stop_words": ["OR", "OF", "AND", "THE", "WITH", "FOR", "TO", "IN", "ON", "A", "AN", "EQUIVALENT", "TYPE",
                   "APPROVED", "MAKE", "NOS", "NO", "SIZE", "MM", "THK"],
    "min_description_words": 2,       # a one-word legend description ("DOOR") is too generic to identify an item
    "drawing_number_pattern": r"[A-Z]\d{3}-\d{3}-\d{2}-\d{2}-\d{4,6}",
    "max_pages": 6,                   # plan pages of one location taken into account
    # untagged plan symbols (sanitary fixtures are drawn, not tagged): a vision count on the location's own plan
    # pages, for rows whose item names one of these words. Experimental: every such value goes to engineer review.
    "vision_count": {
        "enabled": True,
        "item_words": ["WC", "W.C", "WATER CLOSET", "URINAL", "WASH BASIN", "WASHBASIN", "SINK", "SHOWER",
                       "EWC", "IWC", "ORISSA PAN"],
        "provider": "default_vlm",
        "max_side": 2048,
        "max_pages": 3,
        # a location's plan pages that also print one of these words come first; when any does, only those count
        "page_hint_words": ["TOILET", "TOILETS", "WC", "URINAL", "URINALS", "BASIN", "LAVATORY", "WASHROOM"],
        # fixtures are too small to see on a whole sheet: the plan is cropped around the clusters of these room
        # labels (page fractions: labels closer than `cluster_gap` join; `crop_pad` added on every side)
        "crop_words": ["TOILET", "TOILETS", "WC", "W.C", "W.C.", "URINAL", "URINALS", "LADIES", "GENTS", "M.TOILET",
                       "F.TOILET", "WASH", "BATH", "CHANGE"],
        "cluster_gap": 0.05,
        "crop_pad": 0.045,
        "max_crops": 4,
        "crop_max_side": 1600,
        "review_note": "counted by a vision model on the location's plan (untagged symbols): verify on the drawing",
    },
}


def settings(s=None) -> tuple[dict, int | None]:
    try:
        from eidos.copilot import caches

        cfg, _rules, ver = caches.ruleset_config(RULESET_KEY, DEFAULTS, s)
        return cfg, ver
    except Exception as e:  # noqa: BLE001 - no DB / no ruleset: code defaults
        log.debug("take-off settings fallback: %s", e)
        return dict(DEFAULTS), None


# ---------------------------------------------------------------------------------------------- text helpers
def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", str(s or "").upper()).strip()


def _squash(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(s or "").upper())


def _sing(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("S") and not w.endswith("SS") else w


def words_of(text: str, cfg: dict) -> list[str]:
    stop = {str(x).upper() for x in cfg.get("stop_words") or []}
    return [_sing(w) for w in _norm(text).split() if len(w) >= 2 and w not in stop and not w.isdigit()]


def _wtext(w) -> str:
    return str(w[4]) if isinstance(w, list | tuple) else str((w or {}).get("text", ""))


def _wbox(w, pw: float, ph: float) -> dict | None:
    try:
        x0, y0, x1, y1 = (float(w[i]) for i in range(4)) if isinstance(w, list | tuple) else (
            float(w["x0"]), float(w["y0"]), float(w["x1"]), float(w["y1"]))
        return {"x0": round(x0 / pw, 5), "y0": round(y0 / ph, 5), "x1": round(x1 / pw, 5), "y1": round(y1 / ph, 5)}
    except Exception:  # noqa: BLE001 - no geometry: evidence without a box
        return None


# ---------------------------------------------------------------------------------------------- legend index
@dataclass
class LegendPage:
    page_number: int
    page_id: str | None
    drawing: str | None
    text: str                                   # normalised page text
    legend: dict[str, str]                      # code -> description
    tags: dict[str, list[dict | None]]          # code -> boxes of every tag on the plan (legend line excluded)


@dataclass
class LegendIndex:
    version_id: str
    pages: list[LegendPage] = field(default_factory=list)


def legend_entries(text: str | list[str], cfg: dict) -> dict[str, str]:
    """{code: description} of the legend entries in a page's words (a list of tokens, or text)."""
    toks = [str(x).strip().upper() for x in (text.split() if isinstance(text, str) else text)]
    code_rx = re.compile(cfg.get("code_pattern") or DEFAULTS["code_pattern"])
    dashes = {str(d) for d in cfg.get("dash_tokens") or DEFAULTS["dash_tokens"]}
    starts = [i for i in range(len(toks) - 2) if code_rx.match(toks[i]) and toks[i + 1] in dashes]
    codes = {toks[i] for i in starts}
    max_words = int(cfg.get("max_description_words") or 6)
    out: dict[str, str] = {}
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(toks)
        desc: list[str] = []
        for tok in toks[i + 2:end]:
            if tok in codes or not re.search(r"[A-Z]", tok) or len(desc) >= max_words:
                break
            desc.append(tok)
        if desc:
            out.setdefault(toks[i], " ".join(desc))
    return out


def page_entry(words: dict, cfg: dict, page_number: int, page_id: str | None = None) -> LegendPage | None:
    """The legend page record of one page's words, or None when the page carries no legend."""
    ws = words.get("words") or []
    raw = " ".join(_wtext(w) for w in ws)
    legend = legend_entries([_wtext(w) for w in ws], cfg)
    if len(legend) < int(cfg.get("min_legend_entries") or 2):
        return None
    pw, ph = float(words.get("page_w") or 1), float(words.get("page_h") or 1)
    tags: dict[str, list[dict | None]] = {}
    for i, w in enumerate(ws):
        raw_tok = _wtext(w).strip()
        tok = raw_tok.strip(".,;:()[]-\u2013").upper()
        if tok not in legend:
            continue
        nxt = _wtext(ws[i + 1]).strip() if i + 1 < len(ws) else ""
        if raw_tok.endswith(("-", "\u2013")) or nxt.startswith(("-", "\u2013")):
            continue  # the legend line itself ("PD - PVC DOOR"), not a tag on the plan
        tags.setdefault(tok, []).append(_wbox(w, pw, ph))
    m = re.search(cfg.get("drawing_number_pattern") or DEFAULTS["drawing_number_pattern"], _squash_keep(raw))
    return LegendPage(page_number=page_number, page_id=page_id, drawing=m.group(0) if m else None,
                      text=_norm(raw), legend=legend, tags=tags)


def _squash_keep(raw: str) -> str:
    """Drawing numbers are printed with stray spaces ("B224-020-81-41- C 02161"): keep dashes, drop spaces and
    single revision letters between the parts."""
    return re.sub(r"-\s+(?:[A-Z]\s+)?", "-", str(raw or "").upper())


_LOCK = threading.Lock()
_INDEXES: dict[str, LegendIndex] = {}


def legend_index(version_id: str) -> LegendIndex:
    """All legend pages of a version (built once per process; concurrent callers wait for the one build)."""
    with _LOCK:
        if str(version_id) in _INDEXES:
            return _INDEXES[str(version_id)]
        from eidos.rag.tools import _page_words
        from eidos.ui_data.read import _rows

        cfg, _ = settings()
        idx = LegendIndex(version_id=str(version_id))
        for p in _rows("SELECT id, page_number FROM pages WHERE document_version_id = :v ORDER BY page_number",
                       v=str(version_id)):
            words = _page_words(str(version_id), int(p["page_number"]))
            if not words:
                continue
            e = page_entry(words, cfg, int(p["page_number"]), str(p["id"]))
            if e is not None:
                idx.pages.append(e)
        log.info("take-off legend index %s: %d legend pages", version_id, len(idx.pages))
        _INDEXES[str(version_id)] = idx
        return idx


# ---------------------------------------------------------------------------------------------- matching
def location_names(req: Any, plan: Any = None) -> list[str]:
    names = [str((getattr(plan, "location_constraints", None) or {}).get("label") or "")]
    names += [str(a) for a in (getattr(plan, "location_constraints", None) or {}).get("aliases") or []]
    names.append(str((getattr(req, "dimension", None) or {}).get("label") or ""))
    return [n for n in dict.fromkeys(x.strip() for x in names) if len(_squash(n)) >= 3]


def names_location(page: LegendPage, names: list[str]) -> bool:
    flat = page.text.replace(" ", "")
    return any(_squash(n) in flat for n in names)


def matching_codes(item_text: str, legend: dict[str, str], cfg: dict) -> list[str]:
    """Legend codes whose description words are all words of the row's item name (most specific first)."""
    item = set(words_of(item_text, cfg))
    need = int(cfg.get("min_description_words") or 2)
    hits = []
    for code, desc in legend.items():
        dw = words_of(desc, cfg)
        if len(dw) >= need and set(dw) <= item:
            hits.append((len(dw), code))
    if not hits:
        return []
    best = max(n for n, _ in hits)
    return [c for n, c in hits if n == best]


def item_text(req: Any) -> str:
    """The row's own item name: its description head (parenthetical and spec tail dropped)."""
    head = re.split(r"\s+-\s+|[,;:]", str(getattr(req, "description_raw", "") or ""), maxsplit=1)[0]
    return re.sub(r"\([^()]*\)?", " ", head)


@dataclass
class Takeoff:
    counted: list[dict] = field(default_factory=list)      # [{code, page_number, page_id, bbox, drawing}]
    pages: list[int] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    drawings: list[str] = field(default_factory=list)
    skipped: str | None = None
    shared: list[dict] = field(default_factory=list)       # other rows whose item the same legend codes match
    vision: bool = False                                   # counted by a vision model (always reviewed)

    def summary(self) -> dict:
        return {"method": "plan_vision_count" if self.vision else "plan_takeoff", "count": len(self.counted),
                "codes": self.codes, "pages": self.pages,
                "drawings": self.drawings, "skipped": self.skipped, "shared_with": self.shared}


def takeoff(req: Any, plan: Any, indexes: list[LegendIndex], cfg: dict) -> Takeoff:
    out = Takeoff()
    names = location_names(req, plan)
    if not names:
        out.skipped = "no location to look for"
        return out
    plan_words = [str(w).upper() for w in cfg.get("plan_words") or []]
    seen_drawings: set[str] = set()
    for idx in indexes:
        for pg in idx.pages:
            if not names_location(pg, names) or (plan_words and not any(w in pg.text.split() for w in plan_words)):
                continue
            codes = matching_codes(item_text(req), pg.legend, cfg)
            if not codes:
                continue
            key = pg.drawing or f"page:{pg.page_number}"
            if key in seen_drawings:
                continue  # the same drawing printed again
            seen_drawings.add(key)
            found = 0
            for code in codes:
                for b in pg.tags.get(code) or []:
                    out.counted.append({"code": code, "page_number": pg.page_number, "page_id": pg.page_id,
                                        "bbox": b, "drawing": pg.drawing, "description": pg.legend[code]})
                    found += 1
            if found:
                out.pages.append(pg.page_number)
                out.codes = sorted({*out.codes, *codes})
                if pg.drawing:
                    out.drawings.append(pg.drawing)
            if len(out.pages) >= int(cfg.get("max_pages") or 6):
                break
    if not out.counted:
        out.skipped = "no tagged symbol of this item on the location's plans"
    return out


VISION_PROMPT = """You are counting symbols on part of ONE architectural floor plan (a crop around its toilet rooms).
Item: {item}. Location (building): {location}.
Count every {item} symbol drawn on this plan that belongs to this building. Count only drawn symbols, not text,
legend entries, schedules or other buildings shown on the sheet. If the plan shows no such symbol, the count is 0.
Usual plan symbols: a water closet is an oval bowl with a rectangular cistern behind it, inside a WC cubicle; a
urinal is a small half-round or U shape fixed to a wall, often several in a row; a wash basin is a small oval or
rectangle on a wall or set into a counter (several basins may share one counter); a sink is a rectangle with a
drainer. Look at every room of the crop.
Return JSON: {{"count": <integer>, "boxes": [{{"x0": <0..1>, "y0": <0..1>, "x1": <0..1>, "y1": <0..1>}}, ...],
"symbol": "<how the symbol is drawn>", "visible": <true when the plan is legible enough to count>,
"confidence": <0..1>}}. One box per counted symbol, page coordinates as fractions."""

VISION_SCHEMA = {"type": "object", "properties": {
    "count": {"type": "integer"}, "symbol": {"type": "string"}, "visible": {"type": "boolean"},
    "confidence": {"type": "number"},
    "boxes": {"type": "array", "items": {"type": "object", "properties": {
        "x0": {"type": "number"}, "y0": {"type": "number"}, "x1": {"type": "number"}, "y1": {"type": "number"}}}}},
    "required": ["count", "boxes", "visible"]}


def vision_item(req: Any, cfg: dict) -> str | None:
    """The row's item (its name up to "of <make>") when it is one of the configured untagged plan symbols."""
    vc = cfg.get("vision_count") or {}
    name = re.split(r"\s+OF\s+|[,;:(]", " ".join(item_text(req).split()), maxsplit=1, flags=re.IGNORECASE)[0].strip()
    head = " " + _squash_keep(name) + " "
    for w in vc.get("item_words") or []:
        if f" {_squash_keep(str(w))} " in head:
            return name[:60]
    return None


_PLAN_PAGES: dict[str, list[tuple]] = {}


def fixture_crops(version_id: str, page_number: int, vc: dict) -> list[dict]:
    """Page-fraction crops around the clusters of room labels where fixtures are drawn (largest clusters first)."""
    from eidos.rag.tools import _page_words

    w = _page_words(str(version_id), int(page_number)) or {}
    pw, ph = float(w.get("page_w") or 0), float(w.get("page_h") or 0)
    if not pw or not ph:
        return []
    want = {str(x).upper() for x in vc.get("crop_words") or []}
    boxes = [b for b in (_wbox(x, pw, ph) for x in w.get("words") or [] if _wtext(x).upper() in want) if b]
    gap, pad = float(vc.get("cluster_gap") or 0.05), float(vc.get("crop_pad") or 0.045)
    clusters: list[list[dict]] = []
    for b in boxes:
        near = [c for c in clusters if any(abs(b["x0"] - o["x0"]) <= gap and abs(b["y0"] - o["y0"]) <= gap for o in c)]
        merged = [b] + [o for c in near for o in c]
        clusters = [c for c in clusters if c not in near] + [merged]
    clusters.sort(key=len, reverse=True)
    out = []
    for c in clusters[: int(vc.get("max_crops") or 4)]:
        out.append({"x0": round(max(0.0, min(o["x0"] for o in c) - pad), 4),
                    "y0": round(max(0.0, min(o["y0"] for o in c) - pad), 4),
                    "x1": round(min(1.0, max(o["x1"] for o in c) + pad), 4),
                    "y1": round(min(1.0, max(o["y1"] for o in c) + pad), 4)})
    return out


def plan_pages(version_id: str, cfg: dict) -> list[tuple]:
    """[(page_number, page_id, page words, drawing number)] of the drawing pages that say PLAN (cached). Title blocks
    come out of the text layer in scrambled order ("HOUSE GATE"), so a location is matched by its words."""
    with _LOCK:
        if version_id in _PLAN_PAGES:
            return _PLAN_PAGES[version_id]
    from eidos.ui_data.read import _rows

    words = [str(w).upper() for w in cfg.get("plan_words") or ["PLAN"]]
    fams = [str(f) for f in (cfg.get("vision_count") or {}).get("page_families") or ["drawing"]]
    rx = re.compile(cfg.get("drawing_number_pattern") or DEFAULTS["drawing_number_pattern"])
    out = []
    for r in _rows("SELECT id, page_number, full_text FROM pages WHERE document_version_id = :v "
                   "AND page_family = ANY(:f) ORDER BY page_number", v=str(version_id), f=fams):
        up = str(r["full_text"] or "").upper()
        if any(w in up.split() for w in words):
            m = rx.search(_squash_keep(up))
            out.append((int(r["page_number"]), str(r["id"]), set(re.findall(r"[A-Z0-9]+", up)),
                        m.group(0) if m else None))
    with _LOCK:
        _PLAN_PAGES[version_id] = out
    return out


def vision_count(req: Any, plan: Any, version_ids: list[str], cfg: dict, *, client=None,
                 loader=None) -> Takeoff | None:
    """Untagged symbols of the row's item counted by a vision model on the location's plan pages (the pages the
    tagged take-off already identifies: plan pages naming the location). One record per counted symbol with its box;
    a drawing printed twice counts once. None when it does not apply."""
    vc = cfg.get("vision_count") or {}
    if not vc.get("enabled", True):
        return None
    item = vision_item(req, cfg)
    names = location_names(req, plan)
    if not item or not names:
        return None
    from eidos.copilot import caches

    pages = []
    seen: set[str] = set()
    name_words = [set(re.findall(r"[A-Z0-9]+", n.upper())) for n in names]
    for v in version_ids or []:
        for pn, pid, words, drawing in plan_pages(str(v), cfg):
            if not any(nw and nw <= words for nw in name_words):
                continue
            key = drawing or f"page:{pn}"
            if key not in seen:
                seen.add(key)
                pg = LegendPage(page_number=pn, page_id=pid, drawing=drawing, text="", legend={}, tags={})
                pg.version_id = str(v)
                pages.append(pg)
    out = Takeoff()
    if not pages:
        out.skipped = "no plan page of this location"
        return out
    hints = {str(w).upper() for w in vc.get("page_hint_words") or []}
    words_of_page = {pn: w for v in version_ids or [] for pn, _pid, w, _d in plan_pages(str(v), cfg)}
    hinted = [pg for pg in pages if hints & words_of_page.get(pg.page_number, set())]
    pages = hinted or pages
    if loader is None:
        from eidos.rag.tools import load_image_png as loader
    if client is None:
        from eidos.providers import get_chat_client

        client = get_chat_client(str(vc.get("provider") or "default_vlm"))
    from eidos.providers.openai_compat import image_part

    for pg in pages[: int(vc.get("max_pages") or 3)]:
        found = 0
        for crop in fixture_crops(getattr(pg, "version_id", str(version_ids[0])), pg.page_number, vc):
            ck = ("vcount:" + caches.plan_key({"page": pg.page_id, "item": item.upper(), "loc": names[0].upper(),
                                               "crop": crop},
                                              {"model": getattr(client, "model_name", None) or str(vc.get("provider")),
                                               "prompt": caches.stable_hash(VISION_PROMPT)}))[:64]
            d = caches.get_plan(ck)
            if not isinstance(d, dict):
                png = loader(str(pg.page_id), crop, int(vc.get("crop_max_side") or 1600))
                if not png:
                    continue
                try:
                    res = client.chat([{"role": "user", "content": [
                        {"type": "text", "text": VISION_PROMPT.format(item=item, location=names[0])},
                        image_part(png)]}], json_schema=VISION_SCHEMA, schema_name="plan_symbol_count")
                except Exception as e:  # noqa: BLE001 - a failed call counts nothing
                    log.warning("vision count failed on page %s: %s", pg.page_number, e)
                    continue
                d = res.parsed if isinstance(getattr(res, "parsed", None), dict) else {}
                caches.put_plan(ck, d, {"page": pg.page_id, "item": item, "crop": crop}, {"kind": "vision_count"})
            if not d.get("visible", True):
                continue
            boxes = [b for b in d.get("boxes") or [] if isinstance(b, dict)
                     and all(isinstance(b.get(k), (int, float)) for k in ("x0", "y0", "x1", "y1"))]
            n = int(d.get("count") or 0)
            if n <= 0 or len(boxes) != n:  # every counted symbol must be located: no box, no count
                continue
            w, h = crop["x1"] - crop["x0"], crop["y1"] - crop["y0"]
            for b in boxes:  # crop fractions -> page fractions
                pb = {"x0": round(crop["x0"] + b["x0"] * w, 5), "y0": round(crop["y0"] + b["y0"] * h, 5),
                      "x1": round(crop["x0"] + b["x1"] * w, 5), "y1": round(crop["y0"] + b["y1"] * h, 5)}
                cx, cy = (pb["x0"] + pb["x1"]) / 2, (pb["y0"] + pb["y1"]) / 2
                if any(abs(cx - (c["bbox"]["x0"] + c["bbox"]["x1"]) / 2) < 0.004 and
                       abs(cy - (c["bbox"]["y0"] + c["bbox"]["y1"]) / 2) < 0.004
                       for c in out.counted if c["page_number"] == pg.page_number):
                    continue  # the same symbol seen in two overlapping crops
                out.counted.append({"code": item, "page_number": pg.page_number, "page_id": pg.page_id, "bbox": pb,
                                    "drawing": pg.drawing,
                                    "description": f"{item} (drawn symbol: {d.get('symbol') or '?'})"})
                found += 1
        if found:
            out.pages.append(pg.page_number)
            if pg.drawing:
                out.drawings.append(pg.drawing)
    out.codes = [item]
    out.vision = True
    if not out.counted:
        out.skipped = "the vision count located no symbol of this item on the location's plans"
    return out


def takeoff_for(req: Any, plan: Any, version_ids: list[str]) -> Takeoff | None:
    """The take-off of one requirement, or None when it does not apply (not a count, not a location column)."""
    cfg, _ = settings()
    if not cfg.get("enabled", True):
        return None
    if getattr(plan, "intent", None) not in (cfg.get("intents") or ["count"]):
        return None
    if str((getattr(req, "dimension", None) or {}).get("kind") or "") not in set(cfg.get("dimension_kinds") or []):
        return None
    t = takeoff(req, plan, [legend_index(str(v)) for v in version_ids or []], cfg)
    if t.counted:
        t.shared = shared_rows(req, t, [legend_index(str(v)) for v in version_ids or []], cfg)
    elif vision_item(req, cfg):  # untagged symbols: the vision count on the same plan pages
        v = vision_count(req, plan, version_ids, cfg)
        if v is not None:
            return v
    return t


def shared_rows(req: Any, t: Takeoff, indexes: list[LegendIndex], cfg: dict, sibs: list | None = None) -> list[dict]:
    """Other count rows of the same sheet and location whose item the same legend codes match ("pressed steel
    door" and "pressed steel hollow flush door" both match "SD - STEEL DOOR"): the legend cannot tell them apart,
    so neither row may take the tags silently."""
    if sibs is None:
        try:
            from eidos.copilot.census import siblings

            sibs = siblings(req)
        except Exception as e:  # noqa: BLE001 - no siblings known: no check
            log.debug("take-off siblings unavailable: %s", e)
            return []
    legends = [pg.legend for idx in indexes for pg in idx.pages if pg.page_number in set(t.pages)]
    out = []
    for s in sibs:
        codes = {c for lg in legends for c in matching_codes(item_text(s), lg, cfg)}
        common = sorted(codes & set(t.codes))
        if common:
            out.append({"row": s.source_row, "item": s.item_code, "codes": common})
    return out


def to_adjudication(req: Any, t: Takeoff, version_ids: list[str]) -> tuple[AdjudicationResult, list[EvidenceItem]] | None:
    """One record of 1 per tagged symbol, each with its page and position - summed by eidos.copilot.calc. Several
    contributing drawings are flagged for review (a plan and its enlarged detail may show the same doors)."""
    if not t.counted:
        return None
    unit = getattr(req, "unit_raw", None) or getattr(req, "unit_normalized", None)
    vid = str(version_ids[0]) if version_ids else None
    cands, evidence = [], []
    for i, c in enumerate(t.counted):
        ev = EvidenceItem(ref_kind="page", ref_id=c["page_id"], document_version_id=vid, doc_number=c["drawing"],
                          page_id=c["page_id"], page_number=c["page_number"], bbox=c["bbox"],
                          source_type="plan_tag", source_text=f"{c['code']} ({c['code']} - {c['description']})",
                          retrieval_method="plan_takeoff", score=1.0, role="support",
                          extracted={"tag": c["code"], "legend": c["description"], "value": 1, "unit": unit})
        evidence.append(ev)
        cands.append({"value": 1, "unit": unit, "evidence": [ev], "basis": "aggregated",
                      "tag": f"{c['code']}@{c['page_number']}#{i}", "label": c["code"],
                      "notes": f"{c['code']} = {c['description']}"})
    conflicts = [{"kind": "shared_tags", "row": s["row"], "item": s["item"],
                  "message": f"the legend codes {', '.join(s['codes'])} also match row {s['item'] or s['row']}: the "
                             "drawing does not tell the two items apart - split them by review"} for s in t.shared]
    if t.vision and cands:
        cfg, _ = settings()
        cands[0]["review"] = [str((cfg.get("vision_count") or {}).get("review_note") or "vision count: verify")]
        for e in evidence:
            e.retrieval_method, e.source_type = "plan_vision_count", "plan_symbol"
    if len(set(t.drawings)) > 1:
        conflicts.append({"kind": "several_drawings", "message": "tags counted on several drawings of this location "
                          f"({', '.join(sorted(set(t.drawings)))}): check that they do not show the same items"})
    adj = AdjudicationResult(requirement_id=str(getattr(req, "id", "")), candidates=cands, conflicts=conflicts,
                             insufficient=False, missing_fields=[])
    return adj, evidence


__all__ = [
    "DEFAULTS",
    "RULESET_KEY",
    "LegendIndex",
    "LegendPage",
    "Takeoff",
    "item_text",
    "legend_entries",
    "legend_index",
    "location_names",
    "matching_codes",
    "names_location",
    "page_entry",
    "settings",
    "shared_rows",
    "takeoff",
    "takeoff_for",
    "to_adjudication",
    "words_of",
]
