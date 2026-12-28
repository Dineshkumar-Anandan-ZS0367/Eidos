"""Printed TOC page detection: page_family "toc" and/or ruleset `toc_detection` weights -> contiguous runs."""

from __future__ import annotations

from collections.abc import Callable

from eidos.registry.rules import evaluate
from eidos.toc.config import TocConfig


def page_weight(text: str, page_family: str | None, page_number: int, cfg: TocConfig) -> tuple[float, list]:
    data = {"text": text or "", "head_text": (text or "")[: int(cfg.p("detect_head_chars", 2500))],
            "page_family": page_family, "page_number": page_number}
    outs = evaluate(cfg.rules.get("toc_detection") or [], data)
    return sum(float(o.get("weight", 0) or 0) for o in outs), [o.get("_rule") for o in outs]


def detect_runs(page_numbers: list[int], text_of: Callable[[int], str], family_of: Callable[[int], str | None],
                cfg: TocConfig) -> tuple[list[list[int]], dict]:
    """Return contiguous runs of TOC pages (file page numbers) within the scan window; a run touching the
    window end keeps growing while pages still look like TOC pages."""
    window = int(cfg.p("max_toc_scan_pages", 60))
    thr = float(cfg.p("detect_min_weight", 3))
    pages = sorted(page_numbers)
    first = pages[0] if pages else 1
    scores: dict[int, dict] = {}
    hits: list[int] = []
    for p in pages:
        if p - first >= window:
            break
        w, rules = page_weight(text_of(p), family_of(p), p, cfg)
        scores[p] = {"weight": w, "rules": rules}
        if w >= thr:
            hits.append(p)
    if hits and cfg.p("detect_extend_beyond_window", True) and hits[-1] - first == window - 1:
        pset = set(pages)
        p = hits[-1] + 1
        while p in pset:
            w, rules = page_weight(text_of(p), family_of(p), p, cfg)
            scores[p] = {"weight": w, "rules": rules}
            if w < thr:
                break
            hits.append(p)
            p += 1
    # continuation pages right after a TOC page: weaker evidence suffices, but only from the rules named in
    # detect_continuation_rules (e.g. the repeated column header) - a lone "CONTENTS" title does not.
    cont_rules = set(cfg.p("detect_continuation_rules") or [])
    if hits and cont_rules:
        pset, hset = set(pages), set(hits)
        for h in sorted(hits):
            p = h + 1
            while p in pset and p not in hset:
                if p not in scores:
                    w, rules = page_weight(text_of(p), family_of(p), p, cfg)
                    scores[p] = {"weight": w, "rules": rules}
                if not cont_rules.intersection(scores[p]["rules"]):
                    break
                hset.add(p)
                p += 1
        hits = sorted(hset)
    runs: list[list[int]] = []
    for p in hits:
        if runs and p == runs[-1][-1] + 1:
            runs[-1].append(p)
        else:
            runs.append([p])
    return runs, {"scores": {k: v for k, v in scores.items() if v["weight"] > 0}}
