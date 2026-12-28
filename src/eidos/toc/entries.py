"""TOC entries: row-line assembly (wrapped rows), flags, link attachment, two-parser reconciliation.

Both parsers (geometric over words.json, Docling table structure) emit RowLines - one visual/table row with
cell texts per column role - and share the same assembly logic for wrapped rows.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from rapidfuzz import fuzz

from eidos.registry.rules import evaluate, evaluate_first
from eidos.toc.config import TocConfig
from eidos.toc.text import collapse_ws, norm_doc_number, norm_title

COLUMNS = ("doc_number", "revision", "title", "page")


@dataclass
class RowLine:
    toc_page: int  # file page number of the TOC page
    cells: dict[str, str]
    bbox: tuple[float, float, float, float] | None = None  # displayed top-left points
    page_w: float = 0.0
    page_h: float = 0.0
    raw_text: str = ""


@dataclass
class Entry:
    toc_page: int
    doc_number: str | None = None
    revision: str | None = None
    title: str | None = None
    printed_page_raw: str | None = None
    printed_page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    page_w: float = 0.0
    page_h: float = 0.0
    n_lines: int = 0
    printed_section: str | None = None
    # derived
    doc_number_normalized: str | None = None
    title_normalized: str | None = None
    flags: dict = field(default_factory=dict)
    link_target_page: int | None = None  # file page from link annotation
    link_target_pack: int | None = None
    link_conflict: bool = False
    pack_start: int | None = None
    sources: list[str] = field(default_factory=list)
    agreement: dict = field(default_factory=dict)
    confidence: float = 0.0
    alt: dict = field(default_factory=dict)  # values from the other parser when they differ
    order: int = 0

    def to_json(self) -> dict:
        d = asdict(self)
        d["bbox_normalized"] = self.bbox_norm()
        return d

    def bbox_norm(self) -> dict | None:
        if not self.bbox or not self.page_w or not self.page_h:
            return None
        from eidos.geometry import norm_bbox

        return norm_bbox(*self.bbox, self.page_w, self.page_h)


def _union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def parse_page_value(raw: str | None, cfg: TocConfig) -> int | None:
    if not raw:
        return None
    rx = cfg.rx("page_value_regex")
    for tok in [raw.strip(), *raw.split()]:
        m = rx.match(tok) if rx else None
        if m:
            try:
                return int(m.group("page"))
            except (IndexError, ValueError):
                return None
    return None


def _ends_with_cont(s: str | None, cfg: TocConfig) -> bool:
    s = (s or "").rstrip()
    return bool(s) and s[-1] in (cfg.p("continuation_chars") or "")


def _starts_with_cont(s: str | None, cfg: TocConfig) -> bool:
    s = (s or "").lstrip()
    return bool(s) and s[0] in (cfg.p("continuation_chars") or "")


def _join_doc(a: str | None, b: str) -> str:
    if not a:
        return b
    return a + b if a.rstrip()[-1:] in "-/_." or b.lstrip()[:1] in "-/_." else a + " " + b


def is_section_heading(text: str, cfg: TocConfig) -> bool:
    out = evaluate_first(cfg.rules.get("toc_section_headings") or [], {"text": text})
    return bool(out and out.get("heading"))


def assemble(lines: list[RowLine], cfg: TocConfig) -> list[Entry]:
    """Merge wrapped row-lines into entries.

    A line starts a new entry when (a) it carries a page number and the current entry already has one, or
    (b) it carries a doc-number fragment that looks like the start of a new number (revision present or
    doc_number_start_regex) while the current doc number is complete (no trailing continuation char).
    Any other line continues the current entry (wrapped doc number / title, vertically-centred page cell)."""
    start_rx = cfg.rx("doc_number_start_regex")
    out: list[Entry] = []
    cur: Entry | None = None
    section: str | None = None
    for ln in lines:
        c = {k: collapse_ws(v) for k, v in ln.cells.items() if k in COLUMNS and collapse_ws(v)}
        if not c:
            continue
        page_val = parse_page_value(c.get("page"), cfg)
        docc, rev, title = c.get("doc_number"), c.get("revision"), c.get("title")
        if not docc and page_val is None and not rev and title is not None:
            full = collapse_ws(ln.raw_text or title)
            if is_section_heading(full, cfg):
                section = full
                if cur is not None:
                    out.append(cur)
                    cur = None
                continue
        starts = cur is None
        if not starts and page_val is not None and cur.printed_page is not None:
            starts = True
        if (not starts and docc and cur.doc_number and not _ends_with_cont(cur.doc_number, cfg)
                and not _starts_with_cont(docc, cfg) and (rev or (start_rx and start_rx.match(docc)))):
            starts = True
        if not starts and docc and not cur.doc_number and cur.printed_page is not None and cur.title:
            starts = True  # previous entry was title-only and complete
        if starts:
            if cur is not None:
                out.append(cur)
            cur = Entry(toc_page=ln.toc_page, page_w=ln.page_w, page_h=ln.page_h, printed_section=section)
        if docc:
            cur.doc_number = _join_doc(cur.doc_number, docc)
        if rev and not cur.revision:
            cur.revision = rev
        if title:
            cur.title = f"{cur.title} {title}" if cur.title else title
        if c.get("page") and cur.printed_page is None:
            cur.printed_page_raw = c.get("page")
            cur.printed_page = page_val
        if ln.toc_page == cur.toc_page:
            cur.bbox = _union(cur.bbox, ln.bbox)
        cur.n_lines += 1
    if cur is not None:
        out.append(cur)
    return [e for e in out if e.doc_number or e.title]


def finalize(e: Entry, cfg: TocConfig) -> Entry:
    """Normalise fields and apply entry flags (toc_entry_flags)."""
    e.doc_number = collapse_ws(e.doc_number) or None
    e.title = collapse_ws(e.title) or None
    if e.revision:
        strip = cfg.rx("revision_strip_regex")
        rev = strip.sub("", e.revision).strip() if strip else e.revision.strip()
        e.revision = rev.upper() or None
    e.doc_number_normalized = norm_doc_number(e.doc_number)
    title_for_norm = e.title or ""
    for out in evaluate(cfg.rules.get("toc_entry_flags") or [],
                        {"title": e.title or "", "doc_number": e.doc_number or "", "revision": e.revision or ""}):
        if out.get("flag"):
            e.flags[out["flag"]] = True
        if out.get("strip_regex"):
            title_for_norm = re.sub(out["strip_regex"], "", title_for_norm, flags=re.IGNORECASE)
    e.title_normalized = norm_title(title_for_norm)
    return e


# ---------------------------------------------------------------------------------------------- links
def attach_links(entries: list[Entry], links_by_page: dict[int, list[dict]], cfg: TocConfig) -> None:
    """A link rect vertically overlapping an entry's rows gives the authoritative target page."""
    min_ov = float(cfg.p("link_min_overlap", 0.5))
    for e in entries:
        if not e.bbox:
            continue
        best, best_ov = None, 0.0
        targets = set()
        for ln in links_by_page.get(e.toc_page, []):
            _, y0, _, y1 = ln["rect"]
            ov = min(y1, e.bbox[3]) - max(y0, e.bbox[1])
            h = max(y1 - y0, 0.1)
            if ov / h >= min_ov:
                targets.add(ln["target_page"])
                if ov > best_ov:
                    best, best_ov = ln, ov
        if best is not None:
            e.link_target_page = best["target_page"]
            e.link_conflict = len(targets) > 1


# ---------------------------------------------------------------------------------------------- reconcile
def _match(a: Entry, b: Entry, cfg: TocConfig) -> float:
    if a.toc_page != b.toc_page:
        return 0.0
    if a.doc_number_normalized and b.doc_number_normalized:
        if a.doc_number_normalized == b.doc_number_normalized:
            return 100.0
        s = fuzz.ratio(a.doc_number_normalized, b.doc_number_normalized)
        return s if s >= float(cfg.p("reconcile_doc_min_score", 92)) else 0.0
    if a.title_normalized and b.title_normalized and a.printed_page == b.printed_page:
        s = fuzz.ratio(a.title_normalized, b.title_normalized)
        return s if s >= float(cfg.p("reconcile_title_min_score", 85)) else 0.0
    return 0.0


def reconcile(geo: list[Entry], dl: list[Entry] | None, cfg: TocConfig) -> list[Entry]:
    """Pair entries of the two parsers on the same TOC page (doc number exact/fuzzy, else title+page).
    Agreement raises confidence; disagreements keep the geometric value and record the alternative."""
    for e in geo:
        e.sources = ["geometric"]
    if not dl:
        for e in geo:
            e.confidence = cfg.conf("geometric_only")
        return geo
    for e in dl:
        e.sources = ["docling"]
    used: set[int] = set()
    out: list[Entry] = []
    title_min = float(cfg.p("reconcile_title_min_score", 85))
    for g in geo:
        best_j, best_s = None, 0.0
        for j, d in enumerate(dl):
            if j in used:
                continue
            s = _match(g, d, cfg)
            if s > best_s:
                best_j, best_s = j, s
        if best_j is None:
            g.confidence = cfg.conf("geometric_only")
            out.append(g)
            continue
        used.add(best_j)
        d = dl[best_j]
        g.sources = ["geometric", "docling"]
        tscore = (fuzz.ratio(g.title_normalized or "", d.title_normalized or "")
                  if g.title_normalized or d.title_normalized else 100.0)
        agree = {
            "doc_number": g.doc_number_normalized == d.doc_number_normalized,
            "page": g.printed_page == d.printed_page,
            "revision": (g.revision or "") == (d.revision or ""),
            "title_score": round(tscore, 1),
        }
        g.agreement = agree
        for k in ("doc_number", "revision", "title", "printed_page"):
            gv, dv = getattr(g, k), getattr(d, k)
            if gv in (None, "") and dv not in (None, ""):
                setattr(g, k, dv)
            elif dv not in (None, "") and gv != dv:
                g.alt[k] = dv
        if g.bbox is None and d.bbox is not None:
            g.bbox, g.page_w, g.page_h = d.bbox, d.page_w, d.page_h
        ok = agree["doc_number"] and agree["page"] and tscore >= title_min
        g.confidence = cfg.conf("both_agree") if ok else cfg.conf("both_conflict")
        out.append(g)
    for j, d in enumerate(dl):
        if j not in used:
            d.confidence = cfg.conf("docling_only")
            out.append(d)
    # restore TOC order: page, then vertical position (docling-only rows without bbox go last on their page)
    out.sort(key=lambda e: (e.toc_page, e.bbox[1] if e.bbox else 1e9, e.order))
    return out


def resolve_starts(entries: list[Entry], file_to_pack: dict[int, int], cfg: TocConfig) -> None:
    """pack_start = link target (authoritative) else printed page number."""
    bonus = cfg.conf("link_bonus", 0.0)
    for i, e in enumerate(entries):
        e.order = i
        if e.link_target_page is not None:
            e.link_target_pack = file_to_pack.get(e.link_target_page, e.link_target_page)
        if e.link_target_pack is not None:
            e.pack_start = e.link_target_pack
            if e.printed_page is not None and e.printed_page != e.link_target_pack:
                e.flags["link_disagrees_printed"] = True
            elif e.printed_page is not None:
                e.confidence = min(1.0, e.confidence + bonus)
        else:
            e.pack_start = e.printed_page
