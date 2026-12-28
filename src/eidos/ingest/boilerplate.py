"""Repeated-line (boilerplate) detection across pages with a sliding window. Generic algorithm."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict


def find_boilerplate(pages: list[tuple[int, set[str]]], *, window: int, min_share: float,
                     min_pages: int) -> dict[int, set[str]]:
    """pages: [(page_number, {normalized line keys})] in page order.

    A key is boilerplate on page p when, inside a window of `window` consecutive pages around p, it occurs
    on >= max(min_pages, min_share * pages_in_window) pages. Returns {page_number: {keys}}.
    """
    n = len(pages)
    if n == 0:
        return {}
    window = max(1, min(int(window), n))
    occ: dict[str, list[int]] = defaultdict(list)
    for pos, (_, ks) in enumerate(pages):
        for k in ks:
            occ[k].append(pos)
    half = window // 2
    out: dict[int, set[str]] = defaultdict(set)
    for k, poss in occ.items():
        if len(poss) < min_pages:
            continue
        for p in poss:
            lo = max(0, p - half)
            hi = min(n - 1, lo + window - 1)
            lo = max(0, hi - window + 1)
            cnt = bisect_right(poss, hi) - bisect_left(poss, lo)
            if cnt >= min_pages and cnt >= min_share * (hi - lo + 1):
                out[pages[p][0]].add(k)
    return dict(out)
