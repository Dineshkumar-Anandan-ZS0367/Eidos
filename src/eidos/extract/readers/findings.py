"""Tag-like tokens (ruleset `tag_patterns`) -> "finding" items, deduplicated per page.

Rules:  kind: pattern  -> pattern (regex with a `tag` group), flags, priority, then: {category, entity_type,
                          confidence, label}
        kind: exclude  -> pattern; any match overlapping it is dropped (document numbers, dates ...)
        kind: params   -> exclude_zones, max_findings
Earlier (lower priority value) patterns claim character spans first.
"""

from __future__ import annotations

import re

from eidos.extract.readers._layout import (
    Phrase,
    contains_point,
    norm_space,
    of_kind,
    params,
    rx,
    span_words,
    union,
)
from eidos.extract.readers.base import Item, PageState, nbox


def tag_key(tag: str) -> str:
    return re.sub(r"\s+", "", tag).upper()


def scan_text(text: str, rules: list[dict]) -> list[dict]:
    """All tag matches in `text` -> [{start, end, tag, category, entity_type, confidence, rule}]."""
    excl = []
    for r in of_kind(rules, "exclude"):
        excl += [(m.start(), m.end()) for m in rx(r["pattern"], r.get("flags", "")).finditer(text)]
    spans: list[dict] = []
    for r in sorted(of_kind(rules, "pattern"), key=lambda r: r.get("priority", 100)):
        for m in rx(r["pattern"], r.get("flags", "")).finditer(text):
            grp = "tag" if "tag" in m.groupdict() and m.group("tag") else 0
            s, e = m.start(grp), m.end(grp)
            if any(s < b and a < e for a, b in excl) or any(s < o["end"] and o["start"] < e for o in spans):
                continue
            spans.append({"start": s, "end": e, "tag": norm_space(text[s:e]), "rule": r.get("id"),
                          **(r.get("then") or {})})
    return sorted(spans, key=lambda d: d["start"])


def read_findings(st: PageState) -> list[Item]:
    rules = st.ruleset("tag_patterns")
    p = params(rules)
    excl_zones = [z for z in st.zones if z.kind in p.get("exclude_zones", ["revision_table", "boilerplate"])]
    zone_kinds_pref = p.get("zone_preference", ["view", "notes", "legend", "ref_table", "title_block", "drawing_area"])
    found: dict[tuple[str, str], dict] = {}
    for ph in st.pi.phrases:
        if any(contains_point(z.bbox, ph.cx, ph.cy) for z in excl_zones) or st.is_boilerplate(ph.text):
            continue
        text = ph.text
        for sp in scan_text(text, rules):
            words = span_words(ph, sp["start"], sp["end"])
            box = union(w.bbox for w in words) or ph.bbox
            key = (tag_key(sp["tag"]), sp.get("category") or "tag")
            rec = found.get(key)
            if rec is None:
                found[key] = rec = {"tag": sp["tag"], "category": sp.get("category"), "label": sp.get("label"),
                                    "entity_type": sp.get("entity_type"), "confidence": float(sp.get("confidence", 0.6)),
                                    "rule": sp.get("rule"), "boxes": [], "evidence": [], "zones": []}
            rec["boxes"].append(box)
            rec["evidence"].append(norm_space(text))
            rec["zones"].append(_zone_of(st, box, zone_kinds_pref, ph))
    items = []
    max_n = int(p.get("max_findings", 400))
    boost = p.get("repeat_confidence_boost", 0.05)
    for rec in sorted(found.values(), key=lambda r: (r["boxes"][0][1], r["boxes"][0][0]))[:max_n]:
        n = len(rec["boxes"])
        conf = round(min(0.99, rec["confidence"] + boost * (n - 1)), 3)
        zone = rec["zones"][0]
        it = Item("finding", subtype=rec["category"], title=rec["tag"], text=rec["tag"],
                  structured={"tag": rec["tag"], "tag_normalized": tag_key(rec["tag"]), "label": rec["label"],
                              "category": rec["category"], "entity_type": rec["entity_type"],
                              "evidence": rec["evidence"][0][:300], "occurrences": n,
                              "bbox": nbox(rec["boxes"][0], st.pi),
                              "all_bboxes": [nbox(b, st.pi) for b in rec["boxes"][:20]], "rule": rec["rule"]},
                  bbox=rec["boxes"][0], confidence=conf, zone=zone,
                  evidence=[(b, t[:300]) for b, t in list(zip(rec["boxes"], rec["evidence"], strict=False))[:5]],
                  meta={"boxes": rec["boxes"][:50]})
        items.append(it)
        st.items.append(it)
    return items


def _zone_of(st: PageState, box, prefs: list[str], ph: Phrase) -> str | None:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    for kind in prefs:
        hits = [z for z in st.zones if z.kind == kind and contains_point(z.bbox, cx, cy, tol=1.0)]
        if hits:  # innermost (nested views: the detail, not the plan around it)
            return min(hits, key=lambda z: (z.bbox[2] - z.bbox[0]) * (z.bbox[3] - z.bbox[1])).key
    return None
