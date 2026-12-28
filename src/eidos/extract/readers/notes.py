"""NOTES / LEGEND column reader (ruleset `notes`).

A heading phrase ("NOTES", "GENERAL NOTES:", "LEGEND") starts a column; rows below it inside the column
become items. Numbered rows ("1.", "2)", "a)") start a new item, other rows continue the current one.
Each item is classified (warning / caution / hold / scope_note / requirement / note) by `classify` rules.
"""

from __future__ import annotations

from eidos.extract.readers._layout import norm_space, of_kind, params, rx, union
from eidos.extract.readers.base import Item, PageState, Zone, nbox
from eidos.extract.readers.ref_tables import column_rows
from eidos.registry.rules import evaluate, evaluate_first


def classify_note(text: str, rules: list[dict]) -> dict:
    hits = evaluate(of_kind(rules, "classify"), {"text": text})
    out = {"subtype": None, "flags": []}
    for h in hits:
        if out["subtype"] is None and h.get("subtype"):
            out["subtype"] = h["subtype"]
        out["flags"].extend(h.get("flags", []))
        for k, v in h.items():
            if k not in ("subtype", "flags", "_rule"):
                out[k] = v
    return out


def read_headed_columns(st: PageState) -> list[Item]:
    rules = st.ruleset("notes")
    p = params(rules)
    headings = of_kind(rules, "heading")
    item_rx = rx(p["item_regex"], p.get("item_flags", "")) if p.get("item_regex") else None
    out: list[Item] = []
    for h in list(st.free()):
        if h.pid in st.claimed:
            continue
        res = evaluate_first(headings, {"text": norm_space(h.text)})
        if not res:
            continue
        zone_kind = res.get("zone", "notes")
        obj_type = res.get("object_type", "note")
        numbered = bool(res.get("numbered", True))
        rows, _ = column_rows(st, h, p, st.stop_heading_rx)
        entries: list[dict] = []
        inline = norm_space(res.get("rest") or "")
        if inline and not inline.startswith("{"):
            entries.append({"num": None, "text": inline, "boxes": [h.tail_bbox(len(inline.split()))], "phrases": []})
        for row in rows:
            text = norm_space(" ".join(ph.text for ph in row))
            box = union(ph.bbox for ph in row)
            if st.is_boilerplate(text):
                continue
            m = item_rx.match(text) if numbered and item_rx else None
            if m or not numbered or not entries:
                entries.append({"num": (m.group("num") if m else None),
                                "text": norm_space(m.group("text")) if m else text, "boxes": [box],
                                "phrases": list(row)})
            else:
                entries[-1]["text"] = norm_space(entries[-1]["text"] + " " + text)
                entries[-1]["boxes"].append(box)
                entries[-1]["phrases"].extend(row)
        entries = [e for e in entries if e["text"]][: int(p.get("max_items", 80))]
        if not entries:
            continue
        st.claim([h] + [ph for e in entries for ph in e["phrases"]])
        zkey = f"{zone_kind}:{len(st.zones_of(zone_kind))}"
        zbox = union([h.bbox] + [b for e in entries for b in e["boxes"]])
        st.zones.append(Zone(zkey, zone_kind, zbox, label=norm_space(h.text), confidence=0.8,
                             detector="rules:notes", meta={"rule": res.get("_rule"), "n_items": len(entries)}))
        children = []
        for i, e in enumerate(entries, 1):
            cls = classify_note(e["text"], rules)
            subtype = res.get("subtype") or cls["subtype"] or ("note" if obj_type == "note" else None)
            box = union(e["boxes"])
            num = e["num"] or (str(i) if obj_type == "note" else None)
            children.append(Item(obj_type, subtype=subtype,
                                 title=(f"NOTE {num}" if obj_type == "note" else e["text"][:80]),
                                 text=e["text"],
                                 structured={"number": e["num"], "ordinal": i, "flags": cls["flags"],
                                             "scope": bool(cls.get("scope")), "bbox": nbox(box, st.pi)},
                                 bbox=box, confidence=0.8 if e["num"] or not numbered else 0.65, zone=zkey,
                                 evidence=[(box, e["text"])]))
        st.items.extend(children)
        out.extend(children)
    return out
