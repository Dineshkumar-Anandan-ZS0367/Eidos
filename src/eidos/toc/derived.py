"""Derived TOC (no printed TOC, e.g. a slice from the middle of a pack): group consecutive pages into
documents from per-page signals (ruleset `derived_toc`): identifiers from title blocks / page headers,
titles, revisions and per-document page counters ("Page 3 of 14", "Sheet 1 of 2")."""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from eidos.registry.rules import matches
from eidos.toc.classify import clean_output
from eidos.toc.config import TocConfig
from eidos.toc.text import PageWords, cluster_lines, collapse_ws, norm_doc_number


def _compile(pattern: str, flags: str) -> re.Pattern:
    f = (re.IGNORECASE if "i" in flags else 0) | (re.MULTILINE if "m" in flags else 0) | (
        re.DOTALL if "s" in flags else 0)
    return re.compile(pattern, f)


def _fill(value, groups: dict):
    if isinstance(value, str) and "{" in value:
        try:
            return value.format(**groups)
        except (KeyError, IndexError, ValueError):
            return value
    return value


@dataclass
class PageSignals:
    page_number: int
    pack_page: int | None = None
    identifier: str | None = None
    ident_norm: str | None = None
    ident_strength: float = 0.0
    ident_rule: str | None = None
    doc_kind: str | None = None
    title: str | None = None
    revision: str | None = None
    counters: list[tuple[int, int]] = field(default_factory=list)
    family: str | None = None

    @property
    def counter(self) -> tuple[int, int] | None:
        return self.counters[0] if self.counters else None


def page_signals(page_number: int, pw: PageWords | None, full_text: str | None, family: str | None,
                 pack_page: int | None, stamp: dict | None, cfg: TocConfig) -> PageSignals:
    tol = float(cfg.p("line_y_tol_factor", 0.5))
    text = full_text or (pw.text(tol) if pw else "")
    header = pw.region_text(cfg.derived("header_region") or {}, tol) if pw else "\n".join(text.splitlines()[:8])
    tblock = pw.region_text(cfg.derived("title_block_region") or {}, tol) if pw else ""
    data = {"text": text, "header_text": header, "title_block_text": tblock, "page_family": family,
            "long_side_pt": max(pw.page_w, pw.page_h) if pw else None, "page_number": page_number}
    sig = PageSignals(page_number, pack_page, family=family)
    try:
        st_total = int((stamp or {}).get("total"))
    except (TypeError, ValueError):
        st_total = None
    rules = sorted(enumerate(cfg.rules.get("derived_toc") or []), key=lambda t: (t[1].get("priority", 100), t[0]))
    for _, r in rules:
        then = r.get("then") or {}
        cond = r.get("when") or {}
        if then.get("multi"):
            if "field" not in cond or "regex" not in cond:
                continue
            for m in _compile(cond["regex"], cond.get("flags", "")).finditer(str(data.get(cond["field"]) or "")):
                g = m.groupdict()
                try:
                    n, total = int(g.get("n")), int(g.get("total"))
                except (TypeError, ValueError):
                    continue
                if st_total is not None and total == st_total:
                    continue  # the pack's own page stamp
                if then.get("signal") == "counter" and 0 < n <= total:
                    sig.counters.append((n, total))
            continue
        groups: dict = {}
        if not matches(cond, data, groups):
            continue
        out = clean_output({k: _fill(v, groups) for k, v in then.items()})
        kind = out.get("signal")
        if kind == "identifier" and groups.get("doc_number"):
            strength = float(out.get("strength", 0.5))
            if strength > sig.ident_strength:
                sig.identifier = collapse_ws(groups["doc_number"])
                sig.ident_norm = norm_doc_number(sig.identifier)
                sig.ident_strength = strength
                sig.ident_rule = r.get("id")
                sig.doc_kind = out.get("doc_kind") or sig.doc_kind
                if out.get("revision"):
                    sig.revision = out["revision"]
        elif kind == "title" and groups.get("title") and not sig.title:
            sig.title = collapse_ws(groups["title"])[: int(cfg.derived("title_max_len", 160))]
        elif kind == "revision" and groups.get("revision") and not sig.revision:
            sig.revision = groups["revision"].strip()
    return sig


@dataclass
class Group:
    pages: list[PageSignals]
    reason: str

    @property
    def start(self) -> int:
        return self.pages[0].page_number

    @property
    def end(self) -> int:
        return self.pages[-1].page_number

    @property
    def identifier(self) -> str | None:
        return next((p.identifier for p in self.pages if p.identifier), None)

    @property
    def ident_norm(self) -> str | None:
        return next((p.ident_norm for p in self.pages if p.ident_norm), None)

    @property
    def last_counter(self) -> tuple[int, int] | None:
        return next((p.counter for p in reversed(self.pages) if p.counter), None)

    def first(self, attr: str):
        return next((getattr(p, attr) for p in self.pages if getattr(p, attr)), None)


def _similar(a: str | None, b: str | None, cfg: TocConfig) -> bool:
    """Same identifier, tolerant to OCR noise in letters/separators but never to a different digit
    sequence (serial numbers of consecutive drawings differ by one digit)."""
    if not a or not b:
        return False
    if a == b:
        return True
    if re.sub(r"\D", "", a) != re.sub(r"\D", "", b):
        return False
    return fuzz.ratio(a, b) >= float(cfg.derived("ident_min_score", 92))


def group_pages(sigs: list[PageSignals], cfg: TocConfig) -> list[Group]:
    groups: list[Group] = []
    cur: Group | None = None
    for s in sorted(sigs, key=lambda x: x.page_number):
        reason = None
        if cur is None:
            reason = "first_page"
        elif cur.end + 1 != s.page_number:
            reason = "page_gap"
        else:
            cid = cur.ident_norm
            same_id = _similar(s.ident_norm, cid, cfg)
            ctr, last = s.counter, cur.last_counter
            cont_ctr = bool(ctr and last and ctr[1] == last[1] and ctr[0] == last[0] + 1)
            if s.ident_norm and cid and not same_id and not cont_ctr:
                reason = "identifier_changed"
            elif s.ident_norm and not cid and not cont_ctr:
                reason = "identifier_appeared"
            elif ctr and ctr[0] == 1 and last is not None and not (same_id and cont_ctr):
                reason = "counter_reset"
            elif ctr and last and not cont_ctr and not same_id:
                reason = "counter_discontinuity"
            elif not s.ident_norm and not ctr and last and last[0] >= last[1]:
                reason = "previous_complete"
            elif not s.ident_norm and ctr and ctr[0] == 1 and cid:
                reason = "counter_reset"
        if reason:
            cur = Group([s], reason)
            groups.append(cur)
        else:
            cur.pages.append(s)
    return groups


def title_from_page(pw: PageWords | None, text: str, cfg: TocConfig) -> str | None:
    """Fallback title for unidentified documents: the most prominent (tallest) text line, ignoring
    page stamps / boilerplate patterns; plain-text fallback = first reasonable line."""
    ignore = cfg.rx_list("ignore_line_regexes")
    max_len = int(cfg.derived("title_max_len", 160))

    def ok(t: str) -> bool:
        return len(t) >= 6 and bool(re.search(r"[A-Za-z]{3}", t)) and not any(rx.search(t) for rx in ignore)

    if pw is not None and pw.words:
        best = None
        for ln in cluster_lines(pw.words, float(cfg.p("line_y_tol_factor", 0.5))):
            t = collapse_ws(ln.text)
            if not ok(t):
                continue
            h = statistics.median(w.h for w in ln.words)
            if best is None or h > best[0] + 0.5:
                best = (h, t)
        if best:
            return best[1][:max_len]
    for ln in (text or "").splitlines():
        ln = collapse_ws(ln)
        if ok(ln):
            return ln[:max_len]
    return None
