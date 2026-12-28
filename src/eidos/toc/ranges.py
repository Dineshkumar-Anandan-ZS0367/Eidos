"""Pack page ranges from TOC start pages, and pack -> file page mapping (works for slices)."""

from __future__ import annotations

import bisect
from dataclasses import dataclass


@dataclass
class PackMap:
    file_to_pack: dict[int, int]
    pack_total: int
    n_file_pages: int

    def __post_init__(self):
        self._pairs = sorted((pk, fp) for fp, pk in self.file_to_pack.items())
        self._packs = [pk for pk, _ in self._pairs]
        self.pack_to_file = {pk: fp for pk, fp in self._pairs}

    @property
    def pack_min(self) -> int | None:
        return self._packs[0] if self._packs else None

    @property
    def pack_max(self) -> int | None:
        return self._packs[-1] if self._packs else None

    def file_range(self, ps: int | None, pe: int | None) -> tuple[int | None, int | None, bool, bool]:
        """Pack range -> (start_page, end_page, in_file, clipped). Clips a partial overlap to the file."""
        if ps is None:
            return None, None, False, False
        pe = ps if pe is None else pe
        i, j = bisect.bisect_left(self._packs, ps), bisect.bisect_right(self._packs, pe)
        if i >= j:
            return None, None, False, False
        files = [fp for _, fp in self._pairs[i:j]]
        clipped = self._packs[i] != ps or self._packs[j - 1] != pe
        return min(files), max(files), True, clipped


def build_pack_map(pages: list[dict], page_offset: int = 0) -> PackMap:
    """pages: [{page_number, pack_page_number, triage}] -> PackMap (pack total from the stamp when known)."""
    f2p: dict[int, int] = {}
    totals: list[int] = []
    for p in pages:
        pk = p.get("pack_page_number")
        f2p[p["page_number"]] = int(pk) if pk else page_offset + p["page_number"]
        st = (p.get("triage") or {}).get("stamp") or {}
        try:
            if st.get("total"):
                totals.append(int(st["total"]))
        except (TypeError, ValueError):
            pass
    pack_total = max(totals) if totals else (max(f2p.values()) if f2p else 0)
    pack_total = max(pack_total, max(f2p.values()) if f2p else 0)
    return PackMap(f2p, pack_total, len(pages))


def compute_ranges(starts: list[int | None], pack_total: int) -> list[tuple[int, int] | None]:
    """end = next distinct start - 1 (entries sharing a start share the range); last ends at pack_total."""
    distinct = sorted({s for s in starts if s is not None})
    nxt = {s: (distinct[i + 1] - 1 if i + 1 < len(distinct) else max(pack_total, s))
           for i, s in enumerate(distinct)}
    return [(s, nxt[s]) if s is not None else None for s in starts]
