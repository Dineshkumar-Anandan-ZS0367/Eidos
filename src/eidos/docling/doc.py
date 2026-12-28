"""Helpers over DoclingDocument JSON (docling-core schema) - no Docling import needed.

Key facts of the schema (docling-core 2.x; shapes that changed between versions are handled where noted):
- doc["texts"], doc["tables"], doc["pictures"], doc["groups"], doc["key_value_items"], doc["form_items"]; each
  item has "self_ref" ("#/texts/3"), "label" (title, section_header, text, list_item, caption, page_header,
  page_footer, table, picture, document_index (=TOC), footnote, formula, key_value_region, form, code ...),
  "parent" / "children" refs ({"$ref": ...}; very old files use "cref"), "content_layer" (body | furniture)
  and "prov": [{"page_no": 1, "bbox": {"l","t","r","b","coord_origin": "BOTTOMLEFT"|"TOPLEFT"},
  "charspan": [a, b]}, ...]. An item that runs over a page break has ONE prov entry PER PAGE FRAGMENT;
  charspan is the slice of the item's text on that fragment (when Docling filled it in).
- Groups (doc["groups"], label list | ordered_list | inline | section | key_value_area | picture_area ...) have
  no prov; their children carry it.
- Tables / pictures: "captions": [ref], "footnotes": [ref], "references": [ref] point at text items.
- Picture classification (do_picture_classification):
    newer docling-core:  picture["meta"]["classification"]["predictions"] = [{"class_name", "confidence",
                         "created_by"}]
    older docling-core:  picture["annotations"] = [{"kind": "classification", "provenance": ...,
                         "predicted_classes": [{"class_name", "confidence"}]}]
  Both may be present (the newer library still writes the legacy annotation); `picture_classes` reads either.
- doc["pages"] = {"1": {"size": {"width", "height"}, "page_no": 1}, ...}
- Reading order: doc["body"]["children"] refs (recursive through groups); doc["furniture"] for page furniture.
- Table cells: table["data"]["table_cells"] = [{"text", "start_row_offset_idx", "end_row_offset_idx",
  "start_col_offset_idx", "end_col_offset_idx", "row_span", "col_span", "column_header", "row_header",
  "bbox": {...}}], plus table["data"]["num_rows"], ["num_cols"].
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import pymupdf

from eidos.geometry import norm_bbox, union

LEAF_COLLECTIONS = ("texts", "tables", "pictures")
ALL_COLLECTIONS = ("texts", "tables", "pictures", "groups", "key_value_items", "form_items")


@dataclass
class DItem:
    ref: str
    kind: str  # texts | tables | pictures | groups | key_value_items | form_items
    label: str
    text: str  # text of THIS fragment (whole text when not split)
    page_no: int | None  # docling page number (1-based within the converted PDF)
    bbox_src: dict | None  # docling bbox as given
    bbox_norm: dict | None  # normalized top-left
    level: int | None = None  # section header level when given
    order: int = 0
    raw: dict = field(default_factory=dict)
    frag_index: int = 0  # index of this prov fragment (0 = first page of the item)
    n_frags: int = 1
    charspan: list | None = None
    parent_ref: str | None = None  # nearest enclosing group ("#/groups/i") when the item sits in one
    text_split: bool = True  # False: a multi-fragment item whose text could not be split by charspan

    @property
    def is_continuation(self) -> bool:
        return self.frag_index > 0


def ref_of(r) -> str:
    """'$ref' (current) or 'cref' (old) of a reference object; '' when missing."""
    if isinstance(r, str):
        return r
    return (r or {}).get("$ref") or (r or {}).get("cref") or ""


def resolve(doc: dict, ref: str) -> dict | None:
    try:
        _, coll, idx = ref.split("/")
        return doc[coll][int(idx)]
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        return None


_resolve = resolve  # backwards-compatible name


def _page_size(doc: dict, page_no: int) -> tuple[float, float] | None:
    p = (doc.get("pages") or {}).get(str(page_no))
    if not p:
        return None
    s = p.get("size") or {}
    return float(s.get("width", 0)) or None, float(s.get("height", 0)) or None


def bbox_to_norm(doc: dict, page_no: int, bb: dict) -> dict | None:
    ps = _page_size(doc, page_no)
    if not ps or not all(ps) or not bb:
        return None
    w, h = ps
    origin = "bottom-left" if str(bb.get("coord_origin", "BOTTOMLEFT")).upper().startswith("BOTTOM") else "top-left"
    return norm_bbox(bb["l"], bb["t"], bb["r"], bb["b"], w, h, origin=origin)


def provs(node: dict) -> list[dict]:
    """prov entries with a page number (a key-value cell may carry a single dict instead of a list)."""
    p = node.get("prov")
    if isinstance(p, dict):
        p = [p]
    return [x for x in (p or []) if isinstance(x, dict) and x.get("page_no")]


def split_text(text: str, prov_list: list[dict]) -> list[str] | None:
    """Per-fragment text by charspan, or None when the charspans do not describe a clean split."""
    if len(prov_list) < 2:
        return None
    spans = []
    for p in prov_list:
        cs = p.get("charspan")
        if not isinstance(cs, (list, tuple)) or len(cs) != 2:
            return None
        a, b = int(cs[0]), int(cs[1])
        if not 0 <= a < b <= len(text):
            return None
        spans.append((a, b))
    if any(spans[i][0] < spans[i - 1][1] for i in range(1, len(spans))):
        return None
    parts = [text[a:b].strip() for a, b in spans]
    return parts if all(parts) else None


def item_text(doc: dict, coll: str, node: dict) -> str:
    return table_text(node) if coll == "tables" else (node.get("text") or "")


def _fragments(doc: dict, ref: str, coll: str, node: dict, order: int, parent_ref: str | None) -> list[DItem]:
    label = node.get("label", coll)
    text = item_text(doc, coll, node)
    pl = provs(node)
    if not pl:
        return [DItem(ref, coll, label, text, None, None, None, node.get("level"), order, node,
                      parent_ref=parent_ref)]
    parts = split_text(text, pl) if coll == "texts" else None
    out = []
    for k, p in enumerate(pl):
        bb = p.get("bbox")
        pno = p.get("page_no")
        if parts is not None:
            frag_text = parts[k]
        else:
            frag_text = text if k == 0 else ""
        out.append(DItem(ref, coll, label, frag_text, pno, bb, bbox_to_norm(doc, pno, bb) if bb else None,
                         node.get("level"), order, node, frag_index=k, n_frags=len(pl), charspan=p.get("charspan"),
                         parent_ref=parent_ref, text_split=parts is not None or len(pl) == 1))
    return out


def _descendant_provs(doc: dict, node: dict, guard: set[str]) -> list[dict]:
    out: list[dict] = []
    for ch in node.get("children") or []:
        r = ref_of(ch)
        if not r or r in guard:
            continue
        guard.add(r)
        n = resolve(doc, r)
        if n is None:
            continue
        out.extend(provs(n))
        out.extend(_descendant_provs(doc, n, guard))
    return out


def _group_item(doc: dict, ref: str, node: dict, order: int, parent_ref: str | None) -> DItem:
    """A group as one DItem placed on the page of its first descendant fragment (bbox = union of the
    descendants on that page)."""
    dp = _descendant_provs(doc, node, {ref})
    pno = dp[0].get("page_no") if dp else None
    boxes = [bbox_to_norm(doc, pno, p["bbox"]) for p in dp if p.get("page_no") == pno and p.get("bbox")]
    n_children = len(node.get("children") or [])
    return DItem(ref, "groups", node.get("label", "unspecified"), "", pno, None, union([b for b in boxes if b]),
                 None, order, {**node, "_n_children": n_children}, parent_ref=parent_ref)


def iter_items(doc: dict, *, include_groups: bool = True) -> Iterator[DItem]:
    """Yield items in reading order (body tree, then furniture, then anything unreachable), one DItem per prov
    fragment. Groups are yielded (kind "groups") before their children when include_groups."""
    seen: set[str] = set()
    out: list[DItem] = []
    order = 0

    def walk(node_ref: str, parent_group: str | None):
        nonlocal order
        node = resolve(doc, node_ref)
        if node is None or node_ref in seen:
            return
        seen.add(node_ref)
        coll = node_ref.split("/")[1]
        if coll in LEAF_COLLECTIONS:
            out.extend(_fragments(doc, node_ref, coll, node, order, parent_group))
            order += 1
        elif coll == "groups" and include_groups:
            out.append(_group_item(doc, node_ref, node, order, parent_group))
            order += 1
        child_group = node_ref if coll == "groups" else parent_group
        for ch in node.get("children") or []:
            walk(ref_of(ch), child_group)

    for root in ("body", "furniture"):
        for ch in (doc.get(root) or {}).get("children") or []:
            walk(ref_of(ch), None)
    for coll in LEAF_COLLECTIONS + ("groups",):  # anything not reachable from body / furniture
        for i, _ in enumerate(doc.get(coll) or []):
            walk(f"#/{coll}/{i}", None)
    yield from out


def all_refs(doc: dict) -> list[str]:
    """self_ref of every item of every collection (for item accounting)."""
    return [f"#/{coll}/{i}" for coll in ALL_COLLECTIONS for i, _ in enumerate(doc.get(coll) or [])]


def picture_classes(node: dict) -> list[dict]:
    """[{class_name, confidence, source}] best first, from meta.classification (newer docling-core) or the legacy
    annotations[kind=classification] (older). Empty when the picture was not classified."""
    preds: list[dict] = []
    meta = node.get("meta") or {}
    cls = meta.get("classification") if isinstance(meta, dict) else None
    if isinstance(cls, dict):
        for p in cls.get("predictions") or []:
            if isinstance(p, dict) and p.get("class_name"):
                preds.append({"class_name": str(p["class_name"]), "confidence": p.get("confidence"),
                              "source": p.get("created_by") or "meta"})
    if not preds:
        for a in node.get("annotations") or []:
            if isinstance(a, dict) and a.get("kind") == "classification":
                for p in a.get("predicted_classes") or []:
                    if isinstance(p, dict) and p.get("class_name"):
                        preds.append({"class_name": str(p["class_name"]), "confidence": p.get("confidence"),
                                      "source": a.get("provenance") or "annotation"})
    return sorted(preds, key=lambda p: -(p["confidence"] if p["confidence"] is not None else -1.0))


def table_grid(table: dict) -> list[list[str]]:
    data = table.get("data") or {}
    nr, nc = int(data.get("num_rows") or 0), int(data.get("num_cols") or 0)
    grid = [["" for _ in range(nc)] for _ in range(nr)]
    for c in data.get("table_cells") or []:
        r0, c0 = c.get("start_row_offset_idx", 0), c.get("start_col_offset_idx", 0)
        if r0 < nr and c0 < nc:
            grid[r0][c0] = (c.get("text") or "").strip()
    return grid


def table_text(table: dict) -> str:
    return "\n".join(" | ".join(r) for r in table_grid(table))


def slice_pdf(src: bytes | str, start_page: int, end_page: int) -> bytes:
    """Cut pages [start_page..end_page] (1-based, inclusive) into a new PDF (bytes)."""
    with pymupdf.open(stream=src, filetype="pdf") if isinstance(src, bytes) else pymupdf.open(src) as d:
        out = pymupdf.open()
        out.insert_pdf(d, from_page=start_page - 1, to_page=end_page - 1)
        return out.tobytes(garbage=3, deflate=True)
