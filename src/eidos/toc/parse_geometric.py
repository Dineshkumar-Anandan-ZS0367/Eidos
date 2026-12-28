"""Geometric TOC parser over page words: header row -> column x-bands -> row lines.

Header labels are recognised with ruleset `toc_columns`; a page without its own header reuses the previous
page's layout (scaled to the page width)."""

from __future__ import annotations

from dataclasses import dataclass

from eidos.registry.rules import evaluate_first
from eidos.toc.config import TocConfig
from eidos.toc.entries import RowLine
from eidos.toc.text import Line, PageWords, cluster_lines, collapse_ws


@dataclass
class Layout:
    columns: list[tuple[str, float, float]]  # (role, label x0, label x1) sorted by x0
    page_w: float
    header_y1: float
    reused: bool = False  # True when taken over from a previous page without its own header

    def scaled(self, page_w: float) -> Layout:
        f = page_w / self.page_w if self.page_w else 1.0
        return Layout([(r, a * f, b * f) for r, a, b in self.columns], page_w, 0.0, reused=True)

    def boundaries(self, slack: float) -> list[tuple[str, float, float]]:
        """Column bands [start, end): a band starts `slack` left of its label; first starts at 0."""
        bands = []
        for i, (role, x0, _x1) in enumerate(self.columns):
            start = 0.0 if i == 0 else x0 - slack
            end = self.columns[i + 1][1] - slack if i + 1 < len(self.columns) else float("inf")
            bands.append((role, start, end))
        return bands


def column_of(label: str, cfg: TocConfig) -> str | None:
    out = evaluate_first(cfg.rules.get("toc_columns") or [], {"text": collapse_ws(label).strip(" :|")})
    return out.get("column") if out else None


def match_header(line: Line, cfg: TocConfig, med_h: float) -> list[tuple[str, float, float]] | None:
    """Greedy longest-span matching of header labels in a line."""
    ws = line.words
    max_span = int(cfg.p("header_span_max_words", 4))
    gap_max = float(cfg.p("header_gap_factor", 2.5)) * med_h
    found: list[tuple[str, float, float]] = []
    i = 0
    while i < len(ws):
        hit = None
        for j in range(min(len(ws), i + max_span), i, -1):
            span = ws[i:j]
            if any(span[k + 1].x0 - span[k].x1 > gap_max for k in range(len(span) - 1)):
                continue
            role = column_of(" ".join(w.text for w in span), cfg)
            if role:
                hit = (role, span[0].x0, span[-1].x1, j)
                break
        if hit:
            found.append(hit[:3])
            i = hit[3]
        else:
            i += 1
    roles = [r for r, _, _ in found]
    if len(set(roles)) < int(cfg.p("header_min_columns", 2)):
        return None
    if not all(r in roles for r in cfg.p("header_required_columns") or []):
        return None
    # keep first occurrence per role, sorted by x
    seen, cols = set(), []
    for r, a, b in sorted(found, key=lambda t: t[1]):
        if r not in seen:
            seen.add(r)
            cols.append((r, a, b))
    return cols


def _is_header_continuation(line: Line, cfg: TocConfig, layout: Layout, med_h: float) -> bool:
    """Second line of a two-line header ("Page" / "Number"): every word is a (partial) label."""
    if line.bbox[1] - layout.header_y1 > 1.5 * med_h:
        return False
    cont = cfg.rx("header_continuation_regex")
    return len(line.words) <= int(cfg.p("header_span_max_words", 4)) and all(
        column_of(w.text, cfg) or (cont is not None and cont.match(w.text)) for w in line.words)


def strip_phrases(line: Line, patterns) -> Line | None:
    """Drop words covered by a phrase pattern (e.g. a page stamp sharing the y-line with a TOC row)."""
    if not patterns:
        return line
    text, spans, pos = "", [], 0
    for w in line.words:
        if text:
            text += " "
            pos += 1
        spans.append((pos, pos + len(w.text)))
        text += w.text
        pos += len(w.text)
    drop = set()
    for rx in patterns:
        for m in rx.finditer(text):
            drop.update(i for i, (a, b) in enumerate(spans) if a < m.end() and b > m.start())
    if not drop:
        return line
    kept = [w for i, w in enumerate(line.words) if i not in drop]
    return Line(kept) if kept else None


def parse_page(pw: PageWords, cfg: TocConfig, prev: Layout | None) -> tuple[list[RowLine], Layout | None]:
    tol = float(cfg.p("line_y_tol_factor", 0.5))
    lines = cluster_lines(pw.words, tol)
    med_h = pw.median_h
    layout, start_idx = None, 0
    for idx, ln in enumerate(lines):
        cols = match_header(ln, cfg, med_h)
        if cols:
            layout = Layout(cols, pw.page_w, ln.bbox[3])
            start_idx = idx + 1
            break
    if layout is None:
        if prev is None:
            return [], None
        layout = prev.scaled(pw.page_w)
    ignore = cfg.rx_list("ignore_line_regexes")
    strip = cfg.rx_list("strip_phrase_regexes")
    bands = layout.boundaries(float(cfg.p("band_slack_factor", 0.6)) * med_h)
    rows: list[RowLine] = []
    for idx in range(start_idx, len(lines)):
        ln = lines[idx]
        if idx == start_idx and start_idx and _is_header_continuation(ln, cfg, layout, med_h):
            continue
        if match_header(ln, cfg, med_h):  # repeated header inside the page
            continue
        if any(rx.search(ln.text) for rx in ignore):
            continue
        ln = strip_phrases(ln, strip)
        if ln is None:
            continue
        txt = ln.text
        cells: dict[str, list[str]] = {}
        for w in ln.words:
            for role, a, b in bands:
                if a <= w.xc < b:
                    cells.setdefault(role, []).append(w.text)
                    break
        rows.append(RowLine(pw.page_number, {k: " ".join(v) for k, v in cells.items()}, ln.bbox,
                            pw.page_w, pw.page_h, txt))
    return rows, layout


def parse_pages(pages: list[PageWords], cfg: TocConfig) -> tuple[list[RowLine], dict]:
    rows: list[RowLine] = []
    prev: Layout | None = None
    info = {}
    for pw in pages:
        r, lay = parse_page(pw, cfg, prev)
        info[pw.page_number] = {"rows": len(r), "columns": [c[0] for c in lay.columns] if lay else None,
                                "header_found": bool(lay and not lay.reused), "words_source": pw.source}
        rows += r
        prev = lay or prev
    return rows, info
