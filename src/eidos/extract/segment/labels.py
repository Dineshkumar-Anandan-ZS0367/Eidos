"""Label anchors (ruleset `view_labels`): view / panel titles with their id, scale, underline and side.

    labels = find_labels(st, rules)   -> [Label]  (phrases are claimed later, when a label names a view)

A label is a whole free phrase that matches a `view_labels` rule after a trailing scale annotation is
stripped ("GROUND FLOOR PLAN (SCALE 1:100)"). A separate scale phrase ("SCALE 1:100", "NTS") just below or
above the label is attached to it, as is an underline (a horizontal vector segment right under the text).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from eidos.extract.readers._layout import BBox, Phrase, norm_space, of_kind, params, rx, union, x_overlap
from eidos.extract.readers.base import PageState
from eidos.registry.rules import evaluate_first


@dataclass
class Label:
    text: str  # the label as printed, without the scale
    bbox: BBox
    view_type: str | None
    view_id: str | None = None
    cut_id: str | None = None
    position: str = "below"  # the label sits below (default) or above the panel it names
    scale: str | None = None
    underline: bool = False
    rule: str | None = None
    phrases: list[Phrase] = field(default_factory=list)  # label (+ scale) phrases
    boxes: list[BBox] = field(default_factory=list)  # label + scale + underline boxes

    @property
    def full_bbox(self) -> BBox:
        return union(self.boxes) or self.bbox  # type: ignore[return-value]

    @property
    def cx(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def cy(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def h(self) -> float:
        return max(1e-3, self.bbox[3] - self.bbox[1])


def _clean(v) -> str | None:
    if v is None:
        return None
    s = norm_space(str(v)).strip("\"'“”‘’ ").upper()
    return s if s and "{" not in s else None


def split_scale(text: str, p: dict) -> tuple[str, str | None]:
    """'PLAN SCALE 1:100' -> ('PLAN', '1:100'). A bare ratio needs the SCALE keyword unless the phrase is only
    the scale."""
    pat = p.get("scale_regex")
    if not pat:
        return text, None
    m = rx(pat, "i").search(text)
    if not m:
        return text, None
    head = norm_space(text[: m.start()])
    keyword = "SCALE" in m.group(0).upper() or not head or not m.group("scale")[0].isdigit()
    if head and p.get("scale_requires_keyword", True) and not keyword:
        return text, None
    return head.rstrip(" -,:("), norm_space(m.group("scale")).replace(" ", "")


def find_labels(st: PageState, rules: list[dict], area: BBox | None = None) -> list[Label]:
    p = params(rules)
    label_rules = of_kind(rules, "label", default_kind="label")
    max_words = int(p.get("max_words", 10))
    free = st.free()
    out: list[Label] = []
    used: set[int] = set()
    for ph in free:
        if len(ph.words) > max_words + 3:
            continue
        if area is not None and not (area[0] <= ph.cx <= area[2] and area[1] <= ph.cy <= area[3]):
            continue
        text = norm_space(ph.text)
        head, scale = split_scale(text, p)
        if not head or len(head.split()) > max_words:
            continue
        res = evaluate_first(label_rules, {"text": head})
        if not res:
            continue
        lab = Label(head, ph.bbox, res.get("view_type"), _clean(res.get("view_id")), _clean(res.get("cut_id")),
                    res.get("label_position") or p.get("label_position", "below"), scale, rule=res.get("_rule"),
                    phrases=[ph], boxes=[ph.bbox])
        used.add(ph.pid)
        out.append(lab)
    # separate scale phrases near a label ("SCALE 1:100" on the next line)
    for lab in out:
        if lab.scale:
            continue
        reach = float(p.get("scale_search_lines", 3.5)) * lab.h
        best = None
        for ph in free:
            if ph.pid in used or len(ph.words) > 4:
                continue
            head, scale = split_scale(norm_space(ph.text), p)
            if head or not scale:
                continue
            b = ph.bbox
            dy = b[1] - lab.bbox[3] if b[1] >= lab.bbox[1] else lab.bbox[1] - b[3]
            if dy < -0.5 * lab.h or dy > reach:
                continue
            if x_overlap(b, lab.bbox) <= 0 and abs(ph.cx - lab.cx) > 2 * (lab.bbox[2] - lab.bbox[0]):
                continue
            if best is None or dy < best[0]:
                best = (dy, ph, scale)
        if best:
            _, ph, scale = best
            used.add(ph.pid)
            lab.scale = scale
            lab.phrases.append(ph)
            lab.boxes.append(ph.bbox)
    # underline: a horizontal segment just below the label text
    gap = float(p.get("underline_gap_lines", 1.2))
    min_ov = float(p.get("underline_min_overlap", 0.6))
    for lab in out:
        b = lab.bbox
        w = b[2] - b[0]
        for s in st.pi.segments.h:
            if b[3] - 0.2 * lab.h <= s[1] <= b[3] + gap * lab.h:
                ov = min(s[2], b[2]) - max(s[0], b[0])
                if w > 0 and ov / w >= min_ov and (s[2] - s[0]) <= 3 * w:
                    lab.underline = True
                    lab.boxes.append((s[0], s[1] - 0.5, s[2], s[3] + 0.5))
    out.sort(key=lambda lab: (lab.bbox[1], lab.bbox[0]))
    return out
